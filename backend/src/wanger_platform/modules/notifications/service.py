"""From an event to messages: templates, preferences, scheduling and delivery."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, lifecycle
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import conflict, invalid, not_found
from wanger_platform.core.ids import uuid7
from wanger_platform.core.scopes import PLATFORM_PRODUCT
from wanger_platform.core.security import decrypt
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.identity import api as identity
from wanger_platform.modules.notifications import catalog, channels, mailblocks
from wanger_platform.modules.notifications.models import (
    CATEGORIES,
    CHANNELS,
    Delivery,
    EventType,
    MailBlock,
    Notification,
    Preference,
    PushSubscription,
    Template,
)

log = logging.getLogger("wanger.notifications")
MAX_ATTEMPTS = 6
LIMIT_REACHED = "daily e-mail limit reached"


async def _create(
    session: AsyncSession,
    *,
    contact: identity.Contact,
    product: str,
    key: str,
    category: str,
    sensitive: bool,
    wanted: list[str],
    texts: dict[str, tuple[str, str]],
    values: dict[str, Any],
    link: str | None,
    idempotency_key: str,
    send_at: datetime | None,
) -> Notification:
    title, body = texts.get(contact.locale) or texts.get("fa") or next(iter(texts.values()))
    fields = {
        "id": uuid7(),
        "user_id": contact.user_id,
        "product_slug": product,
        "event_key": key,
        "category": category,
        "sensitive": sensitive,
        "channels": wanted,
        "title": catalog.render(title, values)[:400],
        "body": catalog.render(body, values)[:4000],
        "link": link,
        "idempotency_key": idempotency_key,
        "send_at": send_at or now(),
    }
    created = await session.scalar(
        insert(Notification)
        .values(fields)
        .on_conflict_do_nothing(index_elements=["product_slug", "idempotency_key"])
        .returning(Notification.id)
    )
    notification = await session.scalar(
        select(Notification).where(
            Notification.product_slug == product, Notification.idempotency_key == idempotency_key
        )
    )
    if notification is None:  # pragma: no cover - inserted or found above
        raise RuntimeError("notification vanished")
    if created is None:
        if (notification.user_id, notification.event_key) != (contact.user_id, key):
            raise conflict("idempotency_key_reused", "This idempotency key was used for a different request")
        return notification
    await jobs.enqueue(session, "notifications.dispatch", {"id": str(notification.id)}, run_at=send_at)
    return notification


async def send(
    session: AsyncSession,
    *,
    product: str,
    user_id: uuid.UUID,
    event: str,
    values: dict[str, Any],
    link: str | None,
    idempotency_key: str,
    send_at: datetime | None,
) -> Notification:
    event_type = await session.get(EventType, event)
    if event_type is None or event_type.product_slug != product:
        raise invalid("unknown_event", "Register this event before sending it")
    contact = await identity.contact(session, user_id)
    if contact is None:
        raise not_found("User")
    rows = await session.scalars(select(Template).where(Template.event_key == event))
    texts = {t.locale: (t.title, t.body) for t in rows}
    needed = {name for pair in texts.values() for text in pair for name in catalog.placeholders(text)}
    if missing := sorted(needed - values.keys()):
        raise invalid("missing_values", "The template needs more values", missing=missing)
    return await _create(
        session,
        contact=contact,
        product=product,
        key=event,
        category=event_type.category,
        sensitive=event_type.sensitive or await connect.is_sensitive(session, product),
        wanted=event_type.channels,
        texts=texts,
        values=values,
        link=link,
        idempotency_key=idempotency_key,
        send_at=send_at,
    )


@jobs.handler("notifications.platform_event")
async def _platform_event(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Billing, support and others ask for a message with a job, so they never wait for this module."""
    contact = await identity.contact(session, uuid.UUID(payload["user_id"]))
    if contact is None:
        return
    event = catalog.PLATFORM_EVENTS[payload["event"]]
    await _create(
        session,
        contact=contact,
        product=PLATFORM_PRODUCT,
        key=payload["event"],
        category=event.category,
        sensitive=False,
        wanted=list(event.channels),
        texts=event.texts,
        values=payload["values"],
        link=payload.get("link"),
        # A retry of this job rolls back completely, so a fresh key cannot create a duplicate.
        idempotency_key=uuid7().hex,
        send_at=None,
    )


