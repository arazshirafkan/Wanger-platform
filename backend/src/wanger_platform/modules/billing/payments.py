"""The payment abstraction.

No payment provider is connected. A real one implements `PaymentProvider`, is added in `providers()`, and nothing
else in the platform changes. Card data never reaches the platform: checkout happens on the provider's pages.
`SandboxProvider` exists to exercise the event handling in development and tests; deployed environments do not
have it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError, not_found
from wanger_platform.core.ids import uuid7
from wanger_platform.core.security import keyed_hash
from wanger_platform.modules.billing import plans
from wanger_platform.modules.billing.models import CURRENT, Invoice, PaymentEvent, Subscription
from wanger_platform.modules.identity import api as identity

EventType = Literal["subscription.paid", "subscription.past_due", "subscription.ended", "payment.refunded"]


@dataclass(frozen=True)
class ProviderEvent:
    """What every provider's events are translated into."""

    id: str
    type: EventType
    user_id: uuid.UUID
    subscription_ref: str
    plan_code: str
    period_end: datetime | None = None
    invoice_ref: str | None = None
    amount_minor: int = 0
    currency: str = "USD"


class PaymentProvider(Protocol):
    name: str

    async def checkout_url(self, user_id: uuid.UUID, plan_code: str, return_url: str) -> str:
        """Create a checkout at the provider and return where to send the user."""

    async def cancel(self, subscription_ref: str) -> None:
        """Stop renewals at the provider."""

    def parse_event(self, headers: Mapping[str, str], body: bytes) -> ProviderEvent | None:
        """Verify the signature and translate. None: an authentic event that does not matter here.
        Raises ValueError when the event is not authentic."""


class SandboxProvider:
    name = "sandbox"

    async def checkout_url(self, user_id: uuid.UUID, plan_code: str, return_url: str) -> str:
        return f"{return_url}?sandbox_plan={plan_code}"

    async def cancel(self, subscription_ref: str) -> None:
        return None

    @staticmethod
    def signature(body: bytes) -> str:
        key = keyed_hash("payments.sandbox", "signing-key").encode()
        return hmac.new(key, body, hashlib.sha256).hexdigest()

    def parse_event(self, headers: Mapping[str, str], body: bytes) -> ProviderEvent | None:
        if not hmac.compare_digest(headers.get("sandbox-signature", ""), self.signature(body)):
            raise ValueError("bad signature")
        data = json.loads(body)
        end = data.get("period_end")
        return ProviderEvent(
            id=data["id"],
            type=data["type"],
            user_id=uuid.UUID(data["user_id"]),
            subscription_ref=data["subscription_ref"],
            plan_code=data["plan_code"],
            period_end=datetime.fromisoformat(end) if end else None,
            invoice_ref=data.get("invoice_ref"),
            amount_minor=data.get("amount_minor", 0),
            currency=data.get("currency", "USD"),
        )


def providers() -> dict[str, PaymentProvider]:
    return {} if get_settings().is_deployed else {"sandbox": SandboxProvider()}


def provider(name: str) -> PaymentProvider:
    found = providers().get(name)
    if found is None:
        raise not_found("Payment provider")
    return found


async def handle(session: AsyncSession, name: str, headers: Mapping[str, str], body: bytes) -> str:
    try:
        event = provider(name).parse_event(headers, body)
    except (ValueError, KeyError, TypeError) as exc:
        raise AppError(400, "invalid_event", "The event is not authentic or not readable") from exc
    if event is None:
        return "ignored"
    recorded = await session.scalar(
        insert(PaymentEvent)
        .values(id=uuid7(), provider=name, event_id=event.id, type=event.type, outcome="applied")
        .on_conflict_do_nothing(index_elements=["provider", "event_id"])
        .returning(PaymentEvent.id)
    )
    if recorded is None:
        return "duplicate"
    if not await identity.user_exists(session, event.user_id):
        # Money moved for an account that is gone: keep the record for a person to look at.
        (await session.get_one(PaymentEvent, recorded)).outcome = "unknown_user"
        return "unknown_user"
    await _apply(session, name, event)
    return "applied"


async def _apply(session: AsyncSession, name: str, event: ProviderEvent) -> None:
    subscription = await session.scalar(
        select(Subscription)
        .where(
            Subscription.provider == name,
            Subscription.provider_ref == event.subscription_ref,
            Subscription.user_id == event.user_id,
            Subscription.status.in_(CURRENT),
        )
        .with_for_update()
    )
    if event.type == "subscription.paid":
        if subscription is None or subscription.plan_code != event.plan_code:
            await plans.subscribe(
                session,
                event.user_id,
                event.plan_code,
                provider=name,
                provider_ref=event.subscription_ref,
                period_end=event.period_end,
            )
        else:
            # Events can arrive out of order: a period never gets shorter.
            if subscription.period_end and event.period_end:
                subscription.period_end = max(subscription.period_end, event.period_end)
            subscription.status = "active"
        if event.invoice_ref:
            await session.execute(
                insert(Invoice)
                .values(
                    id=uuid7(),
                    user_id=event.user_id,
                    provider=name,
                    provider_ref=event.invoice_ref,
                    plan_code=event.plan_code,
                    amount_minor=event.amount_minor,
                    currency=event.currency,
                    status="paid",
                )
                .on_conflict_do_nothing()
            )
    elif event.type == "subscription.past_due" and subscription is not None:
        subscription.status = "past_due"
    elif event.type == "subscription.ended" and subscription is not None:
        await plans.end(session, subscription)
    elif event.type == "payment.refunded":
        if event.invoice_ref:
            invoice = await session.scalar(
                select(Invoice).where(Invoice.provider == name, Invoice.provider_ref == event.invoice_ref)
            )
            if invoice is not None:
                invoice.status = "refunded"
        if subscription is not None:
            await plans.end(session, subscription)
