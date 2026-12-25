"""The published Python SDK against the real application: every method once, so the two cannot drift apart."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from tests.helpers import World

sys.path.insert(0, str(Path(__file__).parents[2] / "sdks" / "python" / "src"))
from wanger_sdk import AsyncWangerPlatform, TokenVerifier, WangerError


async def test_every_sdk_method_reaches_the_api(world: World, app: FastAPI) -> None:
    owner, service = await world.owner(), await world.service("bots")
    await owner(
        "PUT",
        "/v1/admin/plans/free",
        json={
            "name_fa": "رایگان",
            "name_en": "Free",
            "monthly_credits": 10,
            "features": [{"product_slug": "bots", "feature": "ask", "limit_value": 1, "period": "day"}],
        },
    )
    await owner("PUT", "/v1/admin/analytics/bots/definitions/asked", json={"description": "x"})
    component = {"product_slug": "bots", "name_fa": "ربات", "name_en": "Bot", "heartbeat_seconds": 600}
    await owner("PUT", "/v1/admin/status/components/helper", json=component)

    transport = httpx.ASGITransport(app)
    async with AsyncWangerPlatform("http://platform.test", service.token, transport=transport) as sdk:
        person = (await sdk.user_from_telegram(77, "Sara"))["id"]
        assert (await sdk.user(person))["display_name"] == "Sara"
        assert (await sdk.check(person, "ask"))["allowed"] is True
        assert [e["feature"] for e in await sdk.entitlements(person)] == ["ask"]
        await sdk.record_usage(person, "ask")
        with pytest.raises(WangerError) as refused:
            await sdk.record_usage(person, "ask")
        assert refused.value.code == "quota_exceeded"
        with pytest.raises(RuntimeError):
            async with sdk.spend(person, 4, "ai"):
                raise RuntimeError("model is down")
        assert (await sdk.credits(person))["balance"] == 10
        await sdk.report_cost("2026-12-25", "gemini", "tokens", 1000, 2500)
        texts = {
            "en": {"title": "Hi {name}", "body": "Welcome"},
            "fa": {"title": "سلام {name}", "body": "خوش آمدید"},
        }
        await sdk.define_notification("bots.hello", {"category": "social", "texts": texts})
        sent = await sdk.notify(person, "bots.hello", {"name": "Sara"})
        assert sent["id"]
        assert (await sdk.track([{"name": "asked"}]))["accepted"] == 1
        assert (await sdk.publish("bots.answered", {"n": 1}))["event_id"]
        assert await sdk.heartbeat("helper") is None
        with pytest.raises(WangerError):
            await sdk.link_telegram(77, "WRONG-CODE")
        with pytest.raises(WangerError):
            await sdk.cancel_notification(uuid.uuid4())


async def test_the_sdk_verifies_real_tokens(world: World) -> None:
    person = await (await world.member("duo")).in_product("duo")
    keys = (await world.http.get("/.well-known/jwks.json")).json()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=keys))
    claims = TokenVerifier("http://platform.test", "duo", transport=transport).verify(person.token, "openid")
    assert claims["sub"] == str(person.id)
