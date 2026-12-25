"""Products, API keys, events and webhook delivery."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, outbound
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.db import session_scope
from wanger_platform.core.errors import conflict, invalid, not_found
from wanger_platform.core.principal import Principal
from wanger_platform.core.security import decrypt, encrypt, hash_token, new_token
from wanger_platform.modules.connect.models import (
    ApiKey,
    ApiUsage,
    Event,
    Product,
    WebhookDelivery,
    WebhookEndpoint,
)

EVENT_TYPE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$")
# Written by the platform itself; products cannot forge them.
RESERVED_PREFIXES = ("user.", "subscription.", "credits.", "ticket.", "incident.", "webhook.", "config.")
MAX_ENDPOINTS = 5
DISABLE_AFTER = 20  # consecutive deliveries that failed for good


# --- products and keys ------------------------------------------------------------------------------------------


async def get_product(session: AsyncSession, slug: str) -> Product:
    product = await session.get(Product, slug)
    if product is None:
        raise not_found("Product")
    return product


async def create_key(
    session: AsyncSession,
    *,
    product: str,
    name: str,
    scopes: list[str],
    environment: str,
    created_by: uuid.UUID | None,
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    prefix = f"wk_{environment}_{uuid.uuid4().hex[:10]}"
    raw = f"{prefix}_{new_token()}"
    key = ApiKey(
        product_slug=product,
        name=name,
        environment=environment,
        prefix=prefix,
        key_hash=hash_token(raw),
        scopes=scopes,
        created_by=created_by,
        expires_at=expires_at,
    )
    session.add(key)
    await session.flush()
    return key, raw


async def product_key(session: AsyncSession, product: str, key_id: uuid.UUID) -> ApiKey:
    key = await session.get(ApiKey, key_id)
    if key is None or key.product_slug != product:
        raise not_found("API key")
    return key


async def rotate_key(
    session: AsyncSession, product: str, key_id: uuid.UUID, overlap: timedelta, actor: uuid.UUID
) -> tuple[ApiKey, str]:
    """A new key with the same rights. The old one keeps working for `overlap`, so the switch has no downtime."""
    old = await product_key(session, product, key_id)
    if old.revoked_at is not None:
        raise conflict("key_revoked", "This key is already revoked")
    created = await create_key(
        session,
        product=product,
        name=old.name,
        scopes=old.scopes,
        environment=old.environment,
        created_by=actor,
        expires_at=None,
    )
    ends = now() + overlap
    old.expires_at = min(old.expires_at, ends) if old.expires_at else ends
    return created


async def resolve(session: AsyncSession, raw: str) -> Principal | None:
    if not raw.startswith("wk_"):
        return None
    moment = now()
    row = (
        await session.execute(
            select(ApiKey, Product.status)
            .join(Product, Product.slug == ApiKey.product_slug)
            .where(ApiKey.key_hash == hash_token(raw), ApiKey.revoked_at.is_(None))
        )
    ).first()
    if row is None or row[1] == "retired":
        return None
    key: ApiKey = row[0]
    if key.expires_at is not None and key.expires_at <= moment:
        return None
    if key.last_used_at is None or key.last_used_at < moment - timedelta(minutes=10):
        await session.execute(update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=moment))
        await session.commit()
    return Principal(
        kind="service",
        scopes=frozenset(key.scopes),
        product=key.product_slug,
        key_id=key.id,
        test=key.environment == "test",
    )


# --- usage accounting -------------------------------------------------------------------------------------------

_pending: dict[tuple[date, str, str], list[int]] = defaultdict(lambda: [0, 0, 0])


def count_request(request: Request, status: int) -> None:
    """Counted in memory and written in batches: one database write per request would cost more than the request.
    A crash loses at most the last interval, which is acceptable for statistics (billing does not use this)."""
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None or principal.kind != "service":
        return
    entry = _pending[(now().date(), principal.actor_id, principal.product)]
    entry[0] += 1
    entry[1] += status >= 400
    entry[2] += status == 429


async def flush_usage() -> None:
    if not _pending:
        return
    batch = dict(_pending)
    _pending.clear()
    rows = [
        {
            "day": day,
            "credential": credential,
            "product_slug": product,
            "requests": counts[0],
            "errors": counts[1],
            "limited": counts[2],
        }
        for (day, credential, product), counts in batch.items()
    ]
    statement = insert(ApiUsage).values(rows)
    async with session_scope() as session:
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=["day", "credential"],
                set_={
                    "requests": ApiUsage.requests + statement.excluded.requests,
                    "errors": ApiUsage.errors + statement.excluded.errors,
                    "limited": ApiUsage.limited + statement.excluded.limited,
                },
            )
        )
        await session.commit()


# --- webhooks ---------------------------------------------------------------------------------------------------


async def create_endpoint(
    session: AsyncSession, product: str, url: str, event_types: list[str]
) -> tuple[WebhookEndpoint, str]:
    try:
        host, port = outbound.check_url(url)
        await outbound.resolve(host, port)
    except outbound.UnsafeTarget as exc:
        raise invalid("unsafe_url", str(exc)) from exc
    # The product row serialises concurrent creations, so the limit holds.
    await session.execute(select(Product.slug).where(Product.slug == product).with_for_update())
    existing = (
        await session.scalars(select(WebhookEndpoint).where(WebhookEndpoint.product_slug == product))
    ).all()
    if len(existing) >= MAX_ENDPOINTS:
        raise conflict("too_many_endpoints", f"A product can have {MAX_ENDPOINTS} webhook endpoints")
    secret = new_token("whs_")
    endpoint = WebhookEndpoint(
        product_slug=product, url=url, secret_encrypted=encrypt(secret), event_types=event_types
    )
    session.add(endpoint)
    await session.flush()
    return endpoint, secret


async def product_endpoint(session: AsyncSession, product: str, endpoint_id: uuid.UUID) -> WebhookEndpoint:
    endpoint = await session.get(WebhookEndpoint, endpoint_id)
    if endpoint is None or endpoint.product_slug != product:
        raise not_found("Webhook endpoint")
    return endpoint


def _wants(endpoint: WebhookEndpoint, event_type: str) -> bool:
    return any(
        pattern == "*"
        or pattern == event_type
        or (pattern.endswith(".*") and event_type.startswith(pattern[:-1]))
        for pattern in endpoint.event_types
    )


async def publish(session: AsyncSession, product: str, event_type: str, data: dict[str, Any]) -> uuid.UUID:
    """Store an event and queue its deliveries in the caller's transaction."""
    event = Event(product_slug=product, type=event_type, data=data)
    session.add(event)
    await session.flush()
    endpoints = await session.scalars(
        select(WebhookEndpoint).where(WebhookEndpoint.product_slug == product, WebhookEndpoint.active)
    )
    for endpoint in endpoints:
        if _wants(endpoint, event_type):
            await _queue(session, endpoint.id, event.id)
    return event.id


