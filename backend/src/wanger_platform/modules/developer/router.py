"""Wanger Developer Platform: accounts, applications, sandbox and review."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from wanger_platform.core import ratelimit
from wanger_platform.core.clock import now
from wanger_platform.core.errors import conflict, forbidden, not_found
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, staff, user
from wanger_platform.core.scopes import THIRD_PARTY_SERVICE_SCOPES
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.developer import service as developers
from wanger_platform.modules.developer.models import Application, DeveloperAccount, SdkRelease
from wanger_platform.modules.identity import api as identity

router = APIRouter()
TERMS_VERSION = "2026-12"
HttpsUrl = Annotated[str, Field(max_length=300, pattern=r"^https://")]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AccountIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    website: HttpsUrl | None = None
    accept_terms: Literal[True]


class AccountOut(Out):
    name: str
    website: str | None
    status: str
    created_at: datetime


class ApplicationIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=10, max_length=1000)
    kind: Literal["public", "confidential"] = "public"
    redirect_uris: list[str] = Field(min_length=1, max_length=10)
    homepage_url: HttpsUrl | None = None
    privacy_url: HttpsUrl | None = None

    @field_validator("name")
    @classmethod
    def not_official(cls, value: str) -> str:
        if "wanger" in value.casefold():
            raise ValueError("the name must not look like an official Wanger product")
        return value


class ApplicationUpdate(BaseModel):
    description: str | None = Field(None, min_length=10, max_length=1000)
    redirect_uris: list[str] | None = Field(None, min_length=1, max_length=10)
    homepage_url: HttpsUrl | None = None
    privacy_url: HttpsUrl | None = None


class ApplicationOut(Out):
    id: uuid.UUID
    name: str
    description: str
    client_id: str
    status: str
    review_note: str | None
    homepage_url: str | None
    privacy_url: str | None
    created_at: datetime


class NewApplication(ApplicationOut):
    client_secret: str | None = Field(None, description="Shown once, for confidential applications")


class AdminApplicationOut(ApplicationOut):
    owner_id: uuid.UUID
    product_slug: str


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(min_length=1)

    @field_validator("scopes")
    @classmethod
    def allowed(cls, scopes: list[str]) -> list[str]:
        if refused := sorted(set(scopes) - THIRD_PARTY_SERVICE_SCOPES):
            raise ValueError(f"not available to outside applications: {', '.join(refused)}")
        return sorted(set(scopes))


class KeyOut(Out):
    id: uuid.UUID
    name: str
    prefix: str
    environment: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class NewKey(KeyOut):
    key: str


class SdkIn(BaseModel):
    status: Literal["current", "supported", "deprecated"]
    api_version: str = Field("v1", pattern=r"^v[0-9]+$")
    released_on: date
    notes: str = Field("", max_length=1000)


class SdkOut(SdkIn, Out):
    language: str
    version: str


class Review(BaseModel):
    decision: Literal["approve", "send_back", "suspend"]
    note: str = Field("", max_length=500)


# --- public -----------------------------------------------------------------------------------------------------


@router.get("/v1/developer/platform", tags=["Developer platform"])
async def platform(session: SessionDep) -> dict[str, Any]:
    """API versions, SDK releases and what outside applications may use."""
    releases = await session.scalars(
        select(SdkRelease).order_by(SdkRelease.language, SdkRelease.released_on.desc())
    )
    return {
        "api_versions": [{"version": "v1", "status": "current", "documentation": "/docs"}],
        "scopes": sorted(THIRD_PARTY_SERVICE_SCOPES),
        "sdks": [SdkOut.model_validate(r).model_dump() for r in releases],
        "terms_version": TERMS_VERSION,
    }


# --- developers -------------------------------------------------------------------------------------------------


@router.get("/v1/developer/account", response_model=AccountOut, tags=["Developer platform"])
async def read_account(session: SessionDep, principal: Principal = user("developer")) -> Any:
    return await developers.account(session, principal.uid)


@router.post("/v1/developer/account", response_model=AccountOut, status_code=201, tags=["Developer platform"])
async def create_account(
    body: AccountIn, session: SessionDep, principal: Principal = user("developer")
) -> Any:
    contact = await identity.contact(session, principal.uid)
    if contact is None or contact.email is None:
        raise forbidden("A developer needs a verified e-mail address", "email_not_verified")
    if await session.get(DeveloperAccount, principal.uid) is not None:
        raise conflict("account_exists", "You already have a developer account")
    account = DeveloperAccount(
        user_id=principal.uid, name=body.name, website=body.website, terms_version=TERMS_VERSION
    )
    session.add(account)
    await session.commit()
    await session.refresh(account)
    return account


@router.get("/v1/developer/applications", response_model=list[ApplicationOut], tags=["Developer platform"])
async def list_applications(session: SessionDep, principal: Principal = user("developer")) -> Any:
    await developers.account(session, principal.uid)
    query = select(Application).where(Application.owner_id == principal.uid).order_by(Application.id)
    return (await session.scalars(query)).all()


@router.post(
    "/v1/developer/applications", response_model=NewApplication, status_code=201, tags=["Developer platform"]
)
async def create_application(
    body: ApplicationIn, request: Request, session: SessionDep, principal: Principal = user("developer")
) -> Any:
    ratelimit.enforce(f"application:{principal.uid}", 10, 86_400)
    app, secret = await developers.create(session, principal.uid, **body.model_dump())
    audit(session, request, principal, "application.created", "application", app.id)
    await session.commit()
    await session.refresh(app)
    return {**ApplicationOut.model_validate(app).model_dump(), "client_secret": secret}


@router.patch(
    "/v1/developer/applications/{application_id}", response_model=ApplicationOut, tags=["Developer platform"]
)
async def update_application(
    application_id: uuid.UUID,
    body: ApplicationUpdate,
    request: Request,
    session: SessionDep,
    principal: Principal = user("developer"),
) -> Any:
    app = await developers.application(session, principal.uid, application_id)
    for field, value in body.model_dump(exclude_unset=True, exclude={"redirect_uris"}).items():
        if value is not None or field != "description":
            setattr(app, field, value)
    if body.redirect_uris is not None:
        await identity.update_client(
            session, app.product_slug, app.client_id, redirect_uris=body.redirect_uris
        )
    audit(session, request, principal, "application.updated", "application", app.id)
    await session.commit()
    return app


@router.post(
    "/v1/developer/applications/{application_id}/submit",
    response_model=ApplicationOut,
    tags=["Developer platform"],
)
async def submit(
    application_id: uuid.UUID, session: SessionDep, principal: Principal = user("developer")
) -> Any:
    """Ask for approval to serve other people."""
    app = await developers.application(session, principal.uid, application_id)
    if app.status != "sandbox":
        raise conflict("wrong_status", "Only a sandbox application can be submitted")
    if not app.homepage_url or not app.privacy_url:
        raise conflict("incomplete", "Add a homepage and a privacy policy first")
    app.status, app.review_note = "in_review", None
    await session.commit()
    return app


@router.delete("/v1/developer/applications/{application_id}", status_code=204, tags=["Developer platform"])
async def delete_application(
    application_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = user("developer")
) -> None:
    app = await developers.application(session, principal.uid, application_id)
    await developers.remove(session, app)
    audit(session, request, principal, "application.deleted", "application", application_id)
    await session.commit()


@router.get(
    "/v1/developer/applications/{application_id}/keys",
    response_model=list[KeyOut],
    tags=["Developer platform"],
)
async def list_keys(
    application_id: uuid.UUID, session: SessionDep, principal: Principal = user("developer")
) -> Any:
    app = await developers.application(session, principal.uid, application_id)
    return await connect.keys_of(session, app.product_slug)


@router.post(
    "/v1/developer/applications/{application_id}/keys",
    response_model=NewKey,
    status_code=201,
    tags=["Developer platform"],
)
async def create_key(
    application_id: uuid.UUID,
    body: KeyIn,
    request: Request,
    session: SessionDep,
    principal: Principal = user("developer"),
) -> Any:
    """Sandbox applications get test keys, approved applications get live keys."""
    app = await developers.application(session, principal.uid, application_id)
    if app.status == "suspended":
        raise forbidden("This application is suspended", "application_suspended")
    await developers.account(session, principal.uid, lock=True)
    active = [k for k in await connect.keys_of(session, app.product_slug) if k.revoked_at is None]
    if len(active) >= developers.MAX_KEYS:
        raise conflict("too_many_keys", "Revoke an older key first")
    key, raw = await connect.create_key(
        session,
        product=app.product_slug,
        name=body.name,
        scopes=body.scopes,
        environment="live" if app.status == "live" else "test",
        created_by=principal.uid,
    )
    audit(session, request, principal, "api_key.created", "api_key", key.id, product=app.product_slug)
    await session.commit()
    await session.refresh(key)
    return {**KeyOut.model_validate(key).model_dump(), "key": raw}


@router.post(
    "/v1/developer/applications/{application_id}/keys/{key_id}/rotate",
    response_model=NewKey,
    status_code=201,
    tags=["Developer platform"],
)
async def rotate_key(
    application_id: uuid.UUID,
    key_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = user("developer"),
) -> Any:
    """The old key works for another 24 hours."""
    app = await developers.application(session, principal.uid, application_id)
    key, raw = await connect.rotate_key(session, app.product_slug, key_id, timedelta(hours=24), principal.uid)
    audit(session, request, principal, "api_key.rotated", "api_key", key_id, new=str(key.id))
    await session.commit()
    await session.refresh(key)
    return {**KeyOut.model_validate(key).model_dump(), "key": raw}


@router.delete(
    "/v1/developer/applications/{application_id}/keys/{key_id}",
    status_code=204,
    tags=["Developer platform"],
)
async def revoke_key(
    application_id: uuid.UUID,
    key_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = user("developer"),
) -> None:
    app = await developers.application(session, principal.uid, application_id)
    key = await connect.product_key(session, app.product_slug, key_id)
    key.revoked_at = key.revoked_at or now()
    audit(session, request, principal, "api_key.revoked", "api_key", key_id)
    await session.commit()


@router.get("/v1/developer/applications/{application_id}/usage", tags=["Developer platform"])
async def usage(
    application_id: uuid.UUID,
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    principal: Principal = user("developer"),
) -> list[dict[str, Any]]:
    app = await developers.application(session, principal.uid, application_id)
    return await connect.usage_of(session, app.product_slug, days)


# --- administration ---------------------------------------------------------------------------------------------


def _global(principal: Principal) -> None:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")


@router.get("/v1/admin/applications", response_model=Page[AdminApplicationOut], tags=["Administration"])
async def all_applications(
    session: SessionDep,
    page: Paging,
    status: Literal["sandbox", "in_review", "live", "suspended"] | None = None,
    principal: Principal = staff("admin"),
) -> Any:
    _global(principal)
    query = select(Application)
    if status:
        query = query.where(Application.status == status)
    return await paginate(session, query, Application.id, page)


@router.post(
    "/v1/admin/applications/{application_id}/review",
    response_model=AdminApplicationOut,
    tags=["Administration"],
)
async def review(
    application_id: uuid.UUID,
    body: Review,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    _global(principal)
    app = await session.get(Application, application_id)
    if app is None:
        raise not_found("Application")
    if body.decision == "approve":
        if app.status not in ("in_review", "suspended"):
            raise conflict("wrong_status", "Only a submitted or suspended application can be approved")
        await developers.approve(session, app)
    elif body.decision == "send_back":
        if app.status != "in_review":
            raise conflict("wrong_status", "Only a submitted application can be sent back")
        app.status, app.review_note = "sandbox", body.note
    else:
        await developers.suspend(session, app, body.note)
    audit(
        session,
        request,
        principal,
        f"application.{body.decision}",
        "application",
        app.id,
        about=app.owner_id,
        note=body.note,
    )
    await session.commit()
    return app


@router.put("/v1/admin/sdks/{language}/{version}", status_code=204, tags=["Administration"])
async def put_sdk(
    language: str,
    version: str,
    body: SdkIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    _global(principal)
    await session.merge(SdkRelease(language=language[:20], version=version[:40], **body.model_dump()))
    audit(session, request, principal, "sdk.saved", "sdk", f"{language}@{version}"[:80])
    await session.commit()
