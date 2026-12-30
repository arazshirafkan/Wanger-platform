"""Database plumbing.

Each module owns one PostgreSQL schema. Tables never have foreign keys into another module's schema: the shared
references are plain ids (`user_id`, `product_slug`), and cleanup across modules goes through lifecycle hooks.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from wanger_platform.core.config import get_settings
from wanger_platform.core.ids import uuid7

SCHEMAS = (
    "core",
    "identity",
    "connect",
    "billing",
    "notifications",
    "support",
    "status",
    "analytics",
    "developer",
    "config",
    "operations",
)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {datetime: DateTime(timezone=True), uuid.UUID: UUID(as_uuid=True)}


class Id:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7, sort_order=-10)


class Created:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), sort_order=100)


def sqlalchemy_url(url: str) -> str:
    """Accept the plain libpq URLs that Neon, Supabase and Render hand out."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def engine() -> AsyncEngine:
    global _engine, _factory
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            sqlalchemy_url(settings.database_url.get_secret_value()),
            pool_size=settings.database_pool_size,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=280,  # below the idle timeout of serverless PostgreSQL
            # No server-side prepared statements: they break behind transaction poolers (PgBouncer).
            connect_args={"prepare_threshold": None, "connect_timeout": 15},
        )
        _factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """A session that rolls back on error. Callers commit explicitly."""
    engine()
    if _factory is None:  # pragma: no cover
        raise RuntimeError("database is not initialised")
    async with _factory() as session:
        yield session


async def get_session() -> AsyncIterator[AsyncSession]:
    async with session_scope() as session:
        yield session


async def dispose() -> None:
    global _engine, _factory
    if _engine is not None:
        await _engine.dispose()
    _engine = _factory = None
