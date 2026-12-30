"""Alerts to the staff, failed jobs, and what a rollback does."""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest

from tests.helpers import World
from wanger_platform.cli import migrate
from wanger_platform.core import jobs
from wanger_platform.core.config import get_settings
from wanger_platform.core.db import session_scope
from wanger_platform.modules.notifications import channels

TICK = {"Authorization": "Bearer tick-secret-for-tests"}


async def _fail(world: World, monkeypatch: pytest.MonkeyPatch, times: int = 1) -> None:
    async def broken(*_: Any) -> None:
        raise ValueError("no luck")

    monkeypatch.setitem(jobs._handlers, "x.broken", broken)
    async with session_scope() as session:
        for _ in range(times):
            await jobs.enqueue(session, "x.broken", {"to": "hidden@example.com"}, max_attempts=1)
        await session.commit()
    await world.work()


async def test_a_failed_job_is_reported_seen_and_run_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await world.owner()
    channels.console_outbox.clear()
    await _fail(world, monkeypatch, times=3)
    assert [m["to"] for m in channels.console_outbox] == [owner.email], "three failures, one mail"
    assert "x.broken" in channels.console_outbox[0]["text"]
    assert "/admin/operations" in channels.console_outbox[0]["text"]
    (alert,) = (await owner("GET", "/v1/admin/alerts?open=true"))["items"]
    assert alert["count"] == 3 and alert["told"] is True

    failed = (await owner("GET", "/v1/admin/jobs"))["items"]
    assert len(failed) == 3 and "no luck" in failed[0]["last_error"]
    assert "hidden@example.com" not in str(failed)
    counts = (await owner("GET", "/v1/admin/jobs/overview"))["counts"]
    assert {"kind": "x.broken", "status": "dead", "count": 3} in counts

    ran = []

    async def repaired(_: Any, payload: dict[str, Any]) -> None:
        ran.append(payload["to"])

    monkeypatch.setitem(jobs._handlers, "x.broken", repaired)
    await owner("POST", f"/v1/admin/jobs/{failed[0]['id']}/retry", 202)
    await owner("POST", f"/v1/admin/jobs/{failed[1]['id']}/retry", 202)
    await world.work()
    assert len(ran) == 2
    assert (await owner("GET", "/v1/admin/alerts?open=true"))["items"], "one is still broken"
    await owner("DELETE", f"/v1/admin/jobs/{failed[2]['id']}", 204)
    await world.work()
    assert (await owner("GET", "/v1/admin/alerts?open=true"))["items"] == []
    await owner.refused(409, "job_not_failed", "POST", f"/v1/admin/jobs/{failed[0]['id']}/retry")
    await owner.refused(404, "not_found", "DELETE", f"/v1/admin/jobs/{uuid.uuid4()}")
    assert (await world.sql("SELECT payload FROM core.jobs WHERE kind = 'x.broken'"))[0][0] == {}


