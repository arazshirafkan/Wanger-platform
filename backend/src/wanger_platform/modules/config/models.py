from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKeyConstraint, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created

SCHEMA = {"schema": "config"}
EVERY_PRODUCT = "*"


class Flag(Created, Base):
    """A switch for a feature. `enabled = false` is the emergency switch: off for everybody at once."""

    __tablename__ = "flags"
    __table_args__ = (CheckConstraint("percentage BETWEEN 0 AND 100", name="percentage"), SCHEMA)

    product_slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # The share of users who get it. The same person always gets the same answer.
    percentage: Mapped[int] = mapped_column(Integer, default=100)
    # Also visible to apps on the user's device, not only to the product's server.
    public: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class FlagUser(Created, Base):
    """An exception for one person, such as a tester."""

    __tablename__ = "flag_users"
    __table_args__ = (
        ForeignKeyConstraint(
            ["product_slug", "key"], ["config.flags.product_slug", "config.flags.key"], ondelete="CASCADE"
        ),
        Index("ix_flag_users_user_id", "user_id"),
        SCHEMA,
    )

    product_slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    enabled: Mapped[bool]


class Setting(Created, Base):
    __tablename__ = "settings"
    __table_args__ = (SCHEMA,)

    product_slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    value: Mapped[Any] = mapped_column(JSONB(none_as_null=False))
    public: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
