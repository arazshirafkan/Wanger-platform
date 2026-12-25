from __future__ import annotations

import asyncio
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.exc import DBAPIError

from tests.helpers import Actor, Person, World
from wanger_platform.core.clock import now
from wanger_platform.modules.billing.payments import SandboxProvider


def spend(person: Person, amount: int, key: str) -> dict[str, object]:
    return {"user_id": str(person.id), "amount": amount, "feature": "ai", "idempotency_key": key}


async def _setup(world: World, credits: int = 100) -> tuple[Person, Actor]:
    await world.plan("free", credits)
    return await world.member("architect"), await world.service("architect")


async def _ledger_matches(world: World, person: Person) -> None:
    rows = await world.sql(
        "SELECT (SELECT balance FROM billing.credit_accounts WHERE user_id = :u),"
        " (SELECT coalesce(sum(amount), 0) FROM billing.credit_transactions WHERE user_id = :u),"
        " (SELECT coalesce(sum(remaining), 0) FROM billing.credit_lots WHERE user_id = :u)",
        u=person.id,
    )
    assert rows[0][0] == rows[0][1] == rows[0][2]


async def test_consume_is_idempotent(world: World) -> None:
    person, service = await _setup(world)
    first = await service("POST", "/v1/credits/consume", json=spend(person, 30, "request-1"))
    again = await service("POST", "/v1/credits/consume", json=spend(person, 30, "request-1"))
    assert first == again and first["balance"] == 70
    await service.refused(
        409, "idempotency_key_reused", "POST", "/v1/credits/consume", json=spend(person, 31, "request-1")
    )
    details = await service.refused(
        402, "insufficient_credits", "POST", "/v1/credits/consume", json=spend(person, 71, "request-2")
    )
    assert details == {"balance": 70, "required": 71}
    await _ledger_matches(world, person)


async def test_concurrent_consumption_never_overspends(world: World) -> None:
    person, service = await _setup(world)
    answers = await asyncio.gather(
        *(
            service.client.post(
                "/v1/credits/consume",
                headers={"Authorization": f"Bearer {service.token}"},
                json=spend(person, 15, f"parallel-{n}"),
            )
            for n in range(12)
        )
    )
    assert sorted(a.status_code for a in answers) == [200] * 6 + [402] * 6
    assert (await person("GET", "/v1/me/billing"))["credits"] == 10
    await _ledger_matches(world, person)


async def test_concurrent_repeats_of_one_request_count_once(world: World) -> None:
    person, service = await _setup(world)
    answers = await asyncio.gather(
        *(service("POST", "/v1/credits/consume", json=spend(person, 15, "the-same")) for _ in range(6))
    )
    assert len({a["transaction_id"] for a in answers}) == 1
    assert (await person("GET", "/v1/me/billing"))["credits"] == 85


async def test_refunds_are_bounded_and_belong_to_the_product(world: World) -> None:
    person, service = await _setup(world)
    used = await service("POST", "/v1/credits/consume", json=spend(person, 40, "job-0001"))
    refund = {"transaction_id": used["transaction_id"], "amount": 25, "idempotency_key": "refund-0001"}
    assert (await service("POST", "/v1/credits/refund", json=refund))["balance"] == 85
    assert (await service("POST", "/v1/credits/refund", json=refund))["balance"] == 85
    await service.refused(
        400,
        "refund_too_large",
        "POST",
        "/v1/credits/refund",
        json={**refund, "amount": 16, "idempotency_key": "refund-0002"},
    )
    other = await world.service("duo")
    await other.refused(
        404, "not_found", "POST", "/v1/credits/refund", json={**refund, "idempotency_key": "refund-0003"}
    )
    rest = {"transaction_id": used["transaction_id"], "idempotency_key": "refund-0004"}
    assert (await service("POST", "/v1/credits/refund", json=rest))["balance"] == 100
    await _ledger_matches(world, person)


async def test_credits_expire_and_the_next_month_allocates_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, service = await _setup(world)
    await service("POST", "/v1/credits/consume", json=spend(person, 30, "january-1"))
    later = now() + timedelta(days=32)
    monkeypatch.setattr("wanger_platform.modules.billing.credits.now", lambda: later)
    # A new token is not needed: only the ledger's clock moved.
    assert (await person("GET", "/v1/me/billing"))["credits"] == 100
    kinds = [t["kind"] for t in (await person("GET", "/v1/me/credits/transactions"))["items"]]
    assert kinds == ["allocation", "expiry", "consumption", "allocation"]
    await _ledger_matches(world, person)


