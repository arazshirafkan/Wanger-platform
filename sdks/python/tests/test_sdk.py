from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from wanger_sdk import AsyncWangerPlatform, TokenVerifier, WangerError, WangerPlatform, client, verify_webhook

ISSUER = "https://p.test"


class Platform:
    def __init__(self, *answers: Any) -> None:
        self.answers, self.seen = list(answers), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers.pop(0) if self.answers else (200, {})
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], json=answer[1])

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.seen]


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "_pause", lambda _: 0)


@pytest.fixture(params=["blocking", "async"])
def run(request: pytest.FixtureRequest) -> Callable[..., Any]:
    """The same test for both clients."""

    def call(platform: Platform, method: str, *args: Any, **kwargs: Any) -> Any:
        transport = httpx.MockTransport(platform)
        if request.param == "blocking":
            with WangerPlatform(ISSUER, "wk_test_x", transport=transport) as wanger:
                return getattr(wanger, method)(*args, **kwargs)

        async def go() -> Any:
            async with AsyncWangerPlatform(ISSUER, "wk_test_x", transport=transport) as wanger:
                return await getattr(wanger, method)(*args, **kwargs)

        return asyncio.run(go())

    return call


def test_a_repeated_write_keeps_its_key(run: Callable[..., Any]) -> None:
    platform = Platform(httpx.ConnectError("x"), (503, "waking up"), (200, {"balance": 5}))
    assert run(platform, "consume_credits", "u1", 2, "ai") == {"balance": 5}
    assert len({b["idempotency_key"] for b in platform.bodies()}) == 1 and len(platform.seen) == 3
    assert platform.seen[0].headers["authorization"] == "Bearer wk_test_x"


def test_refusals_are_not_repeated(run: Callable[..., Any]) -> None:
    error = {"code": "quota_exceeded", "message": "no", "request_id": "r", "details": {"limit": 1}}
    platform = Platform((429, {"error": error}))
    with pytest.raises(WangerError) as caught:
        run(platform, "record_usage", "u1", "exports")
    assert caught.value.code == "quota_exceeded" and caught.value.details == {"limit": 1}
    assert len(platform.seen) == 1


def test_writes_without_a_key_are_sent_once(run: Callable[..., Any]) -> None:
    platform = Platform((503, None))
    with pytest.raises(WangerError):
        run(platform, "publish", "course.finished")
    assert len(platform.seen) == 1


def test_spend_refunds_when_the_block_fails() -> None:
    platform = Platform((200, {"transaction_id": "t1"}))
    with (
        WangerPlatform(ISSUER, "k", transport=httpx.MockTransport(platform)) as wanger,
        pytest.raises(RuntimeError),
        wanger.spend("u1", 2, "ai"),
    ):
        raise RuntimeError("model is down")
    assert [r.url.path for r in platform.seen] == ["/v1/credits/consume", "/v1/credits/refund"]
    assert platform.bodies()[1]["idempotency_key"] == "refund:t1"


def test_webhooks() -> None:
    body = json.dumps(
        {"id": "e", "type": "a.b", "product": "duo", "created_at": "", "data": {"x": 1}}
    ).encode()

    def sign(stamp: int, secret: str = "s") -> str:
        digest = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
        return f"t={stamp},v1={digest}"

    now = int(time.time())
    assert verify_webhook(body, sign(now), "s").data == {"x": 1}
    for raw, signature in (
        (body, sign(now, "other")),
        (body + b" ", sign(now)),
        (body, sign(now - 900)),
        (body, None),
        (body, "t=1,v1"),
        (body, "t=٣,v1=x"),
    ):
        with pytest.raises(ValueError):
            verify_webhook(raw, signature, "s")


def test_tokens_verify_offline() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = {**json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key())), "kid": "k1", "alg": "ES256"}
    platform = Platform(*[(200, {"keys": [jwk]})] * 3)
    verifier = TokenVerifier(ISSUER, "duo", transport=httpx.MockTransport(platform))
    good = {"iss": ISSUER, "aud": ["product:duo"], "sub": "u1", "scope": "openid", "exp": time.time() + 60}

    def make(kid: str = "k1", typ: str = "at+jwt", **claims: Any) -> str:
        return jwt.encode({**good, **claims}, key, algorithm="ES256", headers={"kid": kid, "typ": typ})

    assert verifier.verify(make(), "openid")["sub"] == "u1"
    verifier.verify(make())
    for bad in (
        make(aud=["product:academy"]),
        make(iss="https://evil.test"),
        make(exp=time.time() - 60),
        make(kid="k2"),
        make(typ="JWT"),
    ):
        with pytest.raises(jwt.InvalidTokenError):
            verifier.verify(bad)
    with pytest.raises(jwt.InvalidTokenError):
        verifier.verify(make(), "admin")
    assert len(platform.seen) == 1, "unknown keys do not cause a request each"


def test_flags_are_kept_and_survive_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = (200, {"flags": {"new_menu": True}, "settings": {"limit": 3}})
    platform = Platform(answer, (503, {}), (503, {}), (503, {}))
    with WangerPlatform(ISSUER, "wk_test_x", transport=httpx.MockTransport(platform)) as wanger:
        assert wanger.flag("new_menu", "u1") and wanger.flag("new_menu", "u1")
        assert wanger.flag("unknown", "u1", default=True) is False
        assert len(platform.seen) == 1 and platform.seen[0].url.query == b"user_id=u1"
        clock = time.monotonic() + 61
        monkeypatch.setattr(client.time, "monotonic", lambda: clock)
        assert wanger.flag("new_menu", "u1"), "the last answer counts while the platform is away"
        assert wanger.flag("new_menu", "u1") and len(platform.seen) == 4, "and it is not asked again at once"


def test_flags_without_any_answer_use_the_default() -> None:
    async def go() -> None:
        platform = Platform(*[(503, {})] * 3)
        async with AsyncWangerPlatform(
            ISSUER, "wk_test_x", transport=httpx.MockTransport(platform)
        ) as wanger:
            assert await wanger.flag("new_menu", "u1", default=True) is True
            platform.answers = [(200, {"flags": {}, "settings": {"limit": 3}})]
            assert await wanger.setting("limit") == 3
            assert await wanger.setting("other", "x") == "x"

    asyncio.run(go())