async def preferences(session: AsyncSession, user_id: uuid.UUID, product: str) -> dict[str, dict[str, bool]]:
    stored = {
        (p.category, p.channel): p.enabled
        for p in await session.scalars(
            select(Preference).where(Preference.user_id == user_id, Preference.product_slug == product)
        )
    }
    return {
        category: {
            # Security messages cannot be switched off.
            channel: category == "security" or stored.get((category, channel), True)
            for channel in CHANNELS
        }
        for category in CATEGORIES
    }


@jobs.handler("notifications.dispatch")
async def _dispatch(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Runs at the sending time, so a preference changed in the meantime counts."""
    notification = await session.scalar(
        select(Notification)
        .where(Notification.id == uuid.UUID(payload["id"]), Notification.status == "scheduled")
        .with_for_update()
    )
    if notification is None:
        return  # canceled, erased, or already sent
    marketing = notification.category == "marketing"
    if marketing and not await identity.consented(session, notification.user_id, "marketing"):
        notification.status = "canceled"
        notification.details = {"reason": "no marketing consent"}
        return
    notification.status = "sent"
    allowed = (await preferences(session, notification.user_id, notification.product_slug))[
        notification.category
    ]
    for channel in notification.channels:
        if allowed[channel]:
            delivery = Delivery(notification_id=notification.id, channel=channel)
            session.add(delivery)
            await session.flush()
            await jobs.enqueue(
                session, "notifications.deliver", {"id": str(delivery.id)}, max_attempts=MAX_ATTEMPTS
            )


async def _external_text(session: AsyncSession, n: Notification, locale: str) -> tuple[str, str]:
    if not n.sensitive:
        return n.title, n.body
    product = await connect.get_product(session, n.product_slug)
    name = product.name_fa if locale == "fa" else product.name_en
    title, body = catalog.GENERIC[locale]
    return catalog.render(title, {"product": name}), catalog.render(body, {"product": name})


async def _transmit(session: AsyncSession, n: Notification, channel: str) -> str | None:
    """Send on one channel. Returns why nothing was sent, or None."""
    contact = await identity.contact(session, n.user_id)
    if contact is None:
        return "account not available"
    title, body = await _external_text(session, n, contact.locale)
    link = None if n.sensitive else n.link
    if channel == "email":
        if contact.email is None:
            return "no verified address"
        blocked = await mailblocks.find(session, contact.email)
        if blocked is not None:
            return f"address {blocked.reason}"
        today = now().replace(hour=0, minute=0, second=0, microsecond=0)
        sent = await session.scalar(
            select(func.count())
            .select_from(Delivery)
            .where(Delivery.channel == "email", Delivery.sent_at >= today)
        )
        if (sent or 0) >= get_settings().email_daily_notifications:
            return LIMIT_REACHED
        await channels.send_email(contact.email, title, body, link, contact.locale)
    elif channel == "telegram":
        if contact.telegram_id is None:
            return "no linked Telegram account"
        await channels.send_telegram(contact.telegram_id, title, body, link)
    else:
        subscriptions = await session.scalars(
            select(PushSubscription).where(
                PushSubscription.user_id == n.user_id,
                PushSubscription.product_slug.in_((n.product_slug, PLATFORM_PRODUCT)),
            )
        )
        message = {"id": str(n.id), "title": title, "body": body, "link": link}
        reached = 0
        problem: channels.Temporary | channels.Permanent | None = None
        for s in subscriptions.all():
            try:
                if await channels.send_push(s.endpoint, s.p256dh, s.auth, message):
                    reached += 1
                else:
                    await session.delete(s)
            except (channels.Temporary, channels.Permanent) as exc:
                problem = exc
        if reached == 0:
            if problem is not None:
                raise problem
            return "no push subscription"
    return None


@jobs.handler("notifications.deliver")
async def _deliver(session: AsyncSession, payload: dict[str, Any]) -> None:
    delivery = await session.get(Delivery, uuid.UUID(payload["id"]))
    if delivery is None or delivery.status != "pending":
        return
    notification = await session.get_one(Notification, delivery.notification_id)
    delivery.attempts += 1
    try:
        skipped = await _transmit(session, notification, delivery.channel)
    except channels.Permanent as exc:
        delivery.status, delivery.error = "failed", str(exc)[:200]
    except channels.Temporary as exc:
        delivery.error = str(exc)[:200]
        if delivery.attempts < MAX_ATTEMPTS:
            await session.commit()
            raise jobs.RetryLater(str(exc)) from exc
        delivery.status = "failed"
    else:
        delivery.error = skipped
        delivery.status, delivery.sent_at = ("skipped", None) if skipped else ("sent", now())


@jobs.handler("notifications.system_mail")
async def _system_mail(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Account mail. It ignores preferences and limits: without it nobody can sign up or recover an account."""
    blocked = await mailblocks.find(session, payload["to"])
    if (
        blocked is not None
        and blocked.reason == "bounced"
        and blocked.created_at > now() - mailblocks.ACCOUNT_MAIL_PAUSE
    ):
        log.warning("account mail not sent, the address bounced lately; template=%s", payload["template"])
        return
    values = json.loads(decrypt(payload["values"]))
    subject, text = catalog.MAILS[payload["template"]][payload["locale"]]
    try:
        await channels.send_email(
            payload["to"],
            catalog.render(subject, values),
            catalog.render(text, values),
            None,
            payload["locale"],
        )
    except channels.Temporary as exc:
        raise jobs.RetryLater(str(exc)) from exc

    await _alert_reached(session, payload)


async def _alert_reached(session: AsyncSession, payload: dict[str, Any]) -> None:
    if "alert" in payload:
        await jobs.enqueue(session, "operations.alert_reached", {"id": payload["alert"]})


@jobs.handler("notifications.system_telegram")
async def _system_telegram(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Alerts to staff who have linked Telegram."""
    try:
        await channels.send_telegram(payload["chat_id"], payload["title"], payload["body"], payload["link"])
    except channels.Temporary as exc:
        raise jobs.RetryLater(str(exc)) from exc
    except channels.Permanent as exc:  # not configured, or the person blocked the bot: mail remains
        log.warning("alert not sent by Telegram: %s", exc)
        return
    await _alert_reached(session, payload)


async def cancel(session: AsyncSession, product: str, notification_id: uuid.UUID) -> None:
    changed = await session.scalar(
        update(Notification)
        .where(
            Notification.id == notification_id,
            Notification.product_slug == product,
            Notification.status == "scheduled",
        )
        .values(status="canceled")
        .returning(Notification.id)
    )
    if changed is None:
        raise not_found("Scheduled notification")


async def _export(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    sent = await session.scalars(
        select(Notification).where(Notification.user_id == user_id).order_by(Notification.id)
    )
    chosen = await session.scalars(select(Preference).where(Preference.user_id == user_id))
    return {
        "notifications": [
            {"at": n.send_at, "product": n.product_slug, "title": n.title, "body": n.body, "status": n.status}
            for n in sent
        ],
        "preferences": [
            {"product": p.product_slug, "category": p.category, "channel": p.channel, "enabled": p.enabled}
            for p in chosen
        ],
    }


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    for table in (Notification, Preference, PushSubscription):
        await session.execute(delete(table).where(table.user_id == user_id))


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    for table in (Notification, PushSubscription):
        await session.execute(update(table).where(table.user_id == source).values(user_id=target))
    await session.execute(delete(Preference).where(Preference.user_id == source))


lifecycle.register("notifications", erase=_erase, export=_export, merge=_merge)


@jobs.handler("notifications.watch", every=timedelta(hours=1))
async def _watch(session: AsyncSession, _: dict[str, Any]) -> None:
    """One blocked bot is normal; many failures mean a wrong key, a used-up limit or a provider that is down."""
    failed = or_(Delivery.status == "failed", Delivery.error == LIMIT_REACHED)
    query = (
        select(
            Delivery.channel,
            func.count().filter(failed),
            func.count().filter(or_(failed, Delivery.status == "sent")),
            func.max(Delivery.error).filter(failed),
        )
        .where(Delivery.created_at >= now() - timedelta(hours=2))
        .group_by(Delivery.channel)
    )
    seen = {channel: (bad, total, error) for channel, bad, total, error in await session.execute(query)}
    for channel in CHANNELS:
        bad, total, error = seen.get(channel, (0, 0, None))
        if bad >= 5 and bad * 5 >= total:
            values = {"channel": channel, "failed": str(bad), "total": str(total), "error": error or ""}
            await jobs.alert(session, f"messages:{channel}", "messages_failing", **values)
        elif total > bad:  # without any message nobody knows whether it works again
            await jobs.alert(
                session, f"messages:{channel}", "messages_failing", state="closed", channel=channel
            )


@jobs.handler("notifications.cleanup", every=timedelta(days=1))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    await session.execute(delete(Notification).where(Notification.send_at < now() - timedelta(days=90)))
    await session.execute(delete(MailBlock).where(MailBlock.created_at < now() - mailblocks.KEEP))
