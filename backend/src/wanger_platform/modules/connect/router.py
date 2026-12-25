"""Wanger Connect: product registry, credentials and webhooks."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from wanger_platform.core.clock import now
from wanger_platform.core.errors import conflict, forbidden, invalid, not_found
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff
from wanger_platform.core.scopes import SERVICE_SCOPES, USER_SCOPES
from wanger_platform.core.security import encrypt, new_token
from wanger_platform.modules.connect import api
from wanger_platform.modules.connect import service as connect
from wanger_platform.modules.connect.models import ApiKey, Product, WebhookDelivery, WebhookEndpoint
from wanger_platform.modules.identity import api as identity

router = APIRouter()


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,39}$")]


class ProductIn(BaseModel):
    slug: Slug
    name_fa: str = Field(min_length=1, max_length=80)
    name_en: str = Field(min_length=1, max_length=80)
    url: str | None = Field(None, max_length=300, pattern=r"^https://")
    status: Literal["planned", "active", "retired"] = "active"
    sensitive: bool = False


class ProductUpdate(BaseModel):
    name_fa: str | None = Field(None, min_length=1, max_length=80)
    name_en: str | None = Field(None, min_length=1, max_length=80)
    url: str | None = Field(None, max_length=300, pattern=r"^https://")
    status: Literal["planned", "active", "retired"] | None = None
    sensitive: bool | None = None


class ProductOut(ProductIn, Out):
    external: bool
    created_at: datetime


class PublicProduct(Out):
    slug: str
    name_fa: str
    name_en: str
    url: str | None
    status: str


def _service_scopes(scopes: list[str]) -> list[str]:
    unknown = sorted(set(scopes) - set(SERVICE_SCOPES))
    if unknown:
        raise ValueError(f"unknown scopes: {', '.join(unknown)}")
    return sorted(set(scopes))


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(min_length=1)
    environment: Literal["live", "test"] = "live"
    expires_in_days: int | None = Field(None, ge=1, le=730)

    _scopes = field_validator("scopes")(_service_scopes)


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
    key: str = Field(description="Shown once. Only a hash is stored.")


class RotateIn(BaseModel):
    overlap_hours: int = Field(24, ge=0, le=168)


class ClientIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["public", "confidential"] = "public"
    redirect_uris: list[str] = Field(default=[], max_length=10)
    post_logout_redirect_uris: list[str] = Field(default=[], max_length=10)
    scopes: list[str] = ["openid", "profile", "email", "offline_access"]

    @field_validator("scopes")
    @classmethod
    def known(cls, scopes: list[str]) -> list[str]:
        unknown = sorted(set(scopes) - set(USER_SCOPES) - set(SERVICE_SCOPES))
        if unknown:
            raise ValueError(f"unknown scopes: {', '.join(unknown)}")
        return sorted(set(scopes))


class ClientUpdate(BaseModel):
    redirect_uris: list[str] | None = Field(None, max_length=10)
    post_logout_redirect_uris: list[str] | None = Field(None, max_length=10)
    scopes: list[str] | None = None
    status: Literal["active", "disabled"] | None = None


class ClientOut(Out):
    id: str
    product_slug: str
    name: str
    kind: str
    redirect_uris: list[str]
    post_logout_redirect_uris: list[str]
    scopes: list[str]
    first_party: bool
    status: str
    created_at: datetime


class NewClient(ClientOut):
    client_secret: str | None = Field(None, description="Shown once, for confidential clients.")


class SecretOut(BaseModel):
    secret: str


class EndpointIn(BaseModel):
    url: str = Field(max_length=500)
    event_types: list[str] = Field(min_length=1, max_length=50)

    @field_validator("event_types")
    @classmethod
    def patterns(cls, values: list[str]) -> list[str]:
        for value in values:
            base = value.removesuffix(".*")
            if value != "*" and not connect.EVENT_TYPE.fullmatch(
                f"{base}.x" if value.endswith(".*") else value
            ):
                raise ValueError(f"not an event type: {value[:80]}")
        return sorted(set(values))


class EndpointUpdate(BaseModel):
    event_types: list[str] | None = Field(None, min_length=1, max_length=50)
    active: bool | None = None

    @field_validator("event_types")
    @classmethod
    def patterns(cls, values: list[str] | None) -> list[str] | None:
        return EndpointIn.patterns(values) if values is not None else None


class EndpointOut(Out):
    id: uuid.UUID
    url: str
    event_types: list[str]
    active: bool
    consecutive_failures: int
    disabled_reason: str | None
    created_at: datetime


class NewEndpoint(EndpointOut):
    secret: str = Field(description="Shown once. Used to verify the `Wanger-Signature` header.")


class DeliveryOut(Out):
    id: uuid.UUID
    endpoint_id: uuid.UUID
    event_id: uuid.UUID
    status: str
    attempts: int
    response_status: int | None
    error: str | None
    created_at: datetime
    delivered_at: datetime | None


class EventIn(BaseModel):
    type: str = Field(max_length=80, pattern=connect.EVENT_TYPE.pattern)
    data: dict[str, Any] = {}

    @field_validator("type")
    @classmethod
    def not_reserved(cls, value: str) -> str:
        if value.startswith(connect.RESERVED_PREFIXES):
            raise ValueError("this event type is reserved for the platform")
        return value

    @field_validator("data")
    @classmethod
    def small(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value)) > 16_384:
            raise ValueError("data is larger than 16 KB")
        return value


# --- registry ---------------------------------------------------------------------------------------------------


@router.get("/v1/products", response_model=list[PublicProduct], tags=["Products"])
async def public_products(session: SessionDep) -> Any:
    """The public catalogue of Wanger products."""
    query = (
        select(Product).where(Product.external.is_(False), Product.status != "retired").order_by(Product.slug)
    )
    return (await session.scalars(query)).all()


@router.get("/v1/admin/products", response_model=list[ProductOut], tags=["Administration"])
async def list_products(
    session: SessionDep, principal: Principal = staff("admin", "support", "analyst")
) -> Any:
    query = select(Product).order_by(Product.external, Product.slug)
    if principal.staff_products is not None:
        query = query.where(Product.slug.in_(principal.staff_products))
    return (await session.scalars(query)).all()


@router.post("/v1/admin/products", response_model=ProductOut, status_code=201, tags=["Administration"])
async def create_product(
    body: ProductIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")
    if await session.get(Product, body.slug) is not None:
        raise conflict("product_exists", "This product already exists")
    product = Product(**body.model_dump())
    session.add(product)
    audit(session, request, principal, "product.created", "product", body.slug)
    await session.commit()
    await session.refresh(product)
    return product


async def _managed(session: SessionDep, slug: str, principal: Principal) -> Product:
    if not principal.may_see(slug):
        raise not_found("Product")
    return await connect.get_product(session, slug)


@router.patch("/v1/admin/products/{slug}", response_model=ProductOut, tags=["Administration"])
async def update_product(
    slug: str,
    body: ProductUpdate,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    product = await _managed(session, slug, principal)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        if value is not None or field == "url":
            setattr(product, field, value)
    audit(session, request, principal, "product.updated", "product", slug, **changes)
    await session.commit()
    return product


# --- API keys ---------------------------------------------------------------------------------------------------


@router.get("/v1/admin/products/{slug}/keys", response_model=list[KeyOut], tags=["Administration"])
async def list_keys(slug: str, session: SessionDep, principal: Principal = staff("admin")) -> Any:
    await _managed(session, slug, principal)
    return await api.keys_of(session, slug)


@router.post(
    "/v1/admin/products/{slug}/keys", response_model=NewKey, status_code=201, tags=["Administration"]
)
async def create_key(
    slug: str, body: KeyIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    product = await _managed(session, slug, principal)
    if product.external:
        raise conflict("external_product", "Keys of outside applications are managed by their developers")
    expires = now() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
    key, raw = await connect.create_key(
        session,
        product=slug,
        name=body.name,
        scopes=body.scopes,
        environment=body.environment,
        created_by=principal.uid,
        expires_at=expires,
    )
    audit(session, request, principal, "api_key.created", "api_key", key.id, product=slug, scopes=key.scopes)
    await session.commit()
    await session.refresh(key)
    return {**KeyOut.model_validate(key).model_dump(), "key": raw}


@router.post(
    "/v1/admin/products/{slug}/keys/{key_id}/rotate",
    response_model=NewKey,
    status_code=201,
    tags=["Administration"],
)
async def rotate_key(
    slug: str,
    key_id: uuid.UUID,
    body: RotateIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    await _managed(session, slug, principal)
    key, raw = await connect.rotate_key(
        session, slug, key_id, timedelta(hours=body.overlap_hours), principal.uid
    )
    audit(session, request, principal, "api_key.rotated", "api_key", key_id, product=slug, new=str(key.id))
    await session.commit()
    await session.refresh(key)
    return {**KeyOut.model_validate(key).model_dump(), "key": raw}


@router.delete("/v1/admin/products/{slug}/keys/{key_id}", status_code=204, tags=["Administration"])
async def revoke_key(
    slug: str,
    key_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    await _managed(session, slug, principal)
    key: ApiKey = await connect.product_key(session, slug, key_id)
    key.revoked_at = key.revoked_at or now()
    audit(session, request, principal, "api_key.revoked", "api_key", key_id, product=slug)
    await session.commit()


@router.get("/v1/admin/products/{slug}/usage", tags=["Administration"])
async def product_usage(
    slug: str,
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    principal: Principal = staff("admin", "analyst"),
) -> list[dict[str, Any]]:
    await _managed(session, slug, principal)
    return await api.usage_of(session, slug, days)


# --- OAuth clients ----------------------------------------------------------------------------------------------


@router.get("/v1/admin/products/{slug}/clients", response_model=list[ClientOut], tags=["Administration"])
async def list_clients(slug: str, session: SessionDep, principal: Principal = staff("admin")) -> Any:
    await _managed(session, slug, principal)
    return await identity.clients_of(session, slug)


def _may_grant(principal: Principal, scopes: list[str] | None) -> None:
    # A product administrator must not create a client that reaches the administration area.
    if scopes and "admin" in scopes and principal.staff_products is not None:
        raise forbidden("Only a platform administrator can allow the admin scope", "missing_role")


@router.post(
    "/v1/admin/products/{slug}/clients", response_model=NewClient, status_code=201, tags=["Administration"]
)
async def create_client(
    slug: str, body: ClientIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    product = await _managed(session, slug, principal)
    if product.external:
        raise conflict("external_product", "Clients of outside applications are managed by their developers")
    _may_grant(principal, body.scopes)
    if body.kind == "public" and set(body.scopes) & set(SERVICE_SCOPES):
        raise invalid("service_scope_on_public_client", "Public clients cannot hold service scopes")
    client, secret = await identity.create_client(
        session, product=slug, first_party=True, **body.model_dump()
    )
    audit(session, request, principal, "oauth_client.created", "oauth_client", client.id, product=slug)
    await session.commit()
    await session.refresh(client)
    return {**ClientOut.model_validate(client).model_dump(), "client_secret": secret}


@router.patch(
    "/v1/admin/products/{slug}/clients/{client_id}", response_model=ClientOut, tags=["Administration"]
)
async def update_client(
    slug: str,
    client_id: str,
    body: ClientUpdate,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    product = await _managed(session, slug, principal)
    _may_grant(principal, body.scopes)
    changes = body.model_dump(exclude_none=True)
    if product.external and set(changes) - {"status"}:
        raise conflict("external_product", "Only the status of an outside application can be changed")
    if body.scopes is not None:
        ClientIn.known(body.scopes)
        current = next((c for c in await identity.clients_of(session, slug) if c.id == client_id), None)
        if current and current.kind == "public" and set(body.scopes) & set(SERVICE_SCOPES):
            raise invalid("service_scope_on_public_client", "Public clients cannot hold service scopes")
    client = await identity.update_client(session, slug, client_id, **changes)
    audit(session, request, principal, "oauth_client.updated", "oauth_client", client_id, **changes)
    await session.commit()
    return client


@router.post(
    "/v1/admin/products/{slug}/clients/{client_id}/secret", response_model=SecretOut, tags=["Administration"]
)
async def rotate_client_secret(
    slug: str, client_id: str, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    await _managed(session, slug, principal)
    secret = await identity.rotate_client_secret(session, slug, client_id)
    audit(session, request, principal, "oauth_client.secret_rotated", "oauth_client", client_id)
    await session.commit()
    return {"secret": secret}


# --- webhooks (called by product services) ----------------------------------------------------------------------


@router.get("/v1/webhook-endpoints", response_model=list[EndpointOut], tags=["Webhooks"])
async def list_endpoints(session: SessionDep, principal: Principal = service("webhooks:manage")) -> Any:
    query = select(WebhookEndpoint).where(WebhookEndpoint.product_slug == principal.product)
    return (await session.scalars(query.order_by(WebhookEndpoint.id))).all()


@router.post("/v1/webhook-endpoints", response_model=NewEndpoint, status_code=201, tags=["Webhooks"])
async def create_endpoint(
    body: EndpointIn, request: Request, session: SessionDep, principal: Principal = service("webhooks:manage")
) -> Any:
    endpoint, secret = await connect.create_endpoint(session, principal.product, body.url, body.event_types)
    audit(session, request, principal, "webhook.created", "webhook_endpoint", endpoint.id)
    await session.commit()
    await session.refresh(endpoint)
    return {**EndpointOut.model_validate(endpoint).model_dump(), "secret": secret}


@router.patch("/v1/webhook-endpoints/{endpoint_id}", response_model=EndpointOut, tags=["Webhooks"])
async def update_endpoint(
    endpoint_id: uuid.UUID,
    body: EndpointUpdate,
    request: Request,
    session: SessionDep,
    principal: Principal = service("webhooks:manage"),
) -> Any:
    endpoint = await connect.product_endpoint(session, principal.product, endpoint_id)
    if body.event_types is not None:
        endpoint.event_types = body.event_types
    if body.active is not None:
        endpoint.active = body.active
        if body.active:
            endpoint.consecutive_failures, endpoint.disabled_reason = 0, None
    change = body.model_dump(exclude_none=True)
    audit(session, request, principal, "webhook.updated", "webhook_endpoint", endpoint_id, **change)
    await session.commit()
    return endpoint


@router.post("/v1/webhook-endpoints/{endpoint_id}/secret", response_model=SecretOut, tags=["Webhooks"])
async def rotate_endpoint_secret(
    endpoint_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = service("webhooks:manage"),
) -> Any:
    endpoint = await connect.product_endpoint(session, principal.product, endpoint_id)
    secret = new_token("whs_")
    endpoint.secret_encrypted = encrypt(secret)
    audit(session, request, principal, "webhook.secret_rotated", "webhook_endpoint", endpoint_id)
    await session.commit()
    return {"secret": secret}


@router.delete("/v1/webhook-endpoints/{endpoint_id}", status_code=204, tags=["Webhooks"])
async def delete_endpoint(
    endpoint_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = service("webhooks:manage"),
) -> None:
    await session.delete(await connect.product_endpoint(session, principal.product, endpoint_id))
    audit(session, request, principal, "webhook.deleted", "webhook_endpoint", endpoint_id)
    await session.commit()


@router.get("/v1/webhook-deliveries", response_model=Page[DeliveryOut], tags=["Webhooks"])
async def list_deliveries(
    session: SessionDep, page: Paging, principal: Principal = service("webhooks:manage")
) -> Any:
    own = select(WebhookEndpoint.id).where(WebhookEndpoint.product_slug == principal.product)
    query = select(WebhookDelivery).where(WebhookDelivery.endpoint_id.in_(own))
    return await paginate(session, query, WebhookDelivery.id, page)


@router.post("/v1/webhook-deliveries/{delivery_id}/retry", status_code=202, tags=["Webhooks"])
async def retry_delivery(
    delivery_id: uuid.UUID, session: SessionDep, principal: Principal = service("webhooks:manage")
) -> dict[str, str]:
    delivery = await session.get(WebhookDelivery, delivery_id)
    if delivery is None:
        raise not_found("Delivery")
    await connect.product_endpoint(session, principal.product, delivery.endpoint_id)
    await connect.redeliver(session, delivery)
    await session.commit()
    return {"status": "pending"}


@router.post("/v1/events", status_code=202, tags=["Webhooks"])
async def publish_event(
    body: EventIn, session: SessionDep, principal: Principal = service("events:publish")
) -> dict[str, uuid.UUID]:
    """Publish an event to the product's own webhook endpoints."""
    event_id = await connect.publish(session, principal.product, body.type, body.data)
    await session.commit()
    return {"event_id": event_id}
