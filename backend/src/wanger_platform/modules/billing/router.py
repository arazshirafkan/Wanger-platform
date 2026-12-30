"""Wanger Billing."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from wanger_platform.core import jobs, ratelimit
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import conflict, forbidden, not_found
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff, user
from wanger_platform.modules.billing import credits, payments, plans
from wanger_platform.modules.billing import service as billing
from wanger_platform.modules.billing.models import (
    ANY_PRODUCT,
    CURRENT,
    FREE,
    CreditTransaction,
    EntitlementOverride,
    Invoice,
    Plan,
    PlanFeature,
    Promotion,
    ProviderCost,
    Subscription,
)
from wanger_platform.modules.identity import api as identity

router = APIRouter()

Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")]
Feature = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{1,79}$")]
IdempotencyKey = Annotated[str, Field(min_length=8, max_length=120, pattern=r"^[\x21-\x7e]+$")]
Amount = Annotated[int, Field(ge=1, le=1_000_000)]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class FeatureIn(BaseModel):
    product_slug: str = Field(ANY_PRODUCT, max_length=40)
    feature: Feature
    enabled: bool = True
    limit_value: int | None = Field(None, ge=0, description="null means unlimited")
    period: Literal["none", "day", "month"] = "none"


class FeatureOut(FeatureIn, Out):
    pass


class PlanIn(BaseModel):
    name_fa: str = Field(min_length=1, max_length=80)
    name_en: str = Field(min_length=1, max_length=80)
    rank: int = Field(0, ge=0, le=100)
    monthly_credits: int = Field(0, ge=0, le=10_000_000)
    public: bool = True
    features: list[FeatureIn] = Field(default=[], max_length=300)


class PlanOut(Out):
    code: str
    name_fa: str
    name_en: str
    rank: int
    monthly_credits: int
    public: bool
    features: list[FeatureOut] = []


class EntitlementOut(BaseModel):
    feature: str
    allowed: bool
    reason: Literal["ok", "limit_reached", "not_in_plan"]
    plan: str
    limit: int | None
    used: int
    remaining: int | None
    period: str
    resets_at: datetime | None


class SubscriptionOut(Out):
    id: uuid.UUID
    user_id: uuid.UUID
    plan_code: str
    status: str
    provider: str
    period_end: datetime | None
    cancel_at_period_end: bool
    created_at: datetime


class BillingOut(BaseModel):
    plan: str
    plan_name_fa: str
    plan_name_en: str
    subscription: SubscriptionOut | None
    credits: int


class TransactionOut(Out):
    id: uuid.UUID
    kind: str
    amount: int
    balance_after: int
    source: str
    feature: str | None
    created_at: datetime


class InvoiceOut(Out):
    id: uuid.UUID
    plan_code: str
    amount_minor: int
    currency: str
    status: str
    created_at: datetime


class Redeem(BaseModel):
    code: str = Field(min_length=3, max_length=40)


class CheckIn(BaseModel):
    user_id: uuid.UUID
    feature: Feature
    quantity: int = Field(1, ge=0, le=1_000_000)


class UsageIn(BaseModel):
    user_id: uuid.UUID
    feature: Feature
    quantity: Amount = 1
    idempotency_key: IdempotencyKey


class ConsumeIn(BaseModel):
    user_id: uuid.UUID
    amount: Amount
    feature: Feature
    idempotency_key: IdempotencyKey


class RefundIn(BaseModel):
    transaction_id: uuid.UUID
    amount: Amount | None = Field(None, description="Omit to refund everything that is left")
    idempotency_key: IdempotencyKey


class CreditResult(BaseModel):
    transaction_id: uuid.UUID
    amount: int
    balance: int


class CostIn(BaseModel):
    day: date
    provider: str = Field(pattern=r"^[a-z0-9_.-]{1,40}$")
    metric: str = Field(pattern=r"^[a-zA-Z0-9_./:-]{1,80}$")
    quantity: int = Field(ge=0)
    cost_micros: int = Field(ge=0, description="Total of the day so far, in millionths of a US dollar")


class GrantPlan(BaseModel):
    plan_code: Code
    days: int | None = Field(None, ge=1, le=3660, description="null: until it is ended by hand")
    reason: str = Field(min_length=3, max_length=200)


class Adjust(BaseModel):
    amount: int = Field(ge=-1_000_000, le=1_000_000)
    expires_in_days: int | None = Field(None, ge=1, le=3660)
    reason: str = Field(min_length=3, max_length=200)
    idempotency_key: IdempotencyKey


class OverrideIn(BaseModel):
    enabled: bool = True
    limit_value: int | None = Field(None, ge=0)
    period: Literal["none", "day", "month"] = "none"
    expires_at: datetime | None = None
    reason: str = Field(min_length=3, max_length=200)


class PromotionIn(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9_-]{3,40}$")
    credits: int = Field(0, ge=0, le=1_000_000)
    plan_code: Code | None = None
    days: int = Field(30, ge=1, le=366)
    max_redemptions: int | None = Field(None, ge=1)
    ends_at: datetime | None = None


class PromotionOut(PromotionIn, Out):
    redeemed: int
    active: bool


# --- public and user --------------------------------------------------------------------------------------------


async def _plans(session: SessionDep, *, public_only: bool) -> list[dict[str, Any]]:
    query = select(Plan).order_by(Plan.rank)
    if public_only:
        query = query.where(Plan.public)
    features: dict[str, list[PlanFeature]] = {}
    for feature in await session.scalars(
        select(PlanFeature).order_by(PlanFeature.product_slug, PlanFeature.feature)
    ):
        features.setdefault(feature.plan_code, []).append(feature)
    return [
        {
            "code": p.code,
            "name_fa": p.name_fa,
            "name_en": p.name_en,
            "rank": p.rank,
            "monthly_credits": p.monthly_credits,
            "public": p.public,
            "features": features.get(p.code, []),
        }
        for p in await session.scalars(query)
    ]


@router.get("/v1/plans", response_model=list[PlanOut], tags=["Billing"])
async def list_plans(session: SessionDep) -> Any:
    return await _plans(session, public_only=True)


async def _billing_of(session: SessionDep, user_id: uuid.UUID) -> dict[str, Any]:
    balance = await credits.balance(session, user_id)
    plan, subscription = await plans.current(session, user_id)
    await session.commit()
    return {
        "plan": plan.code,
        "plan_name_fa": plan.name_fa,
        "plan_name_en": plan.name_en,
        "subscription": subscription,
        "credits": balance,
    }


@router.get("/v1/me/billing", response_model=BillingOut, tags=["Billing"])
async def my_billing(session: SessionDep, principal: Principal = user("billing:read")) -> Any:
    return await _billing_of(session, principal.uid)


@router.get("/v1/me/entitlements", response_model=list[EntitlementOut], tags=["Billing"])
async def my_entitlements(session: SessionDep, principal: Principal = user("billing:read")) -> Any:
    """What the signed-in user may do in the product whose client this token was issued to."""
    return await plans.everything(session, principal.uid, principal.product)


@router.get("/v1/me/credits/transactions", response_model=Page[TransactionOut], tags=["Billing"])
async def my_transactions(
    session: SessionDep, page: Paging, principal: Principal = user("billing:read")
) -> Any:
    query = select(CreditTransaction).where(CreditTransaction.user_id == principal.uid)
    return await paginate(session, query, CreditTransaction.id, page)


@router.get("/v1/me/invoices", response_model=Page[InvoiceOut], tags=["Billing"])
async def my_invoices(session: SessionDep, page: Paging, principal: Principal = user("billing:read")) -> Any:
    return await paginate(session, select(Invoice).where(Invoice.user_id == principal.uid), Invoice.id, page)


@router.post("/v1/me/subscription/cancel", response_model=SubscriptionOut, tags=["Billing"])
async def cancel_subscription(session: SessionDep, principal: Principal = user("billing:manage")) -> Any:
    """Ends the plan at the end of the paid period; a plan without a period ends at once."""
    _, subscription = await plans.current(session, principal.uid)
    if subscription is None:
        raise not_found("Subscription")
    if subscription.provider_ref and subscription.provider in payments.providers():
        await payments.provider(subscription.provider).cancel(subscription.provider_ref)
    if subscription.period_end is None:
        await plans.end(session, subscription)
    else:
        subscription.cancel_at_period_end = True
    await session.commit()
    return subscription


@router.post("/v1/me/promotions/redeem", tags=["Billing"])
async def redeem(
    body: Redeem, session: SessionDep, principal: Principal = user("billing:manage")
) -> dict[str, Any]:
    ratelimit.enforce(f"redeem:{principal.uid}", 10, 3600)  # codes must not be guessable
    result = await billing.redeem(session, principal.uid, body.code)
    await session.commit()
    return result


# --- product services -------------------------------------------------------------------------------------------


def _live(principal: Principal) -> None:
    if principal.test:
        raise forbidden("Test keys cannot change credits or usage", "test_key")


@router.post("/v1/entitlements/check", response_model=EntitlementOut, tags=["Billing for services"])
async def check_entitlement(
    body: CheckIn, session: SessionDep, principal: Principal = service("entitlements:read")
) -> Any:
    await identity.require_member(session, body.user_id, principal.product)
    return await plans.check(session, body.user_id, principal.product, body.feature, body.quantity)


@router.get(
    "/v1/users/{user_id}/entitlements", response_model=list[EntitlementOut], tags=["Billing for services"]
)
async def user_entitlements(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = service("entitlements:read")
) -> Any:
    await identity.require_member(session, user_id, principal.product)
    return await plans.everything(session, user_id, principal.product)


@router.post("/v1/usage", response_model=EntitlementOut, tags=["Billing for services"])
async def record_usage(
    body: UsageIn, session: SessionDep, principal: Principal = service("usage:write")
) -> Any:
    """Check a quota and count against it, atomically. 429 `quota_exceeded` when it is used up."""
    _live(principal)
    await identity.require_member(session, body.user_id, principal.product)
    result = await plans.record_usage(
        session, body.user_id, principal.product, body.feature, body.quantity, body.idempotency_key
    )
    await session.commit()
    return result


@router.get("/v1/users/{user_id}/credits", tags=["Billing for services"])
async def user_credits(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = service("credits:consume")
) -> dict[str, int]:
    await identity.require_member(session, user_id, principal.product)
    balance = await credits.balance(session, user_id)
    await session.commit()
    return {"balance": balance}


def _result(transaction: CreditTransaction) -> dict[str, Any]:
    return {
        "transaction_id": transaction.id,
        "amount": transaction.amount,
        "balance": transaction.balance_after,
    }


@router.post("/v1/credits/consume", response_model=CreditResult, tags=["Billing for services"])
async def consume_credits(
    body: ConsumeIn, session: SessionDep, principal: Principal = service("credits:consume")
) -> Any:
    """Spend credits before calling the paid provider. Safe to repeat with the same idempotency key."""
    _live(principal)
    await identity.require_member(session, body.user_id, principal.product)
    transaction = await credits.consume(
        session,
        body.user_id,
        body.amount,
        product=principal.product,
        key=body.idempotency_key,
        feature=body.feature,
    )
    await session.commit()
    return _result(transaction)


@router.post("/v1/credits/refund", response_model=CreditResult, tags=["Billing for services"])
async def refund_credits(
    body: RefundIn, session: SessionDep, principal: Principal = service("credits:consume")
) -> Any:
    """Return credits of a consumption that did not deliver. Only the product that consumed can refund."""
    _live(principal)
    transaction = await credits.refund(
        session, body.transaction_id, body.amount, product=principal.product, key=body.idempotency_key
    )
    await session.commit()
    return _result(transaction)


@router.put("/v1/costs", status_code=204, tags=["Billing for services"])
async def report_cost(
    body: CostIn, session: SessionDep, principal: Principal = service("usage:write")
) -> None:
    """Report what an outside provider cost on one day. Send the day's running total; repeating it is safe."""
    _live(principal)
    values = {**body.model_dump(), "product_slug": principal.product}
    await session.execute(
        insert(ProviderCost)
        .values(values)
        .on_conflict_do_update(
            index_elements=["day", "product_slug", "provider", "metric"],
            set_={"quantity": body.quantity, "cost_micros": body.cost_micros},
        )
    )
    limit = get_settings().alert_daily_cost_usd
    today = select(func.sum(ProviderCost.cost_micros)).where(
        ProviderCost.product_slug == principal.product, ProviderCost.day == body.day
    )
    dollars = float(await session.scalar(today) or 0) / 1_000_000
    if limit and dollars >= limit and body.day >= (now() - timedelta(days=1)).date():
        key = f"cost:{principal.product}:{body.day}"
        await jobs.alert(
            session,
            key,
            "cost_high",
            product=principal.product,
            day=body.day.isoformat(),
            amount=f"{dollars:.2f}",
        )
    await session.commit()


