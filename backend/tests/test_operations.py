"""Start-up, provider adapters, dashboards of the administration area, and behaviour when parts fail."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from tests.helpers import World
from wanger_platform import cli
from wanger_platform.core import lifecycle
from wanger_platform.core.config import get_settings
from wanger_platform.main import lifespan
from wanger_platform.modules.notifications import channels

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], None]:
    real = httpx.AsyncClient

    def install(handler: Handler) -> None:
        monkeypatch.setattr(
            channels.httpx,
            "AsyncClient",
            lambda **k: real(transport=httpx.MockTransport(handler), **k),
        )

    return install


@pytest.mark.parametrize("name", ["resend", "brevo"])
async def test_mail_providers(name: str, provider: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "email_provider", name)
    monkeypatch.setattr(settings, "email_api_key", SecretStr("provider-key"))
    monkeypatch.setattr(settings, "email_from", "Wanger <hello@wanger.test>")
    seen: list[httpx.Request] = []

    def accept(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"id": "1"})

    provider(accept)
    await channels.send_email(
        "a@example.com", "Hi\r\nBcc: x@evil.test", "<b>text</b>", "https://x.test", "en"
    )
    body = json.loads(seen[0].content)
    assert any("provider-key" in value for value in seen[0].headers.values())
    assert "\n" not in body["subject"] and "&lt;b&gt;" in str(body)
    for status, error in ((503, channels.Temporary), (429, channels.Temporary), (400, channels.Permanent)):
        provider(lambda _, status=status: httpx.Response(status))
        with pytest.raises(error):
            await channels.send_email("a@example.com", "Hi", "text", None, "en")


async def test_telegram_errors_do_not_contain_the_token(
    provider: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "telegram_bot_token", SecretStr("123:TOKEN"))

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    provider(fail)
    with pytest.raises(channels.Temporary) as caught:
        await channels.send_telegram("1", "t", "b", None)
    assert "TOKEN" not in str(caught.value) and caught.value.__cause__ is None


async def test_start_and_stop(world: World, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "embedded_worker", True)
    async with lifespan(app):
        assert (await world.http.get("/readyz")).status_code == 200


async def test_a_dead_database_is_reported_without_details(
    world: World, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wanger_platform.core import db

    await db.dispose()
    broken = SecretStr("postgresql://user:db-password@localhost:1/none")
    monkeypatch.setattr(get_settings(), "database_url", broken)
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://platform.test") as client:
        assert (await client.get("/healthz")).status_code == 200, "alive, though not ready"
        ready, plans = await client.get("/readyz"), await client.get("/v1/plans")
    assert ready.status_code == 503 and plans.status_code == 500
    assert "db-password" not in ready.text + plans.text
    assert plans.json()["error"]["code"] == "internal_error"
    await db.dispose()


async def test_deletion_is_all_or_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    person = await world.member("duo")
    await person("POST", "/v1/me/tickets", 201, json={"product": "duo", "subject": "Help", "body": "Hi"})

    async def broken(*_: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setitem(lifecycle._erasers, "support", broken)
    with pytest.raises(RuntimeError):
        await person("DELETE", "/v1/me")
    assert (await person("GET", "/v1/me"))["email"] == person.email


async def test_every_module_can_merge_accounts(world: World) -> None:
    owner, bots = await world.owner(), await world.service("bots")
    guest = (await bots("POST", "/v1/users/telegram", json={"telegram_user_id": 5}))["id"]
    await owner(
        "POST",
        f"/v1/admin/users/{guest}/subscription",
        json={"plan_code": "studio", "days": 30, "reason": "winner"},
    )
    event = {"category": "social", "texts": {"fa": {"title": "سلام", "body": "خوش آمدید"}}}
    await bots("PUT", "/v1/notification-events/bots.hello", json=event)
    message = {"user_id": guest, "event": "bots.hello", "idempotency_key": "hello-0001"}
    await bots("POST", "/v1/notifications", 202, json=message)
    await world.work()
    person = await world.person()
    code = (await person("POST", "/v1/me/telegram-link-code"))["code"]
    await bots("POST", "/v1/users/telegram/link", json={"telegram_user_id": 5, "code": code})
    assert (await person("GET", "/v1/me/billing"))["plan"] == "studio"
    titles = [n["title"] for n in (await person("GET", "/v1/me/notifications"))["items"]]
    assert "سلام" in titles
    for table in ("credit_accounts", "usage_counters", "subscriptions"):
        left = await world.sql(
            f"SELECT count(*) FROM billing.{table} WHERE user_id = :u"
            + (" AND ended_at IS NULL" if table == "subscriptions" else ""),
            u=guest,
        )
        assert left[0][0] == 0, table


async def test_overviews(world: World) -> None:
    owner = await world.owner()
    for path in (
        "/v1/admin/me",
        "/v1/admin/overview/users",
        "/v1/admin/billing/overview",
        "/v1/admin/billing/costs",
        "/v1/admin/notifications/overview",
        "/v1/admin/status/components",
        "/v1/admin/status/incidents",
        "/v1/admin/status/maintenance",
        "/v1/admin/promotions",
        "/v1/admin/plans",
        "/v1/admin/applications",
        "/v1/admin/analytics/duo/definitions",
        "/v1/admin/analytics/duo/retention",
        f"/v1/admin/users/{owner.id}/billing",
        f"/v1/admin/users/{owner.id}/credits/transactions",
    ):
        await owner("GET", path)
    await owner(
        "PUT",
        "/v1/admin/support/categories/refunds",
        204,
        json={"name_fa": "بازپرداخت", "name_en": "Refunds"},
    )
    assert "refunds" in (await world.http.get("/v1/support/categories")).text
    sdk = {"status": "current", "released_on": "2026-12-25"}
    await owner("PUT", "/v1/admin/sdks/python/0.1.0", 204, json=sdk)
    assert "0.1.0" in (await world.http.get("/v1/developer/platform")).text


async def test_mail_links_survive_in_the_queue_only_encrypted(world: World) -> None:
    await world.browser().submit("/register", name="", email="q@example.com", password="long enough pass 1")
    payload = (await world.sql("SELECT payload FROM core.jobs WHERE kind = 'notifications.system_mail'"))[0][
        0
    ]
    assert "verify-email" not in json.dumps(payload)


def test_generated_secrets_make_a_valid_production_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    from wanger_platform.core.config import Settings

    for line in cli.generate_secrets().splitlines():
        name, value = line.split("=", 1)
        monkeypatch.setenv(name, value.strip('"'))
    monkeypatch.setenv("WP_ENVIRONMENT", "production")
    monkeypatch.setenv("WP_PUBLIC_URL", "https://id.example.com")
    monkeypatch.setenv("WP_ALLOW_PRIVATE_TARGETS", "false")
    settings = Settings()
    assert "\\n" not in settings.jwt_private_key.get_secret_value()


def test_a_wrong_configuration_does_not_print_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from wanger_platform.core.config import Settings

    monkeypatch.setenv("WP_ENVIRONMENT", "production")
    monkeypatch.setenv("WP_TICK_SECRET", "a-secret-that-must-stay-out-of-logs")
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert "out-of-logs" not in str(caught.value)
