"""Plans, subscriptions, entitlements and usage quotas."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs
from wanger_platform.core.clock import now
from wanger_platform.core.errors import AppError, conflict, not_found
from wanger_platform.core.ids import uuid7
from wanger_platform.modules.billing.models import (
    ANY_PRODUCT,
    CURRENT,
    FREE,
    EntitlementOverride,
    Plan,
    PlanFeature,
    Subscription,
    UsageCounter,
    UsageRecord,
)
from wanger_platform.modules.identity import api as identity

GRACE = timedelta(days=3)  # a late renewal does not lock people out at once
EPOCH = date(1970, 1, 1)


def month_end(moment: datetime) -> datetime:
    year, month = (moment.year + 1, 1) if moment.month == 12 else (moment.year, moment.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


async def get_plan(session: AsyncSession, code: str) -> Plan:
    plan = await session.get(Plan, code)
    if plan is None:
        raise not_found("Plan")
    return plan


async def current(session: AsyncSession, user_id: uuid.UUID) -> tuple[Plan, Subscription | None]:
    """The plan that counts right now. Without a running subscription that is the free plan."""
    subscription = await session.scalar(
        select(Subscription).where(Subscription.user_id == user_id, Subscription.status.in_(CURRENT))
    )
    if subscription is not None:
        end = subscription.period_end
        grace = GRACE if subscription.status == "past_due" else timedelta()
        if end is None or end + grace > now():
            return await get_plan(session, subscription.plan_code), subscription
    return await get_plan(session, FREE), None


async def _changed(session: AsyncSession, user_id: uuid.UUID, plan: str, status: str) -> None:
    for product in await identity.products_of(session, user_id):
        await jobs.enqueue(
            session,
            "connect.publish_event",
            {
                "product": product,
                "type": "subscription.updated",
                "data": {"user_id": str(user_id), "plan": plan, "status": status},
            },
        )
    await jobs.enqueue(
        session,
        "notifications.platform_event",
        {"user_id": str(user_id), "event": "billing.subscription_changed", "values": {"plan": plan}},
    )


async def subscribe(
    session: AsyncSession,
    user_id: uuid.UUID,
    plan_code: str,
    *,
    provider: str,
    period_end: datetime | None,
    status: str = "active",
    provider_ref: str | None = None,
) -> Subscription:
    """Start a plan, replacing the running one."""
    await get_plan(session, plan_code)
    if plan_code == FREE:
        raise conflict("free_plan", "The free plan needs no subscription; end the current one instead")
    moment = now()
    await session.execute(
        update(Subscription)
        .where(Subscription.user_id == user_id, Subscription.status.in_(CURRENT))
        .values(status="canceled", ended_at=moment)
    )
    subscription = Subscription(
        user_id=user_id,
        plan_code=plan_code,
        status=status,
        provider=provider,
        provider_ref=provider_ref,
        period_end=period_end,
    )
    session.add(subscription)
    await session.flush()
    await _changed(session, user_id, plan_code, status)
    return subscription


async def end(session: AsyncSession, subscription: Subscription, status: str = "canceled") -> None:
    subscription.status, subscription.ended_at = status, now()
    await session.flush()
    await _changed(session, subscription.user_id, FREE, status)


@jobs.handler("billing.expire", every=timedelta(hours=1))
async def _expire(session: AsyncSession, _: dict[str, Any]) -> None:
    moment = now()
    over = await session.scalars(
        select(Subscription)
        .where(
            Subscription.status.in_(CURRENT),
            or_(
                (Subscription.status != "past_due") & (Subscription.period_end <= moment),
                Subscription.period_end <= moment - GRACE,
            ),
        )
        .with_for_update(skip_locked=True)
        .limit(500)
    )
    for subscription in over.all():
        await end(session, subscription, "canceled" if subscription.cancel_at_period_end else "expired")


# --- entitlements -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Grant:
    feature: str
    enabled: bool
    limit: int | None
    period: str
    plan: str
    origin: str  # override | plan | none


async def grants(session: AsyncSession, user_id: uuid.UUID, product: str) -> dict[str, Grant]:
    """All entitlements of a user in one product: override, then the plan's product row, then its `*` row."""
    plan, _ = await current(session, user_id)
    result: dict[str, Grant] = {}
    features = await session.scalars(
        select(PlanFeature)
        .where(PlanFeature.plan_code == plan.code, PlanFeature.product_slug.in_((product, ANY_PRODUCT)))
        .order_by((PlanFeature.product_slug == product).asc())
    )
    for f in features:
        result[f.feature] = Grant(f.feature, f.enabled, f.limit_value, f.period, plan.code, "plan")
    overrides = await session.scalars(
        select(EntitlementOverride).where(
            EntitlementOverride.user_id == user_id,
            EntitlementOverride.product_slug == product,
            or_(EntitlementOverride.expires_at.is_(None), EntitlementOverride.expires_at > now()),
        )
    )
    for o in overrides:
        result[o.feature] = Grant(o.feature, o.enabled, o.limit_value, o.period, plan.code, "override")
    return result


