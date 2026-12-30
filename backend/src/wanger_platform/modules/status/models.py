from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "status"}
STATES = "('operational', 'degraded', 'down', 'maintenance', 'unknown')"


class Component(Created, Base):
    """One line on the status page. It is watched by probes (`probe_url`), by heartbeats, or by hand."""

    __tablename__ = "components"
    __table_args__ = (CheckConstraint(f"state IN {STATES}", name="state"), SCHEMA)

    slug: Mapped[str] = mapped_column(String(60), primary_key=True)
    product_slug: Mapped[str] = mapped_column(String(40))
    name_fa: Mapped[str] = mapped_column(String(80))
    name_en: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    public: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    probe_url: Mapped[str | None] = mapped_column(String(500))
    heartbeat_seconds: Mapped[int | None]
    last_heartbeat_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(String(16), default="unknown", server_default="unknown")
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    checked_at: Mapped[datetime | None]


class DailyUptime(Base):
    """Checks per day. Single results are not stored: 288 rows a day per component would not fit a free plan."""

    __tablename__ = "daily_uptime"
    __table_args__ = (PrimaryKeyConstraint("component_slug", "day"), SCHEMA)

    component_slug: Mapped[str] = mapped_column(ForeignKey("status.components.slug", ondelete="CASCADE"))
    day: Mapped[date]
    checks: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)


class Incident(Id, Created, Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("status IN ('investigating', 'identified', 'monitoring', 'resolved')", name="status"),
        CheckConstraint("impact IN ('minor', 'major', 'critical')", name="impact"),
        Index("ix_incidents_status", "status"),
        SCHEMA,
    )

    title: Mapped[str] = mapped_column(String(200))
    impact: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="investigating")
    components: Mapped[list[str]] = mapped_column(ARRAY(String(60)))
    public: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Opened by monitoring. Its title and texts are fixed sentences, so they cannot leak internals.
    automatic: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    resolved_at: Mapped[datetime | None]


class IncidentUpdate(Id, Created, Base):
    __tablename__ = "incident_updates"
    __table_args__ = (Index("ix_incident_updates_incident_id", "incident_id"), SCHEMA)

    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("status.incidents.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)


class Maintenance(Id, Created, Base):
    __tablename__ = "maintenance_windows"
    __table_args__ = (CheckConstraint("ends_at > starts_at", name="order"), SCHEMA)

    title: Mapped[str] = mapped_column(String(200))
    components: Mapped[list[str]] = mapped_column(ARRAY(String(60)))
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