async def test_the_ledger_cannot_be_rewritten(world: World) -> None:
    person, service = await _setup(world)
    await service("POST", "/v1/credits/consume", json=spend(person, 30, "request-1"))
    for statement in (
        "UPDATE billing.credit_transactions SET amount = 1",
        "DELETE FROM billing.credit_transactions",
        "TRUNCATE billing.credit_transactions",
        "DELETE FROM core.audit_log",
    ):
        if "audit" in statement:
            await world.sql(
                "INSERT INTO core.audit_log (id, actor_kind, actor_id, action, target_type, target_id, details)"
                " VALUES (gen_random_uuid(), 'system', 's', 'a', 't', 't', '{}')"
            )
        with pytest.raises(DBAPIError, match="append-only"):
            await world.sql(statement)


async def test_products_cannot_touch_strangers_or_use_test_keys(world: World) -> None:
    person, _ = await _setup(world)
    stranger = await world.service("duo")
    await stranger.refused(
        404, "not_found", "POST", "/v1/credits/consume", json=spend(person, 1, "stranger1")
    )
    test_key = await world.service("architect", environment="test")
    await test_key.refused(403, "test_key", "POST", "/v1/credits/consume", json=spend(person, 1, "test-key1"))
    reader = await world.service("architect", "entitlements:read")
    await reader.refused(
        403, "missing_scope", "POST", "/v1/credits/consume", json=spend(person, 1, "reader-01")
    )
    await person.refused(
        403, "wrong_credential_kind", "POST", "/v1/credits/consume", json=spend(person, 1, "user-0001")
    )


async def test_entitlements_resolve_override_product_then_default(world: World) -> None:
    await world.plan(
        "free",
        features=[
            {"feature": "exports", "limit_value": 2, "period": "day"},
            {"feature": "exports", "product_slug": "academy", "limit_value": 5, "period": "day"},
            {"feature": "team", "enabled": False},
        ],
    )
    person = await world.member("academy")
    await world.join(person, "duo")
    academy, duo, owner = await world.service("academy"), await world.service("duo"), await world.owner()
    check = {"user_id": str(person.id), "feature": "exports"}
    assert (await academy("POST", "/v1/entitlements/check", json=check))["limit"] == 5
    assert (await duo("POST", "/v1/entitlements/check", json=check))["limit"] == 2
    for feature in ("team", "unheard_of"):
        answer = await duo("POST", "/v1/entitlements/check", json={**check, "feature": feature})
        assert (answer["allowed"], answer["reason"]) == (False, "not_in_plan")
    path = f"/v1/admin/users/{person.id}/entitlements/duo/exports"
    await owner("PUT", path, 204, json={"limit_value": None, "reason": "tester"})
    assert (await duo("POST", "/v1/entitlements/check", json=check))["limit"] is None
    await owner("DELETE", path, 204)
    assert (await duo("POST", "/v1/entitlements/check", json=check))["limit"] == 2


async def test_quota_is_exact_under_concurrency(world: World) -> None:
    await world.plan("free", features=[{"feature": "exports", "limit_value": 5, "period": "day"}])
    person, service = await world.member("academy"), await world.service("academy")

    async def use(key: str) -> int:
        response = await service.client.post(
            "/v1/usage",
            headers={"Authorization": f"Bearer {service.token}"},
            json={"user_id": str(person.id), "feature": "exports", "idempotency_key": key},
        )
        return response.status_code

    assert sorted(await asyncio.gather(*(use(f"export-{n}") for n in range(9)))) == [200] * 5 + [429] * 4
    statuses = [await use(f"export-{n}") for n in range(9)]
    assert statuses.count(200) == 5, "repeats of counted requests still succeed, refused ones stay refused"
    everything = await service("GET", f"/v1/users/{person.id}/entitlements")
    assert [(e["feature"], e["used"], e["remaining"]) for e in everything] == [("exports", 5, 0)]


