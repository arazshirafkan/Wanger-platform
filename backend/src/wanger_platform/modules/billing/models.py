from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "billing"}
ANY_PRODUCT = "*"
FREE = "free"
CURRENT = ("active", "trialing", "past_due")
PERIODS = "period IN ('none', 'day', 'month')"


class Plan(Created, Base):
    """Prices are deliberately absent: they belong to the payment provider that is chosen later."""

    __tablename__ = "plans"
    __table_args__ = (CheckConstraint("monthly_credits >= 0", name="monthly_credits"), SCHEMA)

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    name_fa: Mapped[str] = mapped_column(String(80))
    name_en: Mapped[str] = mapped_column(String(80))
    rank: Mapped[int] = mapped_column(Integer, default=0)
    monthly_credits: Mapped[int] = mapped_column(Integer, default=0)
    public: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class PlanFeature(Base):
    """An entitlement of a plan, for one product or (`*`) for all of them."""

    __tablename__ = "plan_features"
    __table_args__ = (
        PrimaryKeyConstraint("plan_code", "product_slug", "feature"),
        CheckConstraint(PERIODS, name="period"),
        CheckConstraint("limit_value IS NULL OR limit_value >= 0", name="limit_value"),
        SCHEMA,
    )

    plan_code: Mapped[str] = mapped_column(ForeignKey("billing.plans.code", ondelete="CASCADE"))
    product_slug: Mapped[str] = mapped_column(String(40), default=ANY_PRODUCT)
    feature: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    limit_value: Mapped[int | None]  # None: unlimited
    period: Mapped[str] = mapped_column(String(8), default="none")


class EntitlementOverride(Created, Base):
    __tablename__ = "entitlement_overrides"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", "product_slug", "feature"),
        CheckConstraint(PERIODS, name="period"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    feature: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    limit_value: Mapped[int | None]
    period: Mapped[str] = mapped_column(String(8), default="none")
    expires_at: Mapped[datetime | None]
    reason: Mapped[str] = mapped_column(String(200))


class Subscription(Id, Created, Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'trialing', 'past_due', 'canceled', 'expired')", name="status"),
        Index(
            "uq_subscriptions_current",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('active', 'trialing', 'past_due')"),
        ),
        Index("ix_subscriptions_provider_ref", "provider", "provider_ref"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    plan_code: Mapped[str] = mapped_column(ForeignKey("billing.plans.code"))
    status: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(20))  # manual | promotion | a payment provider
    provider_ref: Mapped[str | None] = mapped_column(String(200))
    period_end: Mapped[datetime | None]  # None: until it is ended by hand
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    ended_at: Mapped[datetime | None]


class CreditAccount(Base):
    """The balance. Its row lock serialises every change of one user's credits."""

    __tablename__ = "credit_accounts"
    __table_args__ = (CheckConstraint("balance >= 0", name="balance"), SCHEMA)

    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class CreditLot(Id, Created, Base):
    """Credits that were granted together and expire together. The earliest expiry is spent first."""

    __tablename__ = "credit_lots"
    __table_args__ = (
        CheckConstraint("remaining >= 0 AND remaining <= granted", name="remaining"),
        Index("ix_credit_lots_open", "user_id", "expires_at", postgresql_where=text("remaining > 0")),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(16))  # the kind of the transaction that granted it
    granted: Mapped[int] = mapped_column(BigInteger)
    remaining: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime | None]


class CreditTransaction(Id, Created, Base):
    """The ledger. Append-only (a trigger refuses UPDATE and DELETE); corrections are new rows."""

    __tablename__ = "credit_transactions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('allocation', 'consumption', 'refund', 'adjustment', 'promotion', 'expiry', 'transfer')",
            name="kind",
        ),
        CheckConstraint("amount <> 0", name="amount"),
        UniqueConstraint("source", "idempotency_key"),
        Index("ix_credit_transactions_user", "user_id", "id"),
        Index("ix_credit_transactions_related_id", "related_id"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[int] = mapped_column(BigInteger)
    balance_after: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(40))  # a product slug, or `platform`
    idempotency_key: Mapped[str] = mapped_column(String(160))
    feature: Mapped[str | None] = mapped_column(String(80))
    related_id: Mapped[uuid.UUID | None]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class UsageRecord(Id, Created, Base):
    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint("product_slug", "idempotency_key"),
        Index("ix_usage_records_user_id", "user_id"),
        Index("ix_usage_records_created_at", "created_at"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    feature: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[int] = mapped_column(BigInteger)
    idempotency_key: Mapped[str] = mapped_column(String(160))


class UsageCounter(Base):
    __tablename__ = "usage_counters"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", "product_slug", "feature", "period_start"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    feature: Mapped[str] = mapped_column(String(80))
    period_start: Mapped[date]
    used: Mapped[int] = mapped_column(BigInteger, default=0)


class Invoice(Id, Created, Base):
    """A copy of what the payment provider invoiced. The platform itself never charges anyone."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("provider", "provider_ref"),
        CheckConstraint("status IN ('open', 'paid', 'void', 'refunded')", name="status"),
        Index("ix_invoices_user_id", "user_id"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    provider: Mapped[str] = mapped_column(String(20))
    provider_ref: Mapped[str] = mapped_column(String(200))
    plan_code: Mapped[str] = mapped_column(String(40))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(16))


class PaymentEvent(Id, Created, Base):
    __tablename__ = "payment_events"
    __table_args__ = (UniqueConstraint("provider", "event_id"), SCHEMA)

    provider: Mapped[str] = mapped_column(String(20))
    event_id: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(80))
    outcome: Mapped[str] = mapped_column(String(80))


class Promotion(Created, Base):
    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint("credits > 0 OR plan_code IS NOT NULL", name="gives_something"),
        SCHEMA,
    )

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    credits: Mapped[int] = mapped_column(Integer, default=0)
    plan_code: Mapped[str | None] = mapped_column(ForeignKey("billing.plans.code"))
    days: Mapped[int] = mapped_column(Integer, default=30)
    max_redemptions: Mapped[int | None]
    redeemed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ends_at: Mapped[datetime | None]
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class PromotionRedemption(Created, Base):
    __tablename__ = "promotion_redemptions"
    __table_args__ = (PrimaryKeyConstraint("code", "user_id"), SCHEMA)

    code: Mapped[str] = mapped_column(ForeignKey("billing.promotions.code", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID]


class ProviderCost(Base):
    """What outside providers (mostly AI) cost a product per day, as reported by the product."""

    __tablename__ = "provider_costs"
    __table_args__ = (PrimaryKeyConstraint("day", "product_slug", "provider", "metric"), SCHEMA)

    day: Mapped[date]
    product_slug: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(40))
    metric: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[int] = mapped_column(BigInteger)
    cost_micros: Mapped[int] = mapped_column(BigInteger)  # millionths of a US dollar
