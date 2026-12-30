"""Checks that work without calling the platform: access tokens and webhook signatures."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt


class TokenVerifier:
    """Verifies Wanger ID access tokens offline, so sign-in keeps working while the platform is down.

    A session that ended is noticed when its token expires (10 minutes at most). Raises `jwt.InvalidTokenError`.
    """

    def __init__(self, issuer: str, product: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._issuer, self._audience, self._transport = issuer, f"product:{product}", transport
        self._keys: dict[str, Any] = {}
        self._loaded_at = -60.0

    def verify(self, token: str, scope: str | None = None) -> dict[str, Any]:
        header = jwt.get_unverified_header(token)
        if header.get("typ") != "at+jwt":
            raise jwt.InvalidTokenError("not a Wanger access token")
        claims: dict[str, Any] = jwt.decode(
            token,
            self._key(str(header.get("kid"))),
            algorithms=["ES256"],
            audience=self._audience,
            issuer=self._issuer,
            leeway=5,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        if scope is not None and scope not in str(claims.get("scope", "")).split():
            raise jwt.InvalidTokenError(f"missing scope {scope}")
        return claims

    def _key(self, kid: str) -> Any:
        # Unknown key ids reload at most once a minute, so forged tokens cannot make us hammer the platform.
        if kid not in self._keys and time.monotonic() - self._loaded_at >= 60:
            try:
                with httpx.Client(transport=self._transport, timeout=10) as http:
                    keys = http.get(f"{self._issuer}/.well-known/jwks.json").raise_for_status().json()["keys"]
            except httpx.HTTPError as exc:
                raise jwt.InvalidTokenError("cannot load the signing keys") from exc
            self._loaded_at = time.monotonic()
            self._keys = {k["kid"]: jwt.PyJWK(k).key for k in keys}
        if kid not in self._keys:
            raise jwt.InvalidTokenError("unknown signing key")
        return self._keys[kid]


@dataclass(frozen=True)
class WebhookEvent:
    id: str
    type: str
    product: str
    created_at: str
    data: dict[str, Any]


def verify_webhook(raw_body: bytes, signature: str | None, secret: str, tolerance: int = 300) -> WebhookEvent:
    """Check the `Wanger-Signature` header and return the event; raises ValueError.

    Pass the raw body, not parsed JSON. Deliveries can repeat: remember `event.id` and skip what you have handled.
    """
    parts = dict(p.strip().split("=", 1) for p in (signature or "").split(",") if "=" in p)
    stamp = parts.get("t", "")
    if not stamp.isascii() or not stamp.isdigit() or "v1" not in parts:
        raise ValueError("webhook signature is missing")
    if abs(time.time() - int(stamp)) > tolerance:
        raise ValueError("webhook is too old")
    expected = hmac.new(secret.encode(), stamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), parts["v1"].encode()):
        raise ValueError("webhook signature is wrong")
    return WebhookEvent(**json.loads(raw_body))
