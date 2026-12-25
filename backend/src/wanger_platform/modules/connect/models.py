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
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "connect"}


class Product(Created, Base):
    """A Wanger product, or the private workspace of an outside developer's application (`external`)."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z][a-z0-9-]{1,39}$'", name="slug"),
        CheckConstraint("status IN ('planned', 'active', 'retired')", name="status"),
        SCHEMA,
    )

    slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    name_fa: Mapped[str] = mapped_column(String(80))
    name_en: Mapped[str] = mapped_column(String(80))
    url: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    # Health, relationship and similar products: analytics never receive a user reference from them.
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    external: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class ApiKey(Id, Created, Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        Index("ix_api_keys_product_slug", "product_slug"),
        CheckConstraint("environment IN ('live', 'test')", name="environment"),
        SCHEMA,
    )

    product_slug: Mapped[str] = mapped_column(ForeignKey("connect.products.slug"))
    name: Mapped[str] = mapped_column(String(80))
    environment: Mapped[str] = mapped_column(String(8), default="live")
    prefix: Mapped[str] = mapped_column(String(32))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    created_by: Mapped[uuid.UUID | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]


class WebhookEndpoint(Id, Created, Base):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (Index("ix_webhook_endpoints_product_slug", "product_slug"), SCHEMA)

    product_slug: Mapped[str] = mapped_column(ForeignKey("connect.products.slug"))
    url: Mapped[str] = mapped_column(String(500))
    # Encrypted, not hashed: signing needs the original value.
    secret_encrypted: Mapped[str] = mapped_column(Text)
    event_types: Mapped[list[str]] = mapped_column(ARRAY(String(80)))
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    disabled_reason: Mapped[str | None] = mapped_column(String(200))


class Event(Id, Created, Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_product", "product_slug", "id"), SCHEMA)

    product_slug: Mapped[str] = mapped_column(String(40))
    type: Mapped[str] = mapped_column(String(80))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)


class WebhookDelivery(Id, Created, Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("endpoint_id", "event_id"),
        CheckConstraint("status IN ('pending', 'delivered', 'failed')", name="status"),
        Index("ix_webhook_deliveries_event_id", "event_id"),
        SCHEMA,
    )

    endpoint_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("connect.webhook_endpoints.id", ondelete="CASCADE")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("connect.events.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    response_status: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(String(200))
    delivered_at: Mapped[datetime | None]


class ApiUsage(Base):
    """Requests per credential and day."""

    __tablename__ = "api_usage"
    __table_args__ = (
        PrimaryKeyConstraint("day", "credential"),
        Index("ix_api_usage_product", "product_slug", "day"),
        SCHEMA,
    )

    day: Mapped[date]
    credential: Mapped[str] = mapped_column(String(80))
    product_slug: Mapped[str] = mapped_column(String(40))
    requests: Mapped[int] = mapped_column(BigInteger, default=0)
    errors: Mapped[int] = mapped_column(BigInteger, default=0)
    limited: Mapped[int] = mapped_column(BigInteger, default=0)
