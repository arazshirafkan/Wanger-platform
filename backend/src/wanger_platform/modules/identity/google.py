"""Google as an upstream OpenID provider (authorization code + PKCE)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105
JWKS = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")


@dataclass(frozen=True)
class GoogleProfile:
    subject: str
    email: str
    email_verified: bool
    name: str


def enabled() -> bool:
    settings = get_settings()
    return bool(settings.google_client_id and settings.google_client_secret.get_secret_value())


def callback_url() -> str:
    return f"{get_settings().public_url}/login/google/callback"


def authorize_url(state: str, nonce: str, challenge: str) -> str:
    query = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": callback_url(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZE}?{urlencode(query)}"


@lru_cache
def _keys() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(JWKS, cache_keys=True, timeout=10)


def read_claims(token: str, key: Any, nonce: str) -> GoogleProfile:
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=get_settings().google_client_id,
        leeway=30,
        options={"require": ["exp", "iat", "sub", "aud", "iss"]},
    )
    if claims["iss"] not in ISSUERS or claims.get("nonce") != nonce:
        raise jwt.InvalidTokenError("issuer or nonce mismatch")
    return GoogleProfile(
        subject=str(claims["sub"]),
        email=str(claims.get("email", "")).lower(),
        email_verified=claims.get("email_verified") is True,
        name=str(claims.get("name", ""))[:120],
    )


async def exchange(code: str, verifier: str, nonce: str) -> GoogleProfile:
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                TOKEN,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret.get_secret_value(),
                    "redirect_uri": callback_url(),
                    "code_verifier": verifier,
                },
            )
            response.raise_for_status()
            token = response.json()["id_token"]
        key = await asyncio.to_thread(_keys().get_signing_key_from_jwt, token)
        return read_claims(token, key.key, nonce)
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, ValueError) as exc:
        raise AppError(502, "google_sign_in_failed", "Google sign-in did not complete, try again") from exc
