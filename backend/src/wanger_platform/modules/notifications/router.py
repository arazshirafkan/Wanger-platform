"""Wanger Notifications."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from wanger_platform.core import outbound, ratelimit
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import conflict, forbidden, invalid, not_found
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff, user
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.identity import api as identity
from wanger_platform.modules.notifications import mailblocks, webpush
from wanger_platform.modules.notifications import service as notifications
from wanger_platform.modules.notifications.models import (
    CHANNELS,
    Delivery,
    EventType,
    Notification,
    Preference,
    PushSubscription,
    Template,
)

router = APIRouter()
Category = Literal["security", "transactional", "reminder", "social", "marketing"]
Channel = Literal["email", "telegram", "web_push"]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class TextIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1000)


class EventTypeIn(BaseModel):
    category: Category
    channels: list[Channel] = Field(default=[], max_length=3)
    sensitive: bool = False
    texts: dict[Literal["fa", "en"], TextIn] = Field(min_length=1)

    @model_validator(mode="after")
    def products_do_not_send_security(self) -> EventTypeIn:
        # People cannot switch security messages off, so only the platform may send them.
        if self.category == "security":
            raise ValueError("the security category is reserved for the platform")
        return self


class EventTypeOut(Out):
    key: str
    category: str
    channels: list[str]
    sensitive: bool


class SendIn(BaseModel):
    user_id: uuid.UUID
    event: str = Field(max_length=80)
    values: dict[str, str | int | float] = Field(default={}, max_length=20)
    link: str | None = Field(None, max_length=500, pattern=r"^https://")
    idempotency_key: str = Field(min_length=8, max_length=120)
    send_at: datetime | None = Field(None, description="At most one year ahead; omit to send now")

    @field_validator("values")
    @classmethod
    def short(cls, values: dict[str, str | int | float]) -> dict[str, str | int | float]:
        if any(isinstance(v, str) and len(v) > 300 for v in values.values()):
            raise ValueError("a value is longer than 300 characters")
        return values

    @field_validator("send_at")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            if value.tzinfo is None:
                raise ValueError("send_at needs a time zone")
            if value > now() + timedelta(days=366):
                raise ValueError("send_at is too far ahead")
        return value


class DeliveryOut(Out):
    channel: str
    status: str
    attempts: int
    error: str | None
    sent_at: datetime | None


class SentOut(Out):
    id: uuid.UUID
    status: str
    send_at: datetime


class SentDetail(SentOut):
    deliveries: list[DeliveryOut]


class InboxItem(Out):
    id: uuid.UUID
    product_slug: str
    event_key: str
    category: str
    title: str
    body: str
    link: str | None
    send_at: datetime
    read_at: datetime | None


class PreferenceIn(BaseModel):
    product: str | None = Field(None, max_length=40)
    category: Category
    channel: Channel
    enabled: bool


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=120)
    auth: str = Field(max_length=40)


class PushIn(BaseModel):
    """The browser's `PushSubscription.toJSON()`."""

    endpoint: str = Field(max_length=1000)
    keys: PushKeys

    @field_validator("keys")
    @classmethod
    def valid_keys(cls, keys: PushKeys) -> PushKeys:
        try:
            webpush.check_keys(keys.p256dh, keys.auth)
        except Exception as exc:
            raise ValueError("the keys are not valid") from exc
        return keys


# --- product services -------------------------------------------------------------------------------------------


@router.get("/v1/notification-events", response_model=list[EventTypeOut], tags=["Notifications for services"])
async def list_event_types(
    session: SessionDep, principal: Principal = service("notifications:manage")
) -> Any:
    query = select(EventType).where(EventType.product_slug == principal.product).order_by(EventType.key)
    return (await session.scalars(query)).all()


@router.put("/v1/notification-events/{key}", response_model=EventTypeOut, tags=["Notifications for services"])
async def put_event_type(
    key: str,
    body: EventTypeIn,
    request: Request,
    session: SessionDep,
    principal: Principal = service("notifications:manage"),
) -> Any:
    """Register an event with its texts, or replace it. The key starts with the product's slug and a dot."""
    name = key.removeprefix(f"{principal.product}.")
    if name == key or not name.replace("_", "").isalnum() or not name.isascii() or len(key) > 80:
        raise invalid("invalid_key", f"The key must look like {principal.product}.event_name")
    values = {
        "category": body.category,
        "channels": sorted(set(body.channels)),
        "sensitive": body.sensitive,
    }
    known = await session.get(EventType, key)
    texts = {
        t.locale: {"title": t.title, "body": t.body}
        for t in await session.scalars(select(Template).where(Template.event_key == key))
    }
    wanted = {lang: text.model_dump() for lang, text in body.texts.items()}
    if known is not None and texts == wanted and all(getattr(known, k) == v for k, v in values.items()):
        return known  # products register their events at every start
    audit(session, request, principal, "notification_event.saved", "notification_event", key)
    await session.execute(
        insert(EventType)
        .values(key=key, product_slug=principal.product, **values)
        .on_conflict_do_update(index_elements=["key"], set_=values)
    )
    await session.execute(delete(Template).where(Template.event_key == key))
    session.add_all(
        [Template(event_key=key, locale=lang, **text.model_dump()) for lang, text in body.texts.items()]
    )
    await session.commit()
    return await session.get_one(EventType, key, populate_existing=True)