def _period(period: str, moment: datetime) -> tuple[date, datetime | None]:
    if period == "day":
        start = moment.date()
        return start, datetime.combine(start + timedelta(days=1), datetime.min.time(), UTC)
    if period == "month":
        return moment.date().replace(day=1), month_end(moment)
    return EPOCH, None


def _answer(grant: Grant, used: int, quantity: int, resets_at: datetime | None) -> dict[str, Any]:
    remaining = None if grant.limit is None else max(0, grant.limit - used)
    allowed = grant.enabled and (remaining is None or quantity <= remaining)
    reason = "ok" if allowed else ("limit_reached" if grant.enabled else "not_in_plan")
    return {
        "feature": grant.feature,
        "allowed": allowed,
        "reason": reason,
        "plan": grant.plan,
        "limit": grant.limit,
        "used": used,
        "remaining": remaining,
        "period": grant.period,
        "resets_at": resets_at,
    }


async def check(
    session: AsyncSession, user_id: uuid.UUID, product: str, feature: str, quantity: int = 1
) -> dict[str, Any]:
    grant = (await grants(session, user_id, product)).get(feature)
    if grant is None:
        plan, _ = await current(session, user_id)
        grant = Grant(feature, False, 0, "none", plan.code, "none")
    start, resets_at = _period(grant.period, now())
    counter = await session.get(UsageCounter, (user_id, product, feature, start))
    return _answer(grant, counter.used if counter else 0, quantity, resets_at)


async def everything(session: AsyncSession, user_id: uuid.UUID, product: str) -> list[dict[str, Any]]:
    all_grants = await grants(session, user_id, product)
    moment = now()
    counters = await session.scalars(
        select(UsageCounter).where(
            UsageCounter.user_id == user_id,
            UsageCounter.product_slug == product,
            UsageCounter.period_start.in_({_period(g.period, moment)[0] for g in all_grants.values()}),
        )
    )
    used = {(c.feature, c.period_start): c.used for c in counters}
    result = []
    for name in sorted(all_grants):
        start, resets_at = _period(all_grants[name].period, moment)
        result.append(_answer(all_grants[name], used.get((name, start), 0), 1, resets_at))
    return result


async def record_usage(
    session: AsyncSession, user_id: uuid.UUID, product: str, feature: str, quantity: int, key: str
) -> dict[str, Any]:
    """Check and count in one step, so concurrent requests cannot pass a limit together."""
    inserted = await session.scalar(
        insert(UsageRecord)
        .values(
            id=uuid7(),
            user_id=user_id,
            product_slug=product,
            feature=feature,
            quantity=quantity,
            idempotency_key=key,
        )
        .on_conflict_do_nothing(index_elements=["product_slug", "idempotency_key"])
        .returning(UsageRecord.id)
    )
    if inserted is None:
        old = await session.scalar(
            select(UsageRecord).where(UsageRecord.product_slug == product, UsageRecord.idempotency_key == key)
        )
        if old is None or (old.user_id, old.feature, old.quantity) != (user_id, feature, quantity):
            raise conflict("idempotency_key_reused", "This idempotency key was used for a different request")
        return await check(session, user_id, product, feature, 0)

    grant = (await grants(session, user_id, product)).get(feature)
    if grant is None or not grant.enabled:
        raise AppError(403, "not_in_plan", "The current plan does not include this feature")
    start, resets_at = _period(grant.period, now())
    values = {"user_id": user_id, "product_slug": product, "feature": feature, "period_start": start}
    await session.execute(insert(UsageCounter).values(**values, used=0).on_conflict_do_nothing())
    query = update(UsageCounter).filter_by(**values).values(used=UsageCounter.used + quantity)
    if grant.limit is not None:
        query = query.where(UsageCounter.used + quantity <= grant.limit)
    used = await session.scalar(query.returning(UsageCounter.used))
    if used is None:
        answer = await check(session, user_id, product, feature, quantity)
        raise AppError(
            429,
            "quota_exceeded",
            "The quota for this feature is used up",
            details={
                "limit": answer["limit"],
                "used": answer["used"],
                "resets_at": resets_at.isoformat() if resets_at else None,
            },
        )
    return _answer(grant, used, 0, resets_at)
