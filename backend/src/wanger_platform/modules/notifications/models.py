from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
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

SCHEMA = {"schema": "notifications"}
CATEGORIES = ("security", "transactional", "reminder", "social", "marketing")
CHANNELS = ("email", "telegram", "web_push")  # every notification is also in the in-app inbox


class EventType(Created, Base):
    """Something a product may tell its users. Unregistered events cannot be sent."""

    __tablename__ = "event_types"
    __table_args__ = (
        CheckConstraint(
            "category IN ('security', 'transactional', 'reminder', 'social', 'marketing')", name="category"
        ),
        SCHEMA,
    )

    key: Mapped[str] = mapped_column(String(80), primary_key=True)  # <product>.<event>
    product_slug: Mapped[str] = mapped_column(String(40), index=True)
    category: Mapped[str] = mapped_column(String(16))
    channels: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    # Outside the inbox, sensitive events only say "you have a new message in <product>".
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False)


class Template(Base):
    __tablename__ = "templates"
    __table_args__ = (PrimaryKeyConstraint("event_key", "locale"), SCHEMA)

    event_key: Mapped[str] = mapped_column(ForeignKey("notifications.event_types.key", ondelete="CASCADE"))
    locale: Mapped[str] = mapped_column(String(2))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(1000))


class Preference(Base):
    """Only deviations from the defaults are stored."""

    __tablename__ = "preferences"
    __table_args__ = (PrimaryKeyConstraint("user_id", "product_slug", "category", "channel"), SCHEMA)

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    category: Mapped[str] = mapped_column(String(16))
    channel: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean)


class Notification(Id, Created, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("product_slug", "idempotency_key"),
        CheckConstraint("status IN ('scheduled', 'sent', 'canceled')", name="status"),
        Index("ix_notifications_user", "user_id", "id"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    event_key: Mapped[str] = mapped_column(String(80))
    category: Mapped[str] = mapped_column(String(16))
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    channels: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    title: Mapped[str] = mapped_column(String(400))
    body: Mapped[str] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), default="scheduled")
    send_at: Mapped[datetime]
    read_at: Mapped[datetime | None]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class Delivery(Id, Created, Base):
    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("notification_id", "channel"),
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'skipped')", name="status"),
        Index("ix_deliveries_channel", "channel", "sent_at"),
        SCHEMA,
    )

    notification_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notifications.notifications.id", ondelete="CASCADE")
    )
    channel: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(200))
    sent_at: Mapped[datetime | None]


class PushSubscription(Id, Created, Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (Index("ix_push_subscriptions_user_id", "user_id"), SCHEMA)

    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    endpoint: Mapped[str] = mapped_column(String(1000), unique=True)
    p256dh: Mapped[str] = mapped_column(String(120))
    auth: Mapped[str] = mapped_column(String(40))


class MailBlock(Created, Base):
    """An address that mail must not go to. Only a keyed hash is kept: the list is no address book."""

    __tablename__ = "mail_blocks"
    __table_args__ = (CheckConstraint("reason IN ('bounced', 'complained')", name="reason"), SCHEMA)

    address_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    reason: Mapped[str] = mapped_column(String(16))
