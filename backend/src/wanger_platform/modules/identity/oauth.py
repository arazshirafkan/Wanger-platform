"""The OAuth 2.0 / OpenID Connect protocol: authorization code with PKCE, refresh rotation, client credentials."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

import jwt
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import tokens
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import invalid
from wanger_platform.core.ids import uuid7
from wanger_platform.core.principal import Principal
from wanger_platform.core.scopes import SERVICE_SCOPES, USER_SCOPES
from wanger_platform.core.security import hash_token, new_token, pkce_challenge, same
from wanger_platform.modules.identity import service
from wanger_platform.modules.identity.models import (
    AuthorizationCode,
    ClientGrant,
    OAuthClient,
    RefreshToken,
    Session,
    User,
)

CODE_LIFETIME = timedelta(seconds=60)
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


class OAuthError(Exception):
    """Reported in the RFC 6749 format instead of the API's own error format."""

    def __init__(self, code: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.code, self.description, self.status = code, description, status


def discovery() -> dict[str, Any]:
    base = get_settings().public_url
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "userinfo_endpoint": f"{base}/oauth/userinfo",
        "jwks_uri": f"{base}/.well-known/jwks.json",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "introspection_endpoint": f"{base}/oauth/introspect",
        "end_session_endpoint": f"{base}/oauth/logout",
        "scopes_supported": sorted(USER_SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["ES256"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post", "none"],
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
        "claims_supported": [
            "sub", "iss", "aud", "exp", "iat", "auth_time", "nonce", "amr", "sid",
            "name", "locale", "email", "email_verified",
        ],
        "ui_locales_supported": ["fa", "en"],
    }  # fmt: skip


def check_redirect_uri(uri: str) -> str:
    """Rules for registering a redirect URI. At sign-in the comparison is exact."""
    parts = urlsplit(uri)
    if not parts.scheme or parts.fragment or parts.username or "*" in uri or len(uri) > 500:
        raise invalid("invalid_redirect_uri", f"Not a valid redirect URI: {uri[:100]}")
    local = parts.hostname in ("localhost", "127.0.0.1")
    custom = "." in parts.scheme or "-" in parts.scheme  # private-use schemes of mobile apps
    if parts.scheme == "https" and parts.hostname:
        return uri
    if (parts.scheme == "http" and local) or custom:
        return uri
    raise invalid("invalid_redirect_uri", "Redirect URIs must use https (http only for localhost)")


async def active_client(session: AsyncSession, client_id: str) -> OAuthClient | None:
    client = await session.get(OAuthClient, client_id)
    return client if client is not None and client.status == "active" else None


async def authenticate_client(
    session: AsyncSession, authorization: str | None, client_id: str | None, client_secret: str | None
) -> OAuthClient:
    if authorization and authorization.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(authorization[6:], validate=True).decode()
            raw_id, raw_secret = decoded.split(":", 1)
        except (binascii.Error, ValueError) as exc:
            raise OAuthError("invalid_client", "malformed client credentials", 401) from exc
        client_id, client_secret = unquote(raw_id), unquote(raw_secret)
    client = await active_client(session, client_id) if client_id else None
    if client is None:
        raise OAuthError("invalid_client", "unknown client", 401)
    if client.secret_hash is not None and not (
        client_secret and same(client.secret_hash, hash_token(client_secret))
    ):
        raise OAuthError("invalid_client", "client authentication failed", 401)
    return client


# --- authorization endpoint -------------------------------------------------------------------------------------


def with_query(uri: str, **values: str | None) -> str:
    query = urlencode({k: v for k, v in values.items() if v is not None})
    return f"{uri}{'&' if urlsplit(uri).query else '?'}{query}"


def parse_scopes(client: OAuthClient, scope: str) -> list[str]:
    asked = list(dict.fromkeys(scope.split()))
    if "openid" not in asked:
        raise OAuthError("invalid_scope", "the scope must include openid")
    refused = [s for s in asked if s not in client.scopes or s not in USER_SCOPES]
    if refused:
        raise OAuthError("invalid_scope", f"not allowed for this client: {' '.join(refused)[:100]}")
    return asked


def check_challenge(challenge: str | None, method: str | None) -> str:
    if method != "S256" or not challenge or not _CHALLENGE.fullmatch(challenge):
        raise OAuthError("invalid_request", "PKCE with code_challenge_method=S256 is required")
    return challenge


async def needs_consent(session: AsyncSession, client: OAuthClient, user: User, scopes: list[str]) -> bool:
    if client.first_party:
        return False
    grant = await session.get(ClientGrant, (user.id, client.id))
    return grant is None or not set(scopes) <= set(grant.scopes)


async def remember_consent(session: AsyncSession, client: OAuthClient, user: User, scopes: list[str]) -> None:
    statement = insert(ClientGrant).values(user_id=user.id, client_id=client.id, scopes=scopes)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["user_id", "client_id"], set_={"scopes": statement.excluded.scopes}
        )
    )
    service.record(session, user.id, "application_authorized", None, client=client.name)


