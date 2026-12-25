"""Tables that belong to no single module: the job queue (also the transactional outbox) and the audit log."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id


class Job(Id, Created, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'running', 'done', 'dead')", name="status"),
        Index("ix_jobs_due", "run_at", postgresql_where=text("status IN ('pending', 'running')")),
        Index("uq_jobs_dedupe_key", "dedupe_key", unique=True),
        {"schema": "core"},
    )

    kind: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    # When `running`, run_at is the end of the lease: a crashed worker's job becomes due again by itself.
    run_at: Mapped[datetime] = mapped_column(server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    last_error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None]


class AuditEntry(Id, Created, Base):
    """Append-only (a trigger refuses UPDATE and DELETE): who changed what with elevated rights."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_target", "target_type", "target_id"), {"schema": "core"})

    actor_kind: Mapped[str] = mapped_column(String(16))  # user | service | system
    actor_id: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[str] = mapped_column(String(80))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(128))


class AuditNote(Created, Base):
    """The free text of an audit entry. People write names into it, so unlike the entry it can be erased."""

    __tablename__ = "audit_notes"
    __table_args__ = (Index("ix_audit_notes_user_id", "user_id"), {"schema": "core"})

    audit_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.audit_log.id", ondelete="CASCADE"), primary_key=True
    )
    # Whom the text is about, if it is about a user.
    user_id: Mapped[uuid.UUID | None]
    text: Mapped[str] = mapped_column(String(500))


class SchemaState(Base):
    """One row. Lets an older release decide whether it can work with a newer database (see cli.migrate)."""

    __tablename__ = "schema_state"
    __table_args__ = (CheckConstraint("id = 1", name="one_row"), {"schema": "core"})

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # The oldest migration whose release still works. Raise it in a migration that removes something.
    oldest_compatible: Mapped[str] = mapped_column(String(32))
