from __future__ import annotations

import json
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tests.helpers import World
from tests.test_connect import Receiver, receiver  # noqa: F401
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.modules.notifications import channels, webpush
from wanger_platform.modules.notifications.catalog import render

EVENT = {
    "category": "reminder",
    "channels": ["email", "telegram"],
    "texts": {
        "fa": {"title": "یادآوری {course}", "body": "نوبت درس {course} است."},
        "en": {"title": "Reminder: {course}", "body": "Time for {course}."},
    },
}


async def _send(world: World, product: str = "academy", **event: object) -> tuple[object, object, dict]:  # type: ignore[type-arg]
    service = await world.service(product)
    person = await world.member(product, locale="en")
    key = f"{product}.lesson_due"
    await service("PUT", f"/v1/notification-events/{key}", json={**EVENT, **event})
    body = {
        "user_id": str(person.id),
        "event": key,
        "values": {"course": "Python"},
        "idempotency_key": "lesson-0001",
        "link": "https://academy.test/lesson",
    }
    return service, person, body


async def test_send_once_in_the_persons_language(world: World) -> None:
    service, person, body = await _send(world)
    first = await service("POST", "/v1/notifications", 202, json=body)
    again = await service("POST", "/v1/notifications", 202, json=body)
    assert first["id"] == again["id"]
    await world.work()
    assert [m["subject"] for m in channels.console_outbox] == ["Reminder: Python"]
    detail = await service("GET", f"/v1/notifications/{first['id']}")
    assert {d["channel"]: d["status"] for d in detail["deliveries"]} == {
        "email": "sent",
        "telegram": "skipped",
    }
    inbox = await person("GET", "/v1/me/notifications")
    assert inbox["items"][0]["body"] == "Time for Python."
    assert (await person("GET", "/v1/me/notifications/unread-count")) == {"unread": 1}
    await person("POST", "/v1/me/notifications/read", 204)
    assert (await person("GET", "/v1/me/notifications/unread-count")) == {"unread": 0}


async def test_refusals(world: World) -> None:
    service, _, body = await _send(world)
    details = await service.refused(
        400, "missing_values", "POST", "/v1/notifications", json={**body, "values": {}}
    )
    assert details == {"missing": ["course"]}
    await service.refused(
        400, "unknown_event", "POST", "/v1/notifications", json={**body, "event": "academy.nope"}
    )
    await service.refused(400, "invalid_key", "PUT", "/v1/notification-events/duo.stolen", json=EVENT)
    await service("PUT", "/v1/notification-events/academy.x", 422, json={**EVENT, "category": "security"})
    other = await world.service("duo")
    await other.refused(404, "not_found", "POST", "/v1/notifications", json=body)
    test_key = await world.service("academy", environment="test")
    await test_key.refused(403, "test_key", "POST", "/v1/notifications", json=body)


async def test_preferences_count_at_sending_time(world: World) -> None:
    service, person, body = await _send(world)
    at = (now() + timedelta(hours=2)).isoformat()
    await service("POST", "/v1/notifications", 202, json={**body, "send_at": at})
    await world.work()
    assert channels.console_outbox == [] and (await person("GET", "/v1/me/notifications"))["items"] == []
    off = {"product": "academy", "category": "reminder", "channel": "email", "enabled": False}
    await person("PUT", "/v1/me/notification-preferences", json=off)
    await world.later(hours=3)
    assert channels.console_outbox == []
    assert len((await person("GET", "/v1/me/notifications"))["items"]) == 1, "the inbox always has it"
    await person.refused(
        409,
        "security_required",
        "PUT",
        "/v1/me/notification-preferences",
        json={**off, "category": "security"},
    )


async def test_cancel_scheduled(world: World) -> None:
    service, person, body = await _send(world)
    at = (now() + timedelta(hours=2)).isoformat()
    sent = await service("POST", "/v1/notifications", 202, json={**body, "send_at": at})
    await service("DELETE", f"/v1/notifications/{sent['id']}", 204)
    await world.later(hours=3)
    assert (await person("GET", "/v1/me/notifications"))["items"] == []
    await service.refused(404, "not_found", "DELETE", f"/v1/notifications/{sent['id']}")