@router.post("/v1/payments/{provider}/events", tags=["Payments"])
async def payment_event(provider: str, request: Request, session: SessionDep) -> dict[str, str]:
    """Signed events of a payment provider."""
    ratelimit.enforce(f"payments:{request.state.client_ip}", 300)
    outcome = await payments.handle(session, provider, request.headers, await request.body())
    await session.commit()
    return {"outcome": outcome}


# --- administration ---------------------------------------------------------------------------------------------
# Plans and credits count in every product, so product-limited roles cannot manage them.


def _global(principal: Principal) -> None:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")


@router.get("/v1/admin/plans", response_model=list[PlanOut], tags=["Administration"])
async def admin_plans(
    session: SessionDep, principal: Principal = staff("admin", "support", "analyst")
) -> Any:
    return await _plans(session, public_only=False)


@router.put("/v1/admin/plans/{code}", response_model=PlanOut, tags=["Administration"])
async def put_plan(
    code: Code, body: PlanIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    """Create a plan or replace it together with all of its features."""
    _global(principal)
    keys = [(f.product_slug, f.feature) for f in body.features]
    if len(keys) != len(set(keys)):
        raise conflict("duplicate_feature", "A feature is listed twice")
    values = body.model_dump(exclude={"features"})
    await session.execute(
        insert(Plan).values(code=code, **values).on_conflict_do_update(index_elements=["code"], set_=values)
    )
    await session.execute(delete(PlanFeature).where(PlanFeature.plan_code == code))
    session.add_all([PlanFeature(plan_code=code, **f.model_dump()) for f in body.features])
    audit(session, request, principal, "plan.saved", "plan", code, monthly_credits=body.monthly_credits)
    await session.commit()
    return next(p for p in await _plans(session, public_only=False) if p["code"] == code)


@router.get("/v1/admin/users/{user_id}/billing", response_model=BillingOut, tags=["Administration"])
async def admin_user_billing(
    user_id: uuid.UUID, session: SessionDep, principal: Principal = staff("admin", "support")
) -> Any:
    _global(principal)
    if not await identity.user_exists(session, user_id):
        raise not_found("User")
    return await _billing_of(session, user_id)


@router.get(
    "/v1/admin/users/{user_id}/credits/transactions",
    response_model=Page[TransactionOut],
    tags=["Administration"],
)
async def admin_transactions(
    user_id: uuid.UUID, session: SessionDep, page: Paging, principal: Principal = staff("admin", "support")
) -> Any:
    _global(principal)
    query = select(CreditTransaction).where(CreditTransaction.user_id == user_id)
    return await paginate(session, query, CreditTransaction.id, page)


@router.post(
    "/v1/admin/users/{user_id}/subscription", response_model=SubscriptionOut, tags=["Administration"]
)
async def grant_plan(
    user_id: uuid.UUID,
    body: GrantPlan,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    _global(principal)
    if not await identity.user_exists(session, user_id):
        raise not_found("User")
    until = now() + timedelta(days=body.days) if body.days else None
    subscription = await plans.subscribe(
        session, user_id, body.plan_code, provider="manual", period_end=until
    )
    audit(session, request, principal, "subscription.granted", "user", user_id,
        note=body.reason, plan=body.plan_code, days=body.days,
    )  # fmt: skip
    await session.commit()
    await session.refresh(subscription)
    return subscription


@router.delete("/v1/admin/users/{user_id}/subscription", status_code=204, tags=["Administration"])
async def end_plan(
    user_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    _global(principal)
    _, subscription = await plans.current(session, user_id)
    if subscription is None:
        raise not_found("Subscription")
    await plans.end(session, subscription)
    audit(session, request, principal, "subscription.ended", "user", user_id)
    await session.commit()


@router.post("/v1/admin/users/{user_id}/credits", response_model=CreditResult, tags=["Administration"])
async def adjust_credits(
    user_id: uuid.UUID,
    body: Adjust,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    _global(principal)
    if body.amount == 0:
        raise conflict("zero_amount", "The amount must not be zero")
    if not await identity.user_exists(session, user_id):
        raise not_found("User")
    expires = now() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
    transaction = await credits.grant(
        session,
        user_id,
        body.amount,
        kind="adjustment",
        key=f"admin:{body.idempotency_key}",
        expires_at=expires,
        details={"by": str(principal.uid)},
    )
    audit(
        session,
        request,
        principal,
        "credits.adjusted",
        "user",
        user_id,
        amount=body.amount,
        note=body.reason,
    )
    await session.commit()
    return _result(transaction)


@router.put(
    "/v1/admin/users/{user_id}/entitlements/{product}/{feature}", status_code=204, tags=["Administration"]
)
async def put_override(
    user_id: uuid.UUID,
    product: str,
    feature: Feature,
    body: OverrideIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    if not principal.may_see(product):
        raise not_found("Product")
    await identity.require_member(session, user_id, product)
    values = body.model_dump()
    await session.execute(
        insert(EntitlementOverride)
        .values(user_id=user_id, product_slug=product, feature=feature, **values)
        .on_conflict_do_update(index_elements=["user_id", "product_slug", "feature"], set_=values)
    )
    audit(
        session,
        request,
        principal,
        "entitlement.overridden",
        "user",
        user_id,
        product=product,
        feature=feature,
        note=body.reason,
    )
    await session.commit()


@router.delete(
    "/v1/admin/users/{user_id}/entitlements/{product}/{feature}", status_code=204, tags=["Administration"]
)
async def delete_override(
    user_id: uuid.UUID,
    product: str,
    feature: str,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    override = await session.get(EntitlementOverride, (user_id, product, feature))
    if override is None or not principal.may_see(product):
        raise not_found("Override")
    await session.delete(override)
    audit(session, request, principal, "entitlement.override_removed", "user", user_id, feature=feature)
    await session.commit()


@router.get("/v1/admin/promotions", response_model=list[PromotionOut], tags=["Administration"])
async def list_promotions(session: SessionDep, principal: Principal = staff("admin")) -> Any:
    _global(principal)
    return (await session.scalars(select(Promotion).order_by(Promotion.created_at.desc()).limit(200))).all()


@router.post("/v1/admin/promotions", response_model=PromotionOut, status_code=201, tags=["Administration"])
async def create_promotion(
    body: PromotionIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    _global(principal)
    if not body.credits and not body.plan_code:
        raise conflict("empty_promotion", "A promotion must give credits or a plan")
    if body.plan_code:
        if body.plan_code == FREE:
            raise conflict("free_plan", "A promotion cannot give the free plan")
        await plans.get_plan(session, body.plan_code)
    if await session.get(Promotion, body.code) is not None:
        raise conflict("promotion_exists", "This code already exists")
    promotion = Promotion(**body.model_dump())
    session.add(promotion)
    audit(session, request, principal, "promotion.created", "promotion", body.code)
    await session.commit()
    await session.refresh(promotion)
    return promotion


@router.delete("/v1/admin/promotions/{code}", status_code=204, tags=["Administration"])
async def stop_promotion(
    code: str, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    _global(principal)
    promotion = await session.get(Promotion, code)
    if promotion is None:
        raise not_found("Promotion")
    promotion.active = False
    audit(session, request, principal, "promotion.stopped", "promotion", code)
    await session.commit()


@router.get("/v1/admin/billing/overview", tags=["Administration"])
async def overview(session: SessionDep, principal: Principal = staff("admin", "analyst")) -> dict[str, Any]:
    _global(principal)
    since = now() - timedelta(days=30)
    by_plan = await session.execute(
        select(Subscription.plan_code, func.count())
        .where(Subscription.status.in_(CURRENT))
        .group_by(Subscription.plan_code)
    )
    flows = await session.execute(
        select(CreditTransaction.source, CreditTransaction.kind, func.sum(CreditTransaction.amount))
        .where(CreditTransaction.created_at >= since)
        .group_by(CreditTransaction.source, CreditTransaction.kind)
    )
    return {
        "subscriptions": {plan: count for plan, count in by_plan},
        "credits_30_days": [
            {"source": source, "kind": kind, "amount": int(amount)} for source, kind, amount in flows
        ],
    }


@router.get("/v1/admin/billing/costs", tags=["Administration"])
async def costs(
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    principal: Principal = staff("admin", "analyst"),
) -> list[dict[str, Any]]:
    query = (
        select(
            ProviderCost.product_slug,
            ProviderCost.provider,
            func.sum(ProviderCost.quantity),
            func.sum(ProviderCost.cost_micros),
        )
        .where(ProviderCost.day > (now() - timedelta(days=days)).date())
        .group_by(ProviderCost.product_slug, ProviderCost.provider)
        .order_by(func.sum(ProviderCost.cost_micros).desc())
    )
    if principal.staff_products is not None:
        query = query.where(ProviderCost.product_slug.in_(principal.staff_products))
    return [
        {"product": product, "provider": provider, "quantity": int(quantity), "cost_micros": int(cost)}
        for product, provider, quantity, cost in await session.execute(query)
    ]