async def test_subscription_lifecycle(world: World) -> None:
    owner, person = await world.owner(), await world.member("architect")
    await world.plan("professional", 500)
    grant = {"plan_code": "professional", "days": 30, "reason": "early supporter"}
    await owner("POST", f"/v1/admin/users/{person.id}/subscription", json=grant)
    billing = await person("GET", "/v1/me/billing")
    assert (billing["plan"], billing["credits"]) == ("professional", 500)
    canceled = await person("POST", "/v1/me/subscription/cancel")
    assert canceled["cancel_at_period_end"] and canceled["status"] == "active"
    await world.sql("UPDATE billing.subscriptions SET period_end = now() - interval '1 minute'")
    assert (await person("GET", "/v1/me/billing"))["plan"] == "free"
    await world.sql("DELETE FROM core.jobs")
    await world.work()
    assert (await world.sql("SELECT status FROM billing.subscriptions"))[0][0] == "canceled"
    events = await world.sql("SELECT data->>'plan' FROM connect.events WHERE product_slug = 'architect'")
    assert [e[0] for e in events] == ["free"]


async def test_promotion_limits(world: World) -> None:
    owner = await world.owner()
    promotion = {"code": "NOWRUZ", "credits": 40, "max_redemptions": 2}
    await owner("POST", "/v1/admin/promotions", 201, json=promotion)
    people = [await world.person() for _ in range(4)]
    answers = await asyncio.gather(
        *(
            p.client.post(
                "/v1/me/promotions/redeem",
                headers={"Authorization": f"Bearer {p.token}"},
                json={"code": "nowruz"},
            )
            for p in people
        )
    )
    assert sorted(a.status_code for a in answers) == [200, 200, 404, 404]
    winner = people[[a.status_code for a in answers].index(200)]
    assert (await winner("GET", "/v1/me/billing"))["credits"] == 40


async def _payment(world: World, body: dict[str, object], signature: str | None = None) -> tuple[int, str]:
    raw = json.dumps(body).encode()
    headers = {"Sandbox-Signature": signature or SandboxProvider.signature(raw)}
    response = await world.http.post("/v1/payments/sandbox/events", content=raw, headers=headers)
    return response.status_code, response.json().get("outcome", "")


async def test_payment_events(world: World) -> None:
    person = await world.person()
    event = {
        "id": "evt_1",
        "type": "subscription.paid",
        "user_id": str(person.id),
        "subscription_ref": "sub_1",
        "plan_code": "studio",
        "period_end": (now() + timedelta(days=30)).isoformat(),
        "invoice_ref": "inv_1",
        "amount_minor": 900,
    }
    assert (await _payment(world, event, "forged"))[0] == 400
    assert await _payment(world, event) == (200, "applied")
    assert await _payment(world, event) == (200, "duplicate")
    assert (await person("GET", "/v1/me/billing"))["plan"] == "studio"
    await _payment(world, {**event, "id": "evt_2", "type": "subscription.past_due"})
    assert (await person("GET", "/v1/me/billing"))["plan"] == "studio", "a grace period follows"
    await _payment(world, {**event, "id": "evt_3", "type": "payment.refunded"})
    assert (await person("GET", "/v1/me/billing"))["plan"] == "free"
    assert [i["status"] for i in (await person("GET", "/v1/me/invoices"))["items"]] == ["refunded"]
    ghost = {**event, "id": "evt_4", "user_id": str(uuid.uuid4())}
    assert await _payment(world, ghost) == (200, "unknown_user")


async def test_there_is_no_payment_provider_when_deployed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wanger_platform.core.config import get_settings

    monkeypatch.setattr(get_settings(), "environment", "production")
    assert (await _payment(world, {}))[0] == 404


async def test_costs_and_plan_editing(world: World) -> None:
    owner, service = await world.owner(), await world.service("news")
    cost = {
        "day": str(now().date()),
        "provider": "gemini",
        "metric": "tokens",
        "quantity": 10,
        "cost_micros": 5,
    }
    await service("PUT", "/v1/costs", 204, json=cost)
    await service("PUT", "/v1/costs", 204, json={**cost, "quantity": 30, "cost_micros": 15})
    rows = await owner("GET", "/v1/admin/billing/costs")
    assert rows == [{"product": "news", "provider": "gemini", "quantity": 30, "cost_micros": 15}]
    plan = {
        "name_fa": "رایگان",
        "name_en": "Free",
        "monthly_credits": 5,
        "features": [{"feature": "exports", "limit_value": 1, "period": "day"}],
    }
    saved = await owner("PUT", "/v1/admin/plans/free", json=plan)
    assert saved["features"][0]["feature"] == "exports"
    limited = await world.staff("admin", "news")
    await limited.refused(403, "missing_role", "PUT", "/v1/admin/plans/free", json=plan)
