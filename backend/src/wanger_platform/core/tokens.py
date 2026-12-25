"""Signed tokens (ES256). Products verify them offline with the public JWKS, so a Platform outage does not
sign anybody out before the token expires."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from functools import lru_cache
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.ids import uuid7

PLATFORM_AUDIENCE = "wanger-platform"
_PEM = re.compile(r"-----BEGIN PUBLIC KEY-----.+?-----END PUBLIC KEY-----", re.S)


def product_audience(slug: str) -> str:
    return f"product:{slug}"


def _b64(number: int) -> str:
    return base64.urlsafe_b64encode(number.to_bytes(32, "big")).rstrip(b"=").decode()


def _jwk(key: ec.EllipticCurvePublicKey) -> dict[str, str]:
    numbers = key.public_numbers()
    core = {"crv": "P-256", "kty": "EC", "x": _b64(numbers.x), "y": _b64(numbers.y)}
    # RFC 7638 thumbprint: the key id follows from the key itself.
    digest = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).digest()
    return core | {"use": "sig", "alg": "ES256", "kid": base64.urlsafe_b64encode(digest)[:22].decode()}


def generate_private_key() -> str:
    return (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        .decode()
    )


class KeyRing:
    def __init__(self, private_pem: str, previous_public: str) -> None:
        # Hosting dashboards often store multi-line values with literal \n.
        private_pem = private_pem.replace("\\n", "\n")
        private = serialization.load_pem_private_key(private_pem.encode(), None)
        if not isinstance(private, ec.EllipticCurvePrivateKey):
            raise ValueError("WP_JWT_PRIVATE_KEY must be an EC P-256 key")
        self.private = private
        current = _jwk(private.public_key())
        self.kid = current["kid"]
        self.jwks = [current]
        self.public: dict[str, ec.EllipticCurvePublicKey] = {self.kid: private.public_key()}
        for pem in _PEM.findall(previous_public.replace("\\n", "\n")):
            key = serialization.load_pem_public_key(pem.encode())
            if not isinstance(key, ec.EllipticCurvePublicKey):
                raise ValueError("WP_JWT_PREVIOUS_PUBLIC_KEYS must hold EC P-256 keys")
            entry = _jwk(key)
            self.jwks.append(entry)
            self.public[entry["kid"]] = key


@lru_cache
def keyring() -> KeyRing:
    settings = get_settings()
    # Outside deployments a throw-away key is fine: restarting signs everybody out.
    pem = settings.jwt_private_key.get_secret_value() or generate_private_key()
    return KeyRing(pem, settings.jwt_previous_public_keys)


def sign(claims: dict[str, Any], *, seconds: int, kind: str) -> str:
    issued = int(now().timestamp())
    body = {
        "iss": get_settings().public_url,
        "iat": issued,
        "exp": issued + seconds,
        "jti": uuid7().hex,
        **claims,
    }
    ring = keyring()
    return jwt.encode(body, ring.private, algorithm="ES256", headers={"kid": ring.kid, "typ": kind})


def verify(token: str, *, audience: str, kind: str = "at+jwt", leeway: int = 0) -> dict[str, Any]:
    """Raises jwt.PyJWTError. The algorithm is fixed, never taken from the token."""
    header = jwt.get_unverified_header(token)
    key = keyring().public.get(str(header.get("kid")))
    if key is None or header.get("typ") != kind:
        raise jwt.InvalidTokenError("unknown key or token type")
    claims: dict[str, Any] = jwt.decode(
        token,
        key,
        algorithms=["ES256"],
        audience=audience,
        issuer=get_settings().public_url,
        leeway=leeway,
        options={"require": ["exp", "iat", "sub", "aud", "iss"]},
    )
    return claims