async def _queue(session: AsyncSession, endpoint_id: uuid.UUID, event_id: uuid.UUID) -> None:
    delivery = WebhookDelivery(endpoint_id=endpoint_id, event_id=event_id)
    session.add(delivery)
    await session.flush()
    await jobs.enqueue(session, "connect.deliver", {"delivery_id": str(delivery.id)}, max_attempts=10)


async def redeliver(session: AsyncSession, delivery: WebhookDelivery) -> None:
    if delivery.status == "pending":
        raise conflict("delivery_pending", "This delivery is still being attempted")
    delivery.status, delivery.attempts, delivery.error = "pending", 0, None
    await jobs.enqueue(session, "connect.deliver", {"delivery_id": str(delivery.id)}, max_attempts=10)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """`t=<unix time>,v1=<hex HMAC-SHA-256 of "t.body">`. The signed time lets receivers refuse replays."""
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


@jobs.handler("connect.deliver")
async def _deliver(session: AsyncSession, payload: dict[str, Any]) -> None:
    row = (
        await session.execute(
            select(WebhookDelivery, WebhookEndpoint, Event)
            .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
            .join(Event, Event.id == WebhookDelivery.event_id)
            .where(
                WebhookDelivery.id == uuid.UUID(payload["delivery_id"]), WebhookDelivery.status == "pending"
            )
        )
    ).first()
    if row is None:
        return
    delivery, endpoint, event = row
    if not endpoint.active:
        delivery.status, delivery.error = "failed", "endpoint disabled"
        return
    body = json.dumps(
        {
            "id": str(event.id),
            "type": event.type,
            "product": event.product_slug,
            "created_at": event.created_at.isoformat(),
            "data": event.data,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    stamp = int(now().timestamp())
    headers = {
        "Content-Type": "application/json",
        "Wanger-Event-Id": str(event.id),
        "Wanger-Event-Type": event.type,
        "Wanger-Signature": sign(decrypt(endpoint.secret_encrypted), stamp, body),
    }
    delivery.attempts += 1
    delivery.response_status = None
    try:
        delivery.response_status = await outbound.request("POST", endpoint.url, content=body, headers=headers)
        error = None if 200 <= delivery.response_status < 300 else f"HTTP {delivery.response_status}"
    except outbound.UnsafeTarget as exc:
        error = str(exc)
    except httpx.HTTPError as exc:
        error = type(exc).__name__
    if error is None:
        delivery.status, delivery.delivered_at, delivery.error = "delivered", now(), None
        endpoint.consecutive_failures = 0
        return
    delivery.error = error[:200]
    if delivery.attempts < 10:
        await session.commit()  # keep the attempt visible while it waits for its retry
        raise jobs.RetryLater(error)
    delivery.status = "failed"
    endpoint.consecutive_failures += 1
    if endpoint.consecutive_failures >= DISABLE_AFTER:
        endpoint.active, endpoint.disabled_reason = False, "too many failed deliveries"
        host = urlsplit(endpoint.url).hostname
        key = f"webhook:{endpoint.id}:{now():%Y-%m-%dT%H}"
        await jobs.alert(session, key, "webhook_disabled", product=endpoint.product_slug, host=host)


@jobs.handler("connect.publish_event")
async def _publish(session: AsyncSession, payload: dict[str, Any]) -> None:
    await publish(session, payload["product"], payload["type"], payload["data"])


@jobs.handler("connect.watch", every=timedelta(hours=1))
async def _watch(session: AsyncSession, _: dict[str, Any]) -> None:
    today = now().date()
    query = (
        select(
            ApiUsage.product_slug,
            func.coalesce(func.sum(ApiUsage.requests).filter(ApiUsage.day == today), 0),
            func.coalesce(func.sum(ApiUsage.requests).filter(ApiUsage.day < today), 0),
        )
        .where(ApiUsage.day >= today - timedelta(days=7))
        .group_by(ApiUsage.product_slug)
    )
    for product, count, week in (await session.execute(query)).all():
        floor = get_settings().alert_usage_min_requests
        await jobs.alert_unusual(session, product, "API requests", int(count), int(week) / 7, floor)


@jobs.handler("connect.cleanup", every=timedelta(days=1))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    moment = now()
    await session.execute(delete(Event).where(Event.created_at < moment - timedelta(days=30)))
    await session.execute(delete(ApiUsage).where(ApiUsage.day < (moment - timedelta(days=400)).date()))