async def revoke_grant(session: AsyncSession, user_id: uuid.UUID, client_id: str) -> bool:
    grant = await session.get(ClientGrant, (user_id, client_id))
    if grant is None:
        return False
    await session.delete(grant)
    sessions = select(Session.id).where(Session.user_id == user_id)
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.client_id == client_id, RefreshToken.session_id.in_(sessions))
        .values(revoked_at=now())
    )
    return True


async def issue_code(
    session: AsyncSession,
    client: OAuthClient,
    login: Session,
    redirect_uri: str,
    scopes: list[str],
    nonce: str | None,
    challenge: str,
) -> str:
    raw = new_token("wac_")
    session.add(
        AuthorizationCode(
            code_hash=hash_token(raw),
            client_id=client.id,
            session_id=login.id,
            redirect_uri=redirect_uri,
            scopes=scopes,
            nonce=nonce,
            code_challenge=challenge,
            expires_at=now() + CODE_LIFETIME,
        )
    )
    return raw


# --- token endpoint ---------------------------------------------------------------------------------------------


def profile_claims(user: User, scopes: list[str]) -> dict[str, Any]:
    claims: dict[str, Any] = {}
    if "profile" in scopes:
        claims |= {"name": user.display_name, "locale": user.locale}
    if "email" in scopes and user.email:
        claims |= {"email": user.email, "email_verified": user.email_verified_at is not None}
    return claims


async def _token_response(
    session: AsyncSession,
    client: OAuthClient,
    login: Session,
    user: User,
    scopes: list[str],
    family: uuid.UUID,
    nonce: str | None,
) -> dict[str, Any]:
    settings = get_settings()
    product_roles = sorted(
        {
            r.role
            for r in await service.roles_of(session, user.id)
            if client.first_party and r.product_slug in (None, client.product_slug)
        }
    )
    shared = {
        "sub": str(user.id),
        "sid": str(login.id),
        "auth_time": int(login.auth_time.timestamp()),
        "amr": login.auth_method.split("+"),
    }
    access = tokens.sign(
        {
            **shared,
            # A product must check that its own audience is present: a token for one product is useless at another.
            "aud": [tokens.PLATFORM_AUDIENCE, tokens.product_audience(client.product_slug)],
            "client_id": client.id,
            "product": client.product_slug,
            "scope": " ".join(scopes),
            "roles": product_roles,
        },
        seconds=settings.access_token_seconds,
        kind="at+jwt",
    )
    id_claims = {**shared, "aud": client.id, **profile_claims(user, scopes)}
    if nonce:
        id_claims["nonce"] = nonce
    body: dict[str, Any] = {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": settings.access_token_seconds,
        "scope": " ".join(scopes),
        "id_token": tokens.sign(id_claims, seconds=settings.access_token_seconds, kind="JWT"),
    }
    if "offline_access" in scopes:
        raw = new_token("wrt_")
        expires = min(now() + timedelta(days=settings.refresh_token_days), login.expires_at)
        session.add(
            RefreshToken(
                token_hash=hash_token(raw),
                family_id=family,
                session_id=login.id,
                client_id=client.id,
                scopes=scopes,
                expires_at=expires,
            )
        )
        body["refresh_token"] = raw
    return body


async def _revoke_family(session: AsyncSession, family: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now())
    )


