from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "analytics"}


class EventDefinition(Created, Base):
    """The allowlist. Events and properties that are not defined here are refused, so nobody can collect personal
    data by accident."""

    __tablename__ = "event_definitions"
    __table_args__ = (PrimaryKeyConstraint("product_slug", "name"), SCHEMA)

    product_slug: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(300), default="")
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # {name: type or list of values}
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class Event(Id, Created, Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_product_day", "product_slug", "occurred_at"),
        Index("ix_events_actor", "actor"),
        SCHEMA,
    )

    product_slug: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    # A keyed hash of user and product. It differs per product, so behaviour cannot be joined across products.
    actor: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime]
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class DailyMetric(Base):
    __tablename__ = "daily_metrics"
    __table_args__ = (PrimaryKeyConstraint("product_slug", "day", "name"), SCHEMA)

    product_slug: Mapped[str] = mapped_column(String(40))
    day: Mapped[date]
    name: Mapped[str] = mapped_column(String(80))  # an event name, or `*` for active users of any event
    events: Mapped[int] = mapped_column(BigInteger)
    actors: Mapped[int] = mapped_column(BigInteger)


class RetentionPolicy(Base):
    __tablename__ = "retention_policies"
    __table_args__ = SCHEMA

    product_slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    raw_days: Mapped[int] = mapped_column(Integer)