@router.post(
    "/v1/notifications", response_model=SentOut, status_code=202, tags=["Notifications for services"]
)
async def send(
    body: SendIn, session: SessionDep, principal: Principal = service("notifications:send")
) -> Any:
    if principal.test:
        raise forbidden("Test keys cannot send messages to people", "test_key")
    await identity.require_member(session, body.user_id, principal.product)
    # Protects a person from a product that loops.
    ratelimit.enforce(f"notify:{principal.product}:{body.user_id}", 60, 3600)
    notification = await notifications.send(session, product=principal.product, **body.model_dump())
    await session.commit()
    return notification


async def _own(session: SessionDep, principal: Principal, notification_id: uuid.UUID) -> Notification:
    notification = await session.get(Notification, notification_id)
    if notification is None or notification.product_slug != principal.product:
        raise not_found("Notification")
    return notification


@router.get(
    "/v1/notifications/{notification_id}", response_model=SentDetail, tags=["Notifications for services"]
)
async def read_notification(
    notification_id: uuid.UUID, session: SessionDep, principal: Principal = service("notifications:send")
) -> Any:
    found = await _own(session, principal, notification_id)
    deliveries = await session.scalars(select(Delivery).where(Delivery.notification_id == found.id))
    return {
        "id": found.id,
        "status": found.status,
        "send_at": found.send_at,
        "deliveries": [DeliveryOut.model_validate(d) for d in deliveries],
    }


@router.delete("/v1/notifications/{notification_id}", status_code=204, tags=["Notifications for services"])
async def cancel(
    notification_id: uuid.UUID, session: SessionDep, principal: Principal = service("notifications:send")
) -> None:
    """Cancel a notification that was not sent yet."""
    await notifications.cancel(session, principal.product, notification_id)
    await session.commit()


# --- users ------------------------------------------------------------------------------------------------------


def _inbox(principal: Principal) -> list[Any]:
    conditions = [Notification.user_id == principal.uid, Notification.status == "sent"]
    if principal.own_products is not None:
        conditions.append(Notification.product_slug == principal.own_products)
    return conditions


@router.get("/v1/me/notifications", response_model=Page[InboxItem], tags=["Notifications"])
async def inbox(
    session: SessionDep,
    page: Paging,
    unread: Annotated[bool, Query()] = False,
    principal: Principal = user("notifications:read"),
) -> Any:
    query = select(Notification).where(*_inbox(principal))
    if unread:
        query = query.where(Notification.read_at.is_(None))
    return await paginate(session, query, Notification.id, page)


@router.get("/v1/me/notifications/unread-count", tags=["Notifications"])
async def unread_count(
    session: SessionDep, principal: Principal = user("notifications:read")
) -> dict[str, int]:
    query = select(func.count()).select_from(Notification)
    count = await session.scalar(query.where(*_inbox(principal), Notification.read_at.is_(None)))
    return {"unread": count or 0}


@router.post("/v1/me/notifications/read", status_code=204, tags=["Notifications"])
async def mark_read(
    session: SessionDep,
    notification_id: Annotated[uuid.UUID | None, Query(description="Omit to mark everything")] = None,
    principal: Principal = user("notifications:read"),
) -> None:
    query = update(Notification).where(*_inbox(principal), Notification.read_at.is_(None))
    if notification_id is not None:
        query = query.where(Notification.id == notification_id)
    await session.execute(query.values(read_at=now()))
    await session.commit()


async def _preference_product(session: SessionDep, principal: Principal, product: str | None) -> str:
    if principal.own_products is not None:
        if product not in (None, principal.own_products):
            raise forbidden("This token only manages its own product", "wrong_product")
        return principal.own_products
    slug = product or principal.product
    await connect.get_product(session, slug)
    return slug


@router.get("/v1/me/notification-preferences", tags=["Notifications"])
async def read_preferences(
    session: SessionDep,
    product: Annotated[str | None, Query(max_length=40)] = None,
    principal: Principal = user("notifications:read"),
) -> dict[str, dict[str, bool]]:
    slug = await _preference_product(session, principal, product)
    return await notifications.preferences(session, principal.uid, slug)


@router.put("/v1/me/notification-preferences", tags=["Notifications"])
async def change_preference(
    body: PreferenceIn, session: SessionDep, principal: Principal = user("notifications:read")
) -> dict[str, dict[str, bool]]:
    if body.category == "security":
        raise conflict("security_required", "Security messages cannot be switched off")
    slug = await _preference_product(session, principal, body.product)
    await session.execute(
        insert(Preference)
        .values(
            user_id=principal.uid,
            product_slug=slug,
            category=body.category,
            channel=body.channel,
            enabled=body.enabled,
        )
        .on_conflict_do_update(
            index_elements=["user_id", "product_slug", "category", "channel"], set_={"enabled": body.enabled}
        )
    )
    await session.commit()
    return await notifications.preferences(session, principal.uid, slug)


