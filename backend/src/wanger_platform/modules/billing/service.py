"""Promotions and what billing does when an account is exported, merged or deleted."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, lifecycle
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError, conflict
from wanger_platform.modules.billing import credits, plans
from wanger_platform.modules.billing.models import (
    CURRENT,
    CreditTransaction,
    EntitlementOverride,
    Invoice,
    Promotion,
    PromotionRedemption,
    Subscription,
    UsageCounter,
    UsageRecord,
)


async def redeem(session: AsyncSession, user_id: uuid.UUID, code: str) -> dict[str, Any]:
    # The row lock makes max_redemptions exact.
    promotion = await session.scalar(
        select(Promotion).where(Promotion.code == code.strip().upper()).with_for_update()
    )
    moment = now()
    if (
        promotion is None
        or not promotion.active
        or (promotion.ends_at is not None and promotion.ends_at <= moment)
        or (promotion.max_redemptions is not None and promotion.redeemed >= promotion.max_redemptions)
    ):
        raise AppError(404, "promotion_not_valid", "This code is not valid")
    if await session.get(PromotionRedemption, (promotion.code, user_id)) is not None:
        raise conflict("promotion_already_used", "This code was already used on this account")
    until = moment + timedelta(days=promotion.days)
    if promotion.plan_code:
        plan, running = await plans.current(session, user_id)
        offered = await plans.get_plan(session, promotion.plan_code)
        if running is not None and (running.provider != "promotion" or plan.rank >= offered.rank):
            raise conflict("plan_already_active", "You already have a plan; the code stays usable")
        await plans.subscribe(session, user_id, promotion.plan_code, provider="promotion", period_end=until)
    session.add(PromotionRedemption(code=promotion.code, user_id=user_id))
    promotion.redeemed += 1
    if promotion.credits:
        await credits.grant(
            session,
            user_id,
            promotion.credits,
            kind="promotion",
            key=f"promotion:{promotion.code}:{user_id}",
            expires_at=until,
            details={"code": promotion.code},
        )
    return {"credits": promotion.credits, "plan": promotion.plan_code, "valid_until": until}


async def _export(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    transactions = await session.scalars(
        select(CreditTransaction).where(CreditTransaction.user_id == user_id).order_by(CreditTransaction.id)
    )
    subscriptions = await session.scalars(select(Subscription).where(Subscription.user_id == user_id))
    invoices = await session.scalars(select(Invoice).where(Invoice.user_id == user_id))
    usage = await session.scalars(select(UsageCounter).where(UsageCounter.user_id == user_id))
    return {
        "subscriptions": [
            {"plan": s.plan_code, "status": s.status, "from": s.created_at, "until": s.period_end}
            for s in subscriptions
        ],
        "credit_transactions": [
            {
                "at": t.created_at,
                "kind": t.kind,
                "amount": t.amount,
                "product": t.source,
                "feature": t.feature,
            }
            for t in transactions
        ],
        "invoices": [
            {"at": i.created_at, "amount_minor": i.amount_minor, "currency": i.currency, "status": i.status}
            for i in invoices
        ],
        "usage": [
            {"product": u.product_slug, "feature": u.feature, "period": u.period_start, "used": u.used}
            for u in usage
        ],
    }


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    await credits.erase(session, user_id)
    await session.execute(
        update(Subscription)
        .where(Subscription.user_id == user_id, Subscription.status.in_(CURRENT))
        .values(status="canceled", ended_at=now())
    )
    for table in (EntitlementOverride, UsageRecord, UsageCounter, PromotionRedemption):
        await session.execute(delete(table).where(table.user_id == user_id))


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    await credits.transfer(session, source, target)
    _, theirs = await plans.current(session, source)
    plan, mine = await plans.current(session, target)
    if theirs is not None:
        better = (await plans.get_plan(session, theirs.plan_code)).rank > plan.rank
        if better:
            if mine is not None:
                mine.status, mine.ended_at = "canceled", now()
                await session.flush()
            theirs.user_id = target
        else:
            theirs.status, theirs.ended_at = "canceled", now()
    await session.execute(update(Invoice).where(Invoice.user_id == source).values(user_id=target))
    await session.flush()
    await _erase(session, source)


lifecycle.register("billing", erase=_erase, export=_export, merge=_merge)


@jobs.handler("billing.cleanup", every=timedelta(days=1))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    # Usage records only serve idempotency and disputes; the counters keep the totals.
    await session.execute(delete(UsageRecord).where(UsageRecord.created_at < now() - timedelta(days=90)))
    old = (now() - timedelta(days=400)).date()
    await session.execute(
        delete(UsageCounter).where(UsageCounter.period_start < old, UsageCounter.period_start > plans.EPOCH)
    )


@jobs.handler("billing.watch", every=timedelta(hours=1))
async def _watch(session: AsyncSession, _: dict[str, Any]) -> None:
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    spent = -CreditTransaction.amount
    query = (
        select(
            CreditTransaction.source,
            func.coalesce(func.sum(spent).filter(CreditTransaction.created_at >= midnight), 0),
            func.coalesce(func.sum(spent).filter(CreditTransaction.created_at < midnight), 0),
        )
        .where(
            CreditTransaction.kind == "consumption",
            CreditTransaction.created_at >= midnight - timedelta(days=7),
        )
        .group_by(CreditTransaction.source)
    )
    for product, amount, week in (await session.execute(query)).all():
        floor = get_settings().alert_usage_min_credits
        await jobs.alert_unusual(session, product, "credits", int(amount), int(week) / 7, floor)
