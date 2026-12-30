from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "support"}


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = SCHEMA

    slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    name_fa: Mapped[str] = mapped_column(String(80))
    name_en: Mapped[str] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class Ticket(Id, Created, Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint("kind IN ('support', 'bug', 'feature', 'feedback')", name="kind"),
        CheckConstraint("status IN ('open', 'waiting_for_user', 'resolved', 'closed')", name="status"),
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="priority"),
        Index("ix_tickets_user", "user_id", "id"),
        Index("ix_tickets_queue", "status", "product_slug", "id"),
        SCHEMA,
    )

    number: Mapped[int] = mapped_column(BigInteger, Identity(start=1001), unique=True)
    user_id: Mapped[uuid.UUID]
    product_slug: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(16), default="support")
    category_slug: Mapped[str | None] = mapped_column(ForeignKey("support.categories.slug"))
    subject: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="open")
    priority: Mapped[str] = mapped_column(String(10), default="normal")
    assignee_id: Mapped[uuid.UUID | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Message(Id, Created, Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("author_kind IN ('user', 'staff')", name="author_kind"),
        # An internal note can only come from staff.
        CheckConstraint("NOT internal OR author_kind = 'staff'", name="internal"),
        Index("ix_messages_ticket", "ticket_id", "id"),
        SCHEMA,
    )

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support.tickets.id", ondelete="CASCADE"))
    author_kind: Mapped[str] = mapped_column(String(8))
    author_id: Mapped[uuid.UUID]
    internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    body: Mapped[str] = mapped_column(Text)


class Attachment(Id, Created, Base):
    """Stored in the database while volumes are small; `content` moves to object storage behind this table."""

    __tablename__ = "attachments"
    __table_args__ = (Index("ix_attachments_ticket_id", "ticket_id"), SCHEMA)

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support.tickets.id", ondelete="CASCADE"))
    uploaded_by: Mapped[uuid.UUID]
    filename: Mapped[str] = mapped_column(String(120))
    media_type: Mapped[str] = mapped_column(String(60))
    size: Mapped[int] = mapped_column(Integer)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