@router.get("/v1/push/public-key", tags=["Notifications"])
async def push_public_key() -> dict[str, str]:
    if not get_settings().vapid_public_key:
        raise not_found("Web push")
    return {"public_key": get_settings().vapid_public_key}


@router.post("/v1/me/push-subscriptions", status_code=204, tags=["Notifications"])
async def add_push(
    body: PushIn, session: SessionDep, principal: Principal = user("notifications:read")
) -> None:
    try:
        outbound.check_url(body.endpoint)
    except outbound.UnsafeTarget as exc:
        raise invalid("unsafe_url", str(exc)) from exc
    values = {
        "user_id": principal.uid,
        "product_slug": principal.product,
        "p256dh": body.keys.p256dh,
        "auth": body.keys.auth,
    }
    # The same browser can change hands: the subscription follows whoever is signed in now.
    await session.execute(
        insert(PushSubscription)
        .values(endpoint=body.endpoint, **values)
        .on_conflict_do_update(index_elements=["endpoint"], set_=values)
    )
    keep = (
        select(PushSubscription.id)
        .where(PushSubscription.user_id == principal.uid)
        .order_by(PushSubscription.id.desc())
        .limit(20)
    )
    await session.execute(
        delete(PushSubscription).where(
            PushSubscription.user_id == principal.uid, PushSubscription.id.not_in(keep)
        )
    )
    await session.commit()


@router.delete("/v1/me/push-subscriptions", status_code=204, tags=["Notifications"])
async def remove_push(
    endpoint: Annotated[str, Query(max_length=1000)],
    session: SessionDep,
    principal: Principal = user("notifications:read"),
) -> None:
    await session.execute(
        delete(PushSubscription).where(
            PushSubscription.user_id == principal.uid, PushSubscription.endpoint == endpoint
        )
    )
    await session.commit()


@router.post("/v1/mail/{provider}/events", tags=["Notifications for services"])
async def mail_event(provider: str, request: Request, session: SessionDep) -> dict[str, int]:
    """Bounce and complaint reports of the mail provider, signed or with its fixed credential."""
    ratelimit.enforce(f"mail-events:{request.state.client_ip}", 300)
    found = mailblocks.read(provider, request.headers, await request.body())
    for address, reason in found:
        await mailblocks.block(session, address, reason)
    await session.commit()
    return {"blocked": len(found)}


# --- administration ---------------------------------------------------------------------------------------------


@router.get("/v1/admin/notifications/overview", tags=["Administration"])
async def overview(session: SessionDep, principal: Principal = staff("admin", "analyst")) -> dict[str, Any]:
    """Deliveries of the last 7 days per channel, and the newest problems. Never shows message contents."""
    since = now() - timedelta(days=7)
    counts = (
        select(Delivery.channel, Delivery.status, func.count())
        .join(Notification, Notification.id == Delivery.notification_id)
        .where(Delivery.created_at >= since)
        .group_by(Delivery.channel, Delivery.status)
    )
    problems = (
        select(Delivery.channel, Notification.product_slug, Notification.event_key, Delivery.error)
        .join(Notification, Notification.id == Delivery.notification_id)
        .where(Delivery.status == "failed", Delivery.created_at >= since)
        .order_by(Delivery.id.desc())
        .limit(20)
    )
    if principal.staff_products is not None:
        counts = counts.where(Notification.product_slug.in_(principal.staff_products))
        problems = problems.where(Notification.product_slug.in_(principal.staff_products))
    result: dict[str, dict[str, int]] = {channel: {} for channel in CHANNELS}
    for channel, status, count in await session.execute(counts):
        result[channel][status] = count
    return {
        "channels": result,
        "problems": [
            {"channel": c, "product": p, "event": e, "error": error}
            for c, p, e, error in await session.execute(problems)
        ],
    }


class MailState(BaseModel):
    blocked: Literal["bounced", "complained"] | None


async def _address(session: SessionDep, principal: Principal, user_id: uuid.UUID) -> str:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")
    contact = await identity.contact(session, user_id)
    if contact is None or contact.email is None:
        raise not_found("Address")
    return contact.email


@router.get("/v1/admin/users/{user_id}/mail", response_model=MailState, tags=["Administration"])
async def mail_state(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = staff("admin", "support")
) -> Any:
    """Whether the provider reported that mail to this person bounced or was marked as spam."""
    found = await mailblocks.find(session, await _address(session, principal, user_id))
    return {"blocked": found.reason if found else None}


@router.delete("/v1/admin/users/{user_id}/mail", status_code=204, tags=["Administration"])
async def unblock_mail(
    user_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    """Send mail to this person again, after they repaired their mailbox or asked for it."""
    await mailblocks.unblock(session, await _address(session, principal, user_id))
    audit(session, request, principal, "mail.unblocked", "user", user_id)
    await session.commit()