async def exchange_code(
    session: AsyncSession, client: OAuthClient, code: str, redirect_uri: str, verifier: str
) -> dict[str, Any]:
    failure = OAuthError("invalid_grant", "the authorization code is not valid")
    row = await session.scalar(
        select(AuthorizationCode).where(AuthorizationCode.code_hash == hash_token(code)).with_for_update()
    )
    if row is None or row.client_id != client.id:
        raise failure
    if row.used_family is not None:
        # The code leaked: whoever used it first may be the attacker, so nobody keeps the tokens.
        await _revoke_family(session, row.used_family)
        await session.commit()
        raise failure
    if row.expires_at <= now() or row.redirect_uri != redirect_uri:
        raise failure
    if not _VERIFIER.fullmatch(verifier) or not same(pkce_challenge(verifier), row.code_challenge):
        raise failure
    found = await service.session_by_id(session, row.session_id)
    if found is None:
        raise failure
    family = uuid7()
    row.used_family = family
    return await _token_response(session, client, found[0], found[1], row.scopes, family, row.nonce)


async def refresh(session: AsyncSession, client: OAuthClient, raw: str, scope: str | None) -> dict[str, Any]:
    failure = OAuthError("invalid_grant", "the refresh token is not valid")
    row = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw)).with_for_update()
    )
    if row is None or row.client_id != client.id or row.revoked_at is not None or row.expires_at <= now():
        raise failure
    if row.used_at is not None:
        # Rotation makes every token single use, so a second use means a copy exists.
        await _revoke_family(session, row.family_id)
        login = await session.get(Session, row.session_id)
        if login is not None:
            service.record(session, login.user_id, "refresh_token_reused", None, client=client.name)
        await session.commit()
        raise failure
    found = await service.session_by_id(session, row.session_id)
    if found is None:
        raise failure
    scopes = [s for s in row.scopes if s in client.scopes]  # a client may have lost a scope since
    if scope:
        asked = scope.split()
        if not set(asked) <= set(scopes):
            raise OAuthError("invalid_scope", "a refresh cannot add scopes")
        scopes = asked
    row.used_at = now()
    return await _token_response(session, client, found[0], found[1], scopes, row.family_id, None)


def client_credentials(client: OAuthClient, scope: str | None) -> dict[str, Any]:
    if client.secret_hash is None:
        raise OAuthError("unauthorized_client", "public clients cannot use this grant")
    available = [s for s in client.scopes if s in SERVICE_SCOPES]
    asked = scope.split() if scope else available
    if not asked or not set(asked) <= set(available):
        raise OAuthError("invalid_scope", "not allowed for this client")
    seconds = get_settings().access_token_seconds
    access = tokens.sign(
        {
            "sub": client.id,
            "aud": [tokens.PLATFORM_AUDIENCE],
            "client_id": client.id,
            "product": client.product_slug,
            "scope": " ".join(asked),
        },
        seconds=seconds,
        kind="at+jwt",
    )
    return {"access_token": access, "token_type": "Bearer", "expires_in": seconds, "scope": " ".join(asked)}


async def revoke(session: AsyncSession, client: OAuthClient, raw: str) -> None:
    row = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw)))
    if row is not None and row.client_id == client.id:
        await _revoke_family(session, row.family_id)


# --- resource server --------------------------------------------------------------------------------------------


async def resolve(session: AsyncSession, raw: str) -> Principal | None:
    if not raw.startswith("eyJ"):
        return None
    try:
        claims = tokens.verify(raw, audience=tokens.PLATFORM_AUDIENCE)
    except jwt.PyJWTError:
        return None
    client = await active_client(session, str(claims.get("client_id")))
    if client is None:
        return None
    scopes = frozenset(str(claims.get("scope", "")).split()) & frozenset(client.scopes)
    if "sid" not in claims:
        return Principal(
            kind="service",
            scopes=scopes,
            product=client.product_slug,
            client_id=client.id,
            test=client.restricted_to is not None,
        )
    found = await service.session_by_id(session, uuid.UUID(claims["sid"]))
    if found is None:
        return None
    login, user = found
    return Principal(
        kind="user",
        scopes=scopes,
        product=client.product_slug,
        client_id=client.id,
        user_id=user.id,
        session_id=login.id,
        auth_time=login.auth_time,
        auth_method=login.auth_method,
    )