async def test_waiting_behind_slow_jobs_does_not_run_a_job_twice(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[int] = []

    async def slow(_: Any, payload: dict[str, Any]) -> None:
        ran.append(payload["n"])
        await asyncio.sleep(0.4)

    await world.work()
    monkeypatch.setitem(jobs._handlers, "x.slow", slow)
    async with session_scope() as session:
        for n in range(12):
            await jobs.enqueue(session, "x.slow", {"n": n})
        await session.commit()
    monkeypatch.setattr(jobs, "LEASE", timedelta(seconds=0.7))
    real = asyncio.wait_for
    monkeypatch.setattr(jobs.asyncio, "wait_for", lambda work, _: real(work, 30))

    async def second_worker() -> None:
        await asyncio.sleep(0.75)
        await jobs.run_due()

    await asyncio.gather(jobs.run_due(), second_worker())
    await world.work()
    assert Counter(ran) == Counter(range(12))


async def test_outages_tell_the_right_people_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await world.owner()
    mine, other = await world.staff("admin", "bots"), await world.staff("admin", "duo")
    agent = await world.staff("support", "bots")
    component = {
        "product_slug": "bots",
        "name_fa": "ربات",
        "name_en": "Helper",
        "probe_url": "http://127.0.0.1:9/",
    }
    await owner("PUT", "/v1/admin/status/components/helper", json=component)
    channels.console_outbox.clear()
    healthy = False

    async def probe(_: str) -> bool:
        return healthy

    monkeypatch.setattr("wanger_platform.modules.status.service._probe", probe)

    async def check(times: int) -> None:
        for _ in range(times):
            async with session_scope() as session:
                await jobs.enqueue(session, "status.check")
                await session.commit()
            await world.work()

    await check(4)
    assert sorted(m["to"] for m in channels.console_outbox) == sorted([owner.email, mine.email])
    assert (await other("GET", "/v1/admin/alerts"))["items"] == []
    assert len((await agent("GET", "/v1/admin/alerts?open=true"))["items"]) == 1
    healthy = True
    await check(1)
    assert len(channels.console_outbox) == 4 and "Helper" in channels.console_outbox[-1]["subject"]
    assert (await owner("GET", "/v1/admin/alerts?open=true"))["items"] == []


async def test_alerts_nobody_heard_reach_the_outside_scheduler(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.owner()

    async def down(*_: Any) -> None:
        raise channels.Temporary("mail: HTTP 500")

    monkeypatch.setattr(channels, "send_email", down)
    await _fail(world, monkeypatch)
    assert (await world.http.post("/internal/tick", headers=TICK)).json()["unheard_alerts"] == 0, "too early"
    await world.sql("UPDATE operations.alerts SET created_at = created_at - interval '20 minutes'")
    assert (await world.http.post("/internal/tick", headers=TICK)).json()["unheard_alerts"] == 1


async def test_alerts_reach_linked_telegram_accounts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await world.owner()
    await world.sql(
        "INSERT INTO identity.identities (id, user_id, provider, external_id) VALUES (:i, :u, 'telegram', '42')",
        i=uuid.uuid4(),
        u=owner.id,
    )
    sent = []

    async def telegram(chat: str, title: str, body: str, link: str) -> None:
        sent.append((chat, title, link))

    monkeypatch.setattr(channels, "send_telegram", telegram)
    await _fail(world, monkeypatch)
    assert sent[0][0] == "42" and sent[0][2].endswith("/admin/operations")

    async def blocked(*_: Any) -> None:
        raise channels.Permanent("telegram: HTTP 403")

    monkeypatch.setattr(channels, "send_telegram", blocked)
    (alert,) = (await owner("GET", "/v1/admin/alerts?open=true"))["items"]
    await owner("POST", f"/v1/admin/alerts/{alert['id']}/resolve", 204)
    await _fail(world, monkeypatch)
    dead = await world.sql("SELECT kind FROM core.jobs WHERE status = 'dead' AND kind LIKE 'notifications%'")
    assert dead == []


async def test_costs_tickets_and_database_size(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from wanger_platform.core.clock import now

    owner, service, person = await world.owner(), await world.service("bots"), await world.member("bots")
    cost = {"day": now().date().isoformat(), "provider": "gemini", "metric": "tokens", "quantity": 1}
    await service("PUT", "/v1/costs", 204, json={**cost, "cost_micros": 4_000_000})
    await world.work()
    assert (await owner("GET", "/v1/admin/alerts"))["items"] == []
    for micros in (6_000_000, 7_000_000):
        await service("PUT", "/v1/costs", 204, json={**cost, "cost_micros": micros})
    for n in range(4):
        ticket = {"product": "bots", "subject": f"Help {n}", "body": "It does not work"}
        await person("POST", "/v1/me/tickets", 201, json=ticket)
    monkeypatch.setattr(get_settings(), "database_limit_mb", 1)
    async with session_scope() as session:
        await jobs.enqueue(session, "operations.daily")
        await session.commit()
    await world.work()
    found = Counter(a["kind"] for a in (await owner("GET", "/v1/admin/alerts"))["items"])
    assert found == {"cost_high": 1, "new_ticket": 1, "database_full": 1}
    monkeypatch.setattr(get_settings(), "database_limit_mb", 100_000)
    async with session_scope() as session:
        await jobs.enqueue(session, "operations.daily")
        await session.commit()
    await world.work()
    still = {a["kind"] for a in (await owner("GET", "/v1/admin/alerts?open=true"))["items"]}
    assert still == {"cost_high"}


async def test_operations_need_a_global_administrator(world: World) -> None:
    admin = await world.staff("admin", "bots")
    await admin.refused(403, "missing_role", "GET", "/v1/admin/jobs")
    await admin.refused(403, "missing_role", "GET", "/v1/admin/jobs/overview")
    await admin.refused(404, "not_found", "POST", f"/v1/admin/alerts/{uuid.uuid4()}/resolve")


# --- migrations -------------------------------------------------------------------------------------------------


@pytest.fixture
def scratch(monkeypatch: pytest.MonkeyPatch) -> Any:
    """An empty database of its own, for tests that move the schema back and forth."""
    base = get_settings().database_url.get_secret_value()
    name = f"wanger_migration_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    url = f"{base.rsplit('/', 1)[0]}/{name}"
    from pydantic import SecretStr

    monkeypatch.setattr(get_settings(), "database_url", SecretStr(url))
    with psycopg.connect(url, autocommit=True) as connection:
        yield connection
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def test_an_older_release_starts_on_a_newer_database(
    scratch: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    migrate()
    scratch.execute("UPDATE core.alembic_version SET version_num = '9998'")
    migrate()
    assert "newer than this release" in capsys.readouterr().out
    scratch.execute("UPDATE core.schema_state SET oldest_compatible = '9998'")
    with pytest.raises(SystemExit, match="needs a release with migration 9998"):
        migrate()


def test_each_migration_keeps_the_data(scratch: Any) -> None:
    from alembic import command
    from alembic.config import Config

    from wanger_platform.cli import MIGRATIONS

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    command.upgrade(config, "0001")
    scratch.execute(
        "INSERT INTO identity.users (id, email, display_name) VALUES (gen_random_uuid(), 'a@example.com', 'A')"
    )
    migrate()
    migrate("0001")
    migrate()
    assert scratch.execute("SELECT email FROM identity.users").fetchall() == [("a@example.com",)]


async def test_mail_provider_reports(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import hashlib
    import hmac
    import json
    import time

    from pydantic import SecretStr

    owner, person, service = await world.owner(), await world.member("bots"), await world.service("bots")
    key = b"0123456789abcdef0123456789abcdef"
    settings = get_settings()
    monkeypatch.setattr(
        settings, "email_webhook_secret", SecretStr("whsec_" + base64.b64encode(key).decode())
    )
    monkeypatch.setattr(settings, "email_provider", "resend")

    async def report(event: dict[str, Any], *, age: int = 0, forge: bool = False) -> httpx.Response:
        body, sent = json.dumps(event).encode(), str(int(time.time()) - age)
        digest = hmac.new(key, f"m1.{sent}.".encode() + body, hashlib.sha256).digest()
        signature = "v1,xx v1," + ("bad" if forge else base64.b64encode(digest).decode())
        headers = {"svix-id": "m1", "svix-timestamp": sent, "svix-signature": signature}
        return await world.http.post("/v1/mail/resend/events", content=body, headers=headers)

    def bounce(kind: str | None) -> dict[str, Any]:
        return {
            "type": "email.bounced",
            "data": {"to": [person.email], "bounce": {"type": kind} if kind else None},
        }

    assert (await report(bounce(None), forge=True)).status_code == 401
    assert (await report(bounce(None), age=900)).status_code == 401
    assert (await report(bounce("Transient"))).json() == {"blocked": 0}
    assert (await report({"type": "email.delivered", "data": {"to": person.email}})).json() == {"blocked": 0}
    assert (await report(bounce("Permanent"))).json() == {"blocked": 1}
    assert (await world.http.post("/v1/mail/brevo/events", json={})).status_code == 404
    assert person.email not in str(await world.sql("SELECT * FROM notifications.mail_blocks"))

    monkeypatch.setattr(settings, "email_provider", "console")
    channels.console_outbox.clear()
    event = {
        "category": "transactional",
        "channels": ["email"],
        "texts": {"en": {"title": "Hi", "body": "Yo"}},
    }
    await service("PUT", "/v1/notification-events/bots.hi", json=event)
    send = {"user_id": str(person.id), "event": "bots.hi", "values": {}, "idempotency_key": "k" * 10}
    sent = await service("POST", "/v1/notifications", 202, json=send)
    await world.browser().submit("/forgot-password", email=person.email)
    await world.work()
    assert channels.console_outbox == []
    (delivery,) = (await service("GET", f"/v1/notifications/{sent['id']}"))["deliveries"]
    assert (delivery["status"], delivery["error"]) == ("skipped", "address bounced")

    mail = f"/v1/admin/users/{person.id}/mail"
    assert await owner("GET", mail) == {"blocked": "bounced"}
    await owner("DELETE", mail, 204)
    assert await owner("GET", mail) == {"blocked": None}

    # Brevo: a fixed credential. Complaints stop messages, but nobody loses the way back into their account.
    monkeypatch.setattr(settings, "email_provider", "brevo")
    secret = settings.email_webhook_secret.get_secret_value()
    spam = {"event": "spam", "email": person.email}
    refused = await world.http.post(
        "/v1/mail/brevo/events", json=spam, headers={"Authorization": "Bearer no"}
    )
    assert refused.status_code == 401
    for headers in ({"Authorization": f"Bearer {secret}"}, {}):
        login = None if headers else ("wanger", secret)
        answer = await world.http.post("/v1/mail/brevo/events", json=spam, headers=headers, auth=login)
        assert answer.json() == {"blocked": 1}
    monkeypatch.setattr(settings, "email_provider", "console")
    await world.browser().submit("/forgot-password", email=person.email)
    await world.work()
    assert [m["to"] for m in channels.console_outbox] == [person.email]


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("locale", ["fa", "en"])
def test_every_alert_has_words_with_the_values_it_gets(locale: str, ended: bool) -> None:
    from wanger_platform.modules.operations.catalog import KINDS, words

    given = {
        "component_down": {"component": "API"},
        "job_failed": {"job": "x"},
        "cost_high": {"day": "2026-01-01", "amount": "6.00"},
        "usage_unusual": {"what": "credits", "amount": "9", "usual": "1", "day": "2026-01-01"},
        "messages_failing": {"failed": "5", "total": "6", "channel": "email", "error": "x"},
        "webhook_disabled": {"host": "bots.example.com"},
        "database_full": {"used": "1", "limit": "2"},
        "new_ticket": {},
    }
    assert set(given) == set(KINDS)
    for name, kind in KINDS.items():
        title, body = words(kind, locale, {"product": "bots", **given[name]}, ended=ended)
        assert title and body and "{" not in title + body


async def test_changes_by_staff_and_services_are_recorded(world: World) -> None:
    owner, service, person = await world.owner(), await world.service("bots"), await world.member("bots")
    hook = {"url": "http://127.0.0.1:9/hook", "event_types": ["bots.*"]}
    endpoint = await service("POST", "/v1/webhook-endpoints", 201, json=hook)
    path = f"/v1/webhook-endpoints/{endpoint['id']}"
    changed = await service("PATCH", path, json={"event_types": ["bots.done"]})
    assert changed["event_types"] == ["bots.done"]
    assert (await service("POST", f"{path}/secret"))["secret"] != endpoint["secret"]
    await service("DELETE", path, 204)
    assert await service("GET", "/v1/webhook-endpoints") == []
    event = {"category": "transactional", "texts": {"en": {"title": "Hi", "body": "Yo"}}}
    for _ in range(3):  # products repeat this at every start
        await service("PUT", "/v1/notification-events/bots.hi", json=event)
    category = {"name_fa": "صورت‌حساب", "name_en": "Invoices", "active": True}
    await owner("PUT", "/v1/admin/support/categories/invoices", 204, json=category)
    override = {"enabled": True, "limit_value": 5, "period": "day", "reason": "a friend of Sara"}
    await owner("PUT", f"/v1/admin/users/{person.id}/entitlements/bots/exports", 204, json=override)

    log = (await owner("GET", "/v1/admin/audit?limit=100"))["items"]
    counts = Counter(entry["action"] for entry in log)
    for action in ("webhook.updated", "webhook.secret_rotated", "webhook.deleted"):
        assert counts[action] == 1, action
    assert counts["notification_event.saved"] == 1 and counts["support_category.saved"] == 1
    assert "Sara" not in str([entry["details"] for entry in log]), "free text belongs into the erasable note"
    assert "a friend of Sara" in [entry["note"] for entry in log]


async def test_maintenance_of_other_products_stays_hidden(world: World) -> None:
    owner, admin = await world.owner(), await world.staff("admin", "bots")
    for product in ("bots", "duo"):
        component = {
            "product_slug": product,
            "name_fa": product,
            "name_en": product,
            "heartbeat_seconds": 300,
        }
        await owner("PUT", f"/v1/admin/status/components/{product}", json=component)
        await world.sql(
            "INSERT INTO status.maintenance_windows (id, title, components, starts_at, ends_at) "
            "VALUES (:i, :t, :c, now(), now() + interval '1 hour')",
            i=uuid.uuid4(),
            t=product,
            c=[product],
        )
    assert len(await owner("GET", "/v1/admin/status/maintenance")) == 2
    assert [m["title"] for m in await admin("GET", "/v1/admin/status/maintenance")] == ["bots"]


def test_rollback_over_two_later_migrations(
    scratch: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two releases from the future, each with a real additive migration, then back to this one."""
    import shutil

    from wanger_platform import cli

    today, future = cli.MIGRATIONS, tmp_path / "migrations"
    shutil.copytree(today, future, ignore=shutil.ignore_patterns("__pycache__"))
    head = "0002"
    steps = {
        "9001": (
            "op.add_column('users', sa.Column('nickname', sa.String(20)), schema='identity')",
            "op.drop_column('users', 'nickname', schema='identity')",
        ),
        "9002": (
            "op.create_table('badges', sa.Column('id', sa.Integer(), primary_key=True), schema='identity')",
            "op.drop_table('badges', schema='identity')",
        ),
    }

    def release(revision: str) -> None:
        nonlocal head
        up, down = steps[revision]
        (future / "versions" / f"{revision}_example.py").write_text(
            f"import sqlalchemy as sa\nfrom alembic import op\n"
            f"revision, down_revision, branch_labels, depends_on = '{revision}', '{head}', None, None\n"
            f"def upgrade():\n    {up}\ndef downgrade():\n    {down}\n"
        )
        head = revision
        monkeypatch.setattr(cli, "MIGRATIONS", future)
        cli.migrate()
        assert scratch.execute("SELECT version_num FROM core.alembic_version").fetchone() == (revision,)

    def person(email: str) -> None:
        scratch.execute(
            "INSERT INTO identity.users (id, email, display_name) VALUES (gen_random_uuid(), %s, 'A')",
            (email,),
        )

    cli.migrate()
    person("before@example.com")
    release("9001")
    release("9002")
    person("between@example.com")

    monkeypatch.setattr(cli, "MIGRATIONS", today)  # the rollback: this release starts again
    capsys.readouterr()
    cli.migrate()
    assert "newer than this release" in capsys.readouterr().out
    asyncio.run(_seed_and_count())
    person("after@example.com")
    assert scratch.execute("SELECT version_num FROM core.alembic_version").fetchone() == ("9002",)

    monkeypatch.setattr(cli, "MIGRATIONS", future)  # and forward again
    cli.migrate()
    emails = {row[0] for row in scratch.execute("SELECT email FROM identity.users").fetchall()}
    assert emails == {"before@example.com", "between@example.com", "after@example.com"}


async def _seed_and_count() -> None:
    """Start-up work and a query with this release's models on the newer schema."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from wanger_platform.modules.identity.models import User
    from wanger_platform.seed import seed

    url = get_settings().database_url.get_secret_value().replace("postgresql://", "postgresql+psycopg://")
    engine = create_async_engine(url)
    async with AsyncSession(engine) as session:
        await seed(session)
        assert len((await session.scalars(select(User))).all()) == 2
    await engine.dispose()


async def _now(world: World, kind: str) -> None:
    async with session_scope() as session:
        await jobs.enqueue(session, kind)
        await session.commit()
    await world.work()


async def test_unusual_use_is_reported_once_a_day(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    owner, person = await world.owner(), await world.member("bots")

    async def spend(amount: int, days_ago: int) -> None:
        await world.sql(
            "INSERT INTO billing.credit_transactions "
            "(id, user_id, kind, amount, balance_after, source, idempotency_key, details, created_at) VALUES "
            "(:i, :u, 'consumption', :a, 0, 'bots', :k, '{}', now() - make_interval(days => :d))",
            i=uuid.uuid4(),
            u=person.id,
            a=-amount,
            k=uuid.uuid4().hex,
            d=days_ago,
        )

    async def found() -> list[dict[str, Any]]:
        items = (await owner("GET", "/v1/admin/alerts"))["items"]
        return [a for a in items if a["kind"] == "usage_unusual"]

    for day in range(1, 7):
        await spend(700, day)
    await spend(2_000, 0)
    await _now(world, "billing.watch")
    assert await found() == [], "a busy day is not an alarm"
    await spend(2_000, 0)
    await _now(world, "billing.watch")
    (alert,) = await found()
    assert "bots" in alert["title_en"]
    await owner("POST", f"/v1/admin/alerts/{alert['id']}/resolve", 204)
    await _now(world, "billing.watch")
    assert len(await found()) == 1, "closed by a person: the same day does not come back"

    monkeypatch.setattr(get_settings(), "alert_usage_min_requests", 50)
    await world.sql(
        "INSERT INTO connect.api_usage (day, credential, product_slug, requests, errors, limited) "
        "VALUES (current_date, 'key:x', 'duo', 60, 0, 0)"
    )
    await _now(world, "connect.watch")
    assert "duo" in (await found())[0]["title_en"]


async def test_failing_notifications_raise_one_alert(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    owner, service = await world.owner(), await world.service("bots")
    people = [await world.member("bots") for _ in range(6)]
    event = {
        "category": "transactional",
        "channels": ["email"],
        "texts": {"en": {"title": "Hi", "body": "Yo"}},
    }
    await service("PUT", "/v1/notification-events/bots.hi", json=event)
    real = channels.send_email
    broken = True

    async def send(to: str, *rest: Any) -> None:
        if broken and to != owner.email:
            raise channels.Permanent("mail: HTTP 401")
        await real(to, *rest)

    monkeypatch.setattr(channels, "send_email", send)

    async def notify(receivers: list[Any]) -> None:
        for person in receivers:
            message = {"user_id": str(person.id), "event": "bots.hi", "idempotency_key": uuid.uuid4().hex}
            await service("POST", "/v1/notifications", 202, json=message)
        await world.work()

    async def alerts() -> list[str]:
        items = (await owner("GET", "/v1/admin/alerts?open=true"))["items"]
        return [a["kind"] for a in items]

    await notify(people[:4])
    await _now(world, "notifications.watch")
    assert await alerts() == [], "a few failures are normal"
    await notify(people[4:])
    channels.console_outbox.clear()
    await _now(world, "notifications.watch")
    await _now(world, "notifications.watch")
    assert await alerts() == ["messages_failing"]
    assert [m["to"] for m in channels.console_outbox] == [owner.email]
    assert "HTTP 401" in channels.console_outbox[0]["text"]
    broken = False
    await world.sql("UPDATE notifications.deliveries SET created_at = created_at - interval '3 hours'")
    await _now(world, "notifications.watch")
    assert await alerts() == ["messages_failing"], "silence is not recovery"
    await notify(people[:1])
    await _now(world, "notifications.watch")
    assert await alerts() == []


def test_the_contract_names_every_event_the_platform_publishes() -> None:
    import re
    from pathlib import Path

    import wanger_platform
    from wanger_platform.modules.connect.events import EVENTS

    source = "".join(p.read_text() for p in (Path(wanger_platform.__file__).parent / "modules").rglob("*.py"))
    published = set(re.findall(r'"type": "([a-z]+\.[a-z]+)"', source))
    published |= set(re.findall(r'connect\.publish\(session, product, "([a-z.]+)"', source))
    assert published == set(EVENTS)
