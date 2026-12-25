"""JSON API of Wanger ID."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Form, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from wanger_platform.core import lifecycle, ratelimit, tokens
from wanger_platform.core.errors import conflict, forbidden, not_found
from wanger_platform.core.models import AuditEntry, AuditNote
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff, user
from wanger_platform.modules.identity import factors, oauth
from wanger_platform.modules.identity import service as accounts
from wanger_platform.modules.identity.models import (
    ClientGrant,
    Identity,
    Membership,
    OAuthClient,
    SecurityEvent,
    User,
)

router = APIRouter()
Locale = Literal["fa", "en"]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- OpenID Connect ---------------------------------------------------------------------------------------------


@router.get("/.well-known/openid-configuration", tags=["OpenID Connect"])
async def openid_configuration(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "public, max-age=3600"
    return oauth.discovery()


@router.get("/.well-known/jwks.json", tags=["OpenID Connect"])
async def jwks(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "public, max-age=3600"
    return {"keys": tokens.keyring().jwks}


def _oauth_error(error: oauth.OAuthError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Basic"} if error.status == 401 else None
    return JSONResponse({"error": error.code, "error_description": error.description}, error.status, headers)


Text = Annotated[str | None, Form()]


@router.post("/oauth/token", tags=["OpenID Connect"])
async def token(
    request: Request,
    session: SessionDep,
    grant_type: Annotated[str, Form()],
    authorization: Annotated[str | None, Header()] = None,
    client_id: Text = None,
    client_secret: Text = None,
    code: Text = None,
    redirect_uri: Text = None,
    code_verifier: Text = None,
    refresh_token: Text = None,
    scope: Text = None,
) -> Response:
    """Token endpoint (RFC 6749): `authorization_code` with PKCE, `refresh_token`, `client_credentials`."""
    ratelimit.enforce(f"token:{request.state.client_ip}", 120)
    try:
        client = await oauth.authenticate_client(session, authorization, client_id, client_secret)
        if grant_type == "authorization_code":
            body = await oauth.exchange_code(
                session, client, code or "", redirect_uri or "", code_verifier or ""
            )
        elif grant_type == "refresh_token":
            body = await oauth.refresh(session, client, refresh_token or "", scope)
        elif grant_type == "client_credentials":
            body = oauth.client_credentials(client, scope)
        else:
            raise oauth.OAuthError("unsupported_grant_type", "this grant is not supported")
        await session.commit()
    except oauth.OAuthError as error:
        return _oauth_error(error)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/oauth/revoke", tags=["OpenID Connect"])
async def revoke(
    session: SessionDep,
    token: Annotated[str, Form()],
    authorization: Annotated[str | None, Header()] = None,
    client_id: Text = None,
    client_secret: Text = None,
) -> Response:
    """Revoke a refresh token and everything issued from it (RFC 7009)."""
    try:
        client = await oauth.authenticate_client(session, authorization, client_id, client_secret)
    except oauth.OAuthError as error:
        return _oauth_error(error)
    await oauth.revoke(session, client, token)
    await session.commit()
    return Response(status_code=200)


@router.post("/oauth/introspect", tags=["OpenID Connect"])
async def introspect(
    session: SessionDep,
    token: Annotated[str, Form()],
    authorization: Annotated[str | None, Header()] = None,
    client_id: Text = None,
    client_secret: Text = None,
) -> Response:
    """Online check of an access token (RFC 7662), for actions where a ten-minute-old answer is not enough."""
    try:
        client = await oauth.authenticate_client(session, authorization, client_id, client_secret)
        if client.secret_hash is None:
            raise oauth.OAuthError("invalid_client", "client authentication is required", 401)
    except oauth.OAuthError as error:
        return _oauth_error(error)
    inactive = JSONResponse({"active": False})
    principal = await oauth.resolve(session, token)
    if principal is None or principal.product != client.product_slug:
        return inactive
    try:
        claims = tokens.verify(token, audience=tokens.PLATFORM_AUDIENCE)
    except jwt.PyJWTError:  # pragma: no cover - expired between the two checks
        return inactive
    return JSONResponse(
        {"active": True, "token_type": "Bearer", **claims, "scope": " ".join(principal.scopes)}
    )


@router.get("/oauth/userinfo", tags=["OpenID Connect"])
async def userinfo(session: SessionDep, principal: Principal = user("openid")) -> dict[str, Any]:
    person = await session.get_one(User, principal.uid)
    return {"sub": str(person.id), **oauth.profile_claims(person, list(principal.scopes))}


# --- the signed-in user -----------------------------------------------------------------------------------------


class Me(Out):
    id: uuid.UUID
    email: str | None
    display_name: str
    locale: Locale
    created_at: datetime


class MeUpdate(BaseModel):
    display_name: str | None = Field(None, max_length=120)
    locale: Locale | None = None


class SessionOut(Out):
    id: uuid.UUID
    user_agent: str
    ip_prefix: str
    auth_method: str
    created_at: datetime
    last_seen_at: datetime
    current: bool = False


class SecurityEventOut(Out):
    id: uuid.UUID
    kind: str
    ip_prefix: str
    user_agent: str
    created_at: datetime


class ConsentIn(BaseModel):
    granted: bool


@router.get("/v1/me", response_model=Me, tags=["Account"])
async def me(session: SessionDep, principal: Principal = user("account")) -> Any:
    return await session.get_one(User, principal.uid)


@router.patch("/v1/me", response_model=Me, tags=["Account"])
async def update_me(body: MeUpdate, session: SessionDep, principal: Principal = user("account")) -> Any:
    person = await session.get_one(User, principal.uid)
    if body.display_name is not None:
        person.display_name = body.display_name.strip()
    if body.locale is not None:
        person.locale = body.locale
    await session.commit()
    await session.refresh(person)
    return person


@router.get("/v1/me/sessions", response_model=list[SessionOut], tags=["Account"])
async def my_sessions(session: SessionDep, principal: Principal = user("account")) -> Any:
    rows = [SessionOut.model_validate(s) for s in await accounts.active_sessions(session, principal.uid)]
    for row in rows:
        row.current = row.id == principal.session_id
    return rows


@router.delete("/v1/me/sessions/{session_id}", status_code=204, tags=["Account"])
async def end_my_session(
    session_id: uuid.UUID, session: SessionDep, principal: Principal = user("account")
) -> None:
    if not await accounts.revoke_sessions(session, principal.uid, only=session_id):
        raise not_found("Session")
    accounts.record(session, principal.uid, "session_revoked", None)
    await session.commit()


@router.delete("/v1/me/sessions", status_code=204, tags=["Account"])
async def end_all_my_sessions(session: SessionDep, principal: Principal = user("account")) -> None:
    """Sign out everywhere, including the calling device."""
    await accounts.revoke_sessions(session, principal.uid)
    accounts.record(session, principal.uid, "all_sessions_revoked", None)
    await session.commit()


@router.get("/v1/me/security-events", response_model=Page[SecurityEventOut], tags=["Account"])
async def my_security_events(
    session: SessionDep, page: Paging, principal: Principal = user("account")
) -> Any:
    query = select(SecurityEvent).where(SecurityEvent.user_id == principal.uid)
    return await paginate(session, query, SecurityEvent.id, page)


@router.get("/v1/me/identities", tags=["Account"])
async def my_identities(session: SessionDep, principal: Principal = user("account")) -> list[dict[str, Any]]:
    rows = await session.scalars(select(Identity).where(Identity.user_id == principal.uid))
    return [{"provider": i.provider, "linked_at": i.created_at} for i in rows]


@router.delete("/v1/me/identities/{provider}", status_code=204, tags=["Account"])
async def unlink_identity(
    provider: Literal["google", "telegram"], session: SessionDep, principal: Principal = user("account")
) -> None:
    accounts.require_recent_login(principal.auth_time)
    await accounts.unlink(session, await session.get_one(User, principal.uid), provider)
    await session.commit()


@router.post("/v1/me/telegram-link-code", tags=["Account"])
async def telegram_link_code(session: SessionDep, principal: Principal = user("account")) -> dict[str, Any]:
    """A code the user sends to any Wanger bot within ten minutes to link that Telegram account."""
    code = await accounts.issue_token(session, principal.uid, "link_telegram")
    await session.commit()
    return {"code": code, "expires_in": int(accounts.TOKEN_LIFETIMES["link_telegram"].total_seconds())}


@router.get("/v1/me/consents", tags=["Account"])
async def my_consents(session: SessionDep, principal: Principal = user("account")) -> dict[str, bool]:
    return await accounts.consents(session, principal.uid)


@router.put("/v1/me/consents/{purpose}", tags=["Account"])
async def change_consent(
    purpose: Literal["analytics", "marketing"],
    body: ConsentIn,
    session: SessionDep,
    principal: Principal = user("account"),
) -> dict[str, bool]:
    await accounts.set_consent(session, principal.uid, purpose, body.granted)
    await session.commit()
    return await accounts.consents(session, principal.uid)


@router.get("/v1/me/applications", tags=["Account"])
async def my_applications(
    session: SessionDep, principal: Principal = user("account")
) -> list[dict[str, Any]]:
    rows = await session.execute(
        select(OAuthClient.id, OAuthClient.name, ClientGrant.scopes, ClientGrant.created_at)
        .join(ClientGrant, ClientGrant.client_id == OAuthClient.id)
        .where(ClientGrant.user_id == principal.uid)
    )
    return [
        {"client_id": r.id, "name": r.name, "scopes": r.scopes, "authorized_at": r.created_at} for r in rows
    ]


@router.delete("/v1/me/applications/{client_id}", status_code=204, tags=["Account"])
async def remove_application(
    client_id: str, session: SessionDep, principal: Principal = user("account")
) -> None:
    if not await oauth.revoke_grant(session, principal.uid, client_id):
        raise not_found("Application")
    await session.commit()


@router.get("/v1/me/export", tags=["Account"])
async def export_me(session: SessionDep, principal: Principal = user("account")) -> dict[str, Any]:
    """Everything the Platform stores about the user, from all modules."""
    ratelimit.enforce(f"export:{principal.uid}", 5, 3600)
    return await lifecycle.export_user(session, principal.uid)


@router.delete("/v1/me", status_code=204, tags=["Account"])
async def delete_me(session: SessionDep, principal: Principal = user("account")) -> None:
    """Erase the account in every module. Needs a sign-in from the last ten minutes."""
    accounts.require_recent_login(principal.auth_time)
    await accounts.delete_account(session, principal.uid)
    await session.commit()


# --- product services -------------------------------------------------------------------------------------------


class TelegramUser(BaseModel):
    telegram_user_id: int = Field(gt=0, lt=2**52)
    display_name: str = Field("", max_length=120)
    locale: Locale = "fa"


class TelegramLink(BaseModel):
    telegram_user_id: int = Field(gt=0, lt=2**52)
    code: str = Field(min_length=8, max_length=40)


class ServiceUser(BaseModel):
    id: uuid.UUID
    display_name: str
    locale: Locale
    roles: list[str]


async def _service_user(session: SessionDep, person: User, product: str) -> ServiceUser:
    roles = {r.role for r in await accounts.roles_of(session, person.id) if r.product_slug in (None, product)}
    return ServiceUser(
        id=person.id, display_name=person.display_name, locale=person.locale, roles=sorted(roles)
    )


@router.post("/v1/users/telegram", response_model=ServiceUser, tags=["Users (service)"])
async def sync_telegram(
    body: TelegramUser, session: SessionDep, principal: Principal = service("users:link")
) -> Any:
    """Get (or create) the Wanger user behind a Telegram account. The product must have verified the Telegram id
    itself, from a bot update or a validated Mini App `initData`."""
    if principal.test:
        raise forbidden("Test credentials cannot create users", "test_credential")
    person = await accounts.sync_telegram_user(
        session, principal.product, body.telegram_user_id, body.display_name, body.locale
    )
    await session.commit()
    return await _service_user(session, person, principal.product)


@router.post("/v1/users/telegram/link", response_model=ServiceUser, tags=["Users (service)"])
async def link_telegram(
    body: TelegramLink, session: SessionDep, principal: Principal = service("users:link")
) -> Any:
    """Redeem a code the user created on their account page. A Telegram-only profile is merged into the account."""
    if principal.test:
        raise forbidden("Test credentials cannot link users", "test_credential")
    ratelimit.enforce(f"link:{body.telegram_user_id}", 5, 600)
    person = await accounts.link_telegram(session, principal.product, body.telegram_user_id, body.code)
    await session.commit()
    return await _service_user(session, person, principal.product)


@router.get("/v1/users/{user_id}", response_model=ServiceUser, tags=["Users (service)"])
async def read_user(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = service("users:read")
) -> Any:
    return await _service_user(
        session, await accounts.member(session, user_id, principal.product), principal.product
    )


# --- administration ---------------------------------------------------------------------------------------------


class AdminUser(Out):
    id: uuid.UUID
    email: str | None
    email_verified_at: datetime | None
    display_name: str
    locale: str
    status: str
    created_at: datetime


class RoleIn(BaseModel):
    role: Literal["owner", "admin", "support", "analyst"]
    product: str | None = Field(None, pattern=r"^[a-z][a-z0-9-]{1,39}$")


class StatusIn(BaseModel):
    status: Literal["active", "suspended"]
    reason: str = Field(min_length=3, max_length=300)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class BlockIn(BaseModel):
    blocked: bool
    reason: str = Field(min_length=3, max_length=300)


class AuditOut(Out):
    id: uuid.UUID
    actor_kind: str
    actor_id: str
    action: str
    target_type: str
    target_id: str
    details: dict[str, Any]
    note: str | None = Field(
        None, description="Free text of the staff member; erased with the user it is about"
    )
    request_id: str | None
    created_at: datetime


def _global(principal: Principal) -> None:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")


@router.get("/v1/admin/me", tags=["Administration"])
async def admin_me(session: SessionDep, principal: Principal = staff("support", "analyst")) -> dict[str, Any]:
    roles = await accounts.roles_of(session, principal.uid)
    return {"user_id": principal.uid, "roles": [{"role": r.role, "product": r.product_slug} for r in roles]}


@router.get("/v1/admin/users", response_model=Page[AdminUser], tags=["Administration"])
async def list_users(
    session: SessionDep,
    page: Paging,
    q: Annotated[str, Query(max_length=100)] = "",
    principal: Principal = staff("admin"),
) -> Any:
    query = select(User)
    if principal.staff_products is not None:
        members = select(Membership.user_id).where(Membership.product_slug.in_(principal.staff_products))
        query = query.where(User.id.in_(members))
    if q:
        pattern = q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        query = query.where(or_(User.email.ilike(f"%{pattern}%"), User.display_name.ilike(f"%{pattern}%")))
    return await paginate(session, query, User.id, page)


@router.get("/v1/admin/users/{user_id}", tags=["Administration"])
async def read_admin_user(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = staff("admin")
) -> dict[str, Any]:
    person = await session.get(User, user_id)
    products = (await session.scalars(select(Membership).where(Membership.user_id == user_id))).all()
    if person is None or not (
        principal.staff_products is None or any(principal.may_see(m.product_slug) for m in products)
    ):
        raise not_found("User")
    providers = (await session.scalars(select(Identity.provider).where(Identity.user_id == user_id))).all()
    return {
        **AdminUser.model_validate(person).model_dump(),
        "providers": list(providers),
        "second_factor": await factors.active(session, user_id),
        "products": [
            {"product": m.product_slug, "blocked": m.blocked}
            for m in products
            if principal.may_see(m.product_slug)
        ],
        "roles": [
            {"role": r.role, "product": r.product_slug} for r in await accounts.roles_of(session, user_id)
        ],
    }


@router.put("/v1/admin/users/{user_id}/status", status_code=204, tags=["Administration"])
async def set_user_status(
    user_id: uuid.UUID,
    body: StatusIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    """Suspend or restore an account. Suspension ends every session at once."""
    _global(principal)
    person = await session.get(User, user_id)
    if person is None:
        raise not_found("User")
    roles = {r.role for r in await accounts.roles_of(session, user_id)}
    if "owner" in roles:
        raise conflict("owner_protected", "Remove the owner role first")
    if "admin" in roles and not any(
        r.role == "owner" for r in await accounts.roles_of(session, principal.uid)
    ):
        raise forbidden("Only an owner can suspend or restore an administrator", "missing_role")
    person.status = body.status
    if body.status == "suspended":
        await accounts.revoke_sessions(session, user_id)
    audit(session, request, principal, f"user.{body.status}", "user", user_id, note=body.reason)
    await session.commit()


@router.post("/v1/admin/users/{user_id}/second-factor/reset", status_code=204, tags=["Administration"])
async def reset_factor(
    user_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("owner"),
) -> None:
    """Switch two-step verification off for somebody who lost it. Make sure first who is asking."""
    person = await session.get(User, user_id)
    if person is None or not await factors.active(session, user_id):
        raise not_found("Second factor")
    await accounts.reset_second_factor(session, person)
    audit(session, request, principal, "second_factor.reset", "user", user_id, note=body.reason)
    await session.commit()


@router.put("/v1/admin/users/{user_id}/products/{product}", status_code=204, tags=["Administration"])
async def block_member(
    user_id: uuid.UUID,
    product: str,
    body: BlockIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    """Block or unblock one user in one product."""
    membership = await session.get(Membership, (user_id, product))
    if membership is None or not principal.may_see(product):
        raise not_found("Membership")
    membership.blocked = body.blocked
    audit(
        session, request, principal, "membership.blocked" if body.blocked else "membership.unblocked",
        "user", user_id, note=body.reason, product=product,
    )  # fmt: skip
    await session.commit()


@router.post("/v1/admin/users/{user_id}/roles", status_code=204, tags=["Administration"])
async def grant_role(
    user_id: uuid.UUID,
    body: RoleIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("owner"),
) -> None:
    if body.role == "owner" and body.product:
        raise conflict("owner_is_global", "The owner role covers the whole platform")
    if await session.get(User, user_id) is None:
        raise not_found("User")
    await accounts.set_role(session, user_id, body.role, body.product)
    audit(session, request, principal, "role.granted", "user", user_id, **body.model_dump())
    await session.commit()


@router.delete("/v1/admin/users/{user_id}/roles/{role}", status_code=204, tags=["Administration"])
async def remove_role(
    user_id: uuid.UUID,
    role: Literal["owner", "admin", "support", "analyst"],
    request: Request,
    session: SessionDep,
    product: str | None = None,
    principal: Principal = staff("owner"),
) -> None:
    await accounts.drop_role(session, user_id, role, product)
    audit(session, request, principal, "role.removed", "user", user_id, role=role, product=product)
    await session.commit()


@router.get("/v1/admin/audit", response_model=Page[AuditOut], tags=["Administration"])
async def read_audit(
    session: SessionDep,
    page: Paging,
    action: Annotated[
        str | None, Query(max_length=80, description="Exact, or a group such as `user.`")
    ] = None,
    actor_id: Annotated[str | None, Query(max_length=80)] = None,
    target_id: Annotated[str | None, Query(max_length=80)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    principal: Principal = staff("owner"),
) -> Any:
    query = select(AuditEntry)
    if action:
        exact = AuditEntry.action == action
        query = query.where(
            AuditEntry.action.startswith(action, autoescape=True) if action[-1] == "." else exact
        )
    if actor_id:
        query = query.where(AuditEntry.actor_id == actor_id)
    if target_id:
        query = query.where(AuditEntry.target_id == target_id)
    if since:
        query = query.where(AuditEntry.created_at >= since)
    if until:
        query = query.where(AuditEntry.created_at < until)
    found = await paginate(session, query, AuditEntry.id, page)
    ids = [entry.id for entry in found["items"]]
    notes = {
        n.audit_id: n.text
        for n in await session.scalars(select(AuditNote).where(AuditNote.audit_id.in_(ids)))
    }
    items = [AuditOut.model_validate(e).model_copy(update={"note": notes.get(e.id)}) for e in found["items"]]
    return {**found, "items": items}


@router.get("/v1/admin/overview/users", tags=["Administration"])
async def user_counts(session: SessionDep, principal: Principal = staff("analyst")) -> dict[str, Any]:
    query = select(Membership.product_slug, func.count()).group_by(Membership.product_slug)
    if principal.staff_products is not None:
        query = query.where(Membership.product_slug.in_(principal.staff_products))
    members = {slug: count for slug, count in (await session.execute(query)).all()}
    total = None
    if principal.staff_products is None:
        total = await session.scalar(select(func.count()).select_from(User))
    return {"total": total, "by_product": members}