async def test_sensitive_products_reveal_nothing_outside(world: World) -> None:
    service, person, body = await _send(world, "medtrack")
    await service("POST", "/v1/notifications", 202, json=body)
    await world.work()
    mail = channels.console_outbox[-1]
    assert "MedTrack" in mail["subject"]
    assert "Python" not in json.dumps(mail) and "academy.test" not in json.dumps(mail)
    assert "Python" in (await person("GET", "/v1/me/notifications"))["items"][0]["title"]


async def test_a_product_only_sees_its_own_inbox(world: World) -> None:
    service, person, body = await _send(world, "medtrack")
    await service("POST", "/v1/notifications", 202, json=body)
    await world.work()
    game = await person.in_product("duo")
    assert (await game("GET", "/v1/me/notifications"))["items"] == []
    await game.refused(
        403, "wrong_product", "GET", "/v1/me/notification-preferences", params={"product": "medtrack"}
    )


async def test_marketing_needs_consent(world: World) -> None:
    service, person, body = await _send(world, category="marketing")
    await service("POST", "/v1/notifications", 202, json=body)
    await world.work()
    assert channels.console_outbox == []
    await person("PUT", "/v1/me/consents/marketing", json={"granted": True})
    await service("POST", "/v1/notifications", 202, json={**body, "idempotency_key": "lesson-0002"})
    await world.work()
    assert len(channels.console_outbox) == 1


async def test_temporary_failures_are_retried(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, body = await _send(world)
    attempts = []

    async def flaky(*args: object) -> None:
        attempts.append(args)
        if len(attempts) < 3:
            raise channels.Temporary("provider: HTTP 503")

    monkeypatch.setattr(channels, "send_email", flaky)
    sent = await service("POST", "/v1/notifications", 202, json=body)
    await world.work()
    await world.later(hours=1)
    await world.later(hours=1)
    email = (await service("GET", f"/v1/notifications/{sent['id']}"))["deliveries"][0]
    assert (email["status"], email["attempts"]) == ("sent", 3)


async def test_daily_mail_budget_spares_account_mail(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "email_daily_notifications", 0)
    service, person, body = await _send(world)
    await service("POST", "/v1/notifications", 202, json=body)
    await world.browser().submit("/forgot-password", email=person.email)
    await world.work()
    assert len(channels.console_outbox) == 1 and "/reset-password" in channels.console_outbox[0]["text"]


async def test_web_push_reaches_the_browser_and_forgets_gone_ones(
    world: World,
    receiver: Receiver,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    private, public = webpush.generate_keys()
    monkeypatch.setattr(get_settings(), "vapid_private_key", SecretStr(private))
    monkeypatch.setattr(get_settings(), "vapid_public_key", public)
    service, person, body = await _send(world, channels=["web_push"])
    browser_key = ec.generate_private_key(ec.SECP256R1())
    subscription = {
        "endpoint": receiver.url,
        "keys": {
            "p256dh": webpush.b64(webpush._point(browser_key.public_key())),
            "auth": webpush.b64(b"a" * 16),
        },
    }
    await person("POST", "/v1/me/push-subscriptions", 204, json=subscription)
    await service("POST", "/v1/notifications", 202, json=body)
    await world.work()
    headers, content = receiver.requests[0]
    assert headers["content-encoding"] == "aes128gcm" and headers["authorization"].startswith("vapid t=")
    assert b"Python" not in content
    receiver.status = 410
    await service("POST", "/v1/notifications", 202, json={**body, "idempotency_key": "lesson-0002"})
    await world.work()
    assert (await world.sql("SELECT count(*) FROM notifications.push_subscriptions"))[0][0] == 0
    bad = {**subscription, "keys": {"p256dh": "AAAA", "auth": "AAAA"}}
    await person("POST", "/v1/me/push-subscriptions", 422, json=bad)


def test_web_push_encryption_matches_rfc_8291() -> None:
    """The example of RFC 8291, appendix A."""
    sender = ec.derive_private_key(
        int.from_bytes(webpush.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1()
    )
    body = webpush.encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        salt=webpush.unb64("DGv6ra1nlYgDCS1FRnbzlw"),
        sender=sender,
    )
    assert webpush.b64(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
        "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_templates_cannot_reach_into_objects() -> None:
    assert render("{a} {a.__class__} {b}", {"a": "x"}) == "x {a.__class__} "
