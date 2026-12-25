from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id


class Alert(Id, Created, Base):
    """One problem that a person should know about, from its start to its end."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("severity IN ('info', 'warning', 'critical')", name="severity"),
        Index("uq_alerts_open_key", "key", unique=True, postgresql_where=text("resolved_at IS NULL")),
        Index("ix_alerts_key", "key"),
        {"schema": "operations"},
    )

    key: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(16))
    product_slug: Mapped[str | None] = mapped_column(String(40))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # When the first message about it really left. Empty means that nobody has been told yet.
    reached_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]
    # The staff member who closed it; empty when the problem ended by itself.
    resolved_by: Mapped[uuid.UUID | None]
