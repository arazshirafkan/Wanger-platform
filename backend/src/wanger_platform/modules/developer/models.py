from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, Index, PrimaryKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "developer"}


class DeveloperAccount(Created, Base):
    __tablename__ = "accounts"
    __table_args__ = (CheckConstraint("status IN ('active', 'suspended')", name="status"), SCHEMA)

    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    website: Mapped[str | None] = mapped_column(String(300))
    terms_version: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")


class Application(Id, Created, Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint("status IN ('sandbox', 'in_review', 'live', 'suspended')", name="status"),
        Index("ix_applications_owner_id", "owner_id"),
        SCHEMA,
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("developer.accounts.user_id", ondelete="CASCADE"))
    # The application's own isolated product in connect, and its client in identity.
    product_slug: Mapped[str] = mapped_column(String(40), unique=True)
    client_id: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(1000))
    homepage_url: Mapped[str | None] = mapped_column(String(300))
    privacy_url: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), default="sandbox", server_default="sandbox")
    review_note: Mapped[str | None] = mapped_column(String(500))


class SdkRelease(Created, Base):
    __tablename__ = "sdk_releases"
    __table_args__ = (
        PrimaryKeyConstraint("language", "version"),
        CheckConstraint("status IN ('current', 'supported', 'deprecated')", name="status"),
        SCHEMA,
    )

    language: Mapped[str] = mapped_column(String(20))
    version: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    api_version: Mapped[str] = mapped_column(String(10))
    released_on: Mapped[date]
    notes: Mapped[str] = mapped_column(String(1000), default="")
