"""Alembic environment. The database URL and the models come from the application, never from a config file."""

from __future__ import annotations

import asyncio
import importlib
import logging

from alembic import context
from sqlalchemy import Connection, pool, text
from sqlalchemy.ext.asyncio import create_async_engine

from wanger_platform.core.config import get_settings
from wanger_platform.core.db import SCHEMAS, Base, sqlalchemy_url

importlib.import_module("wanger_platform.core.models")
for schema in SCHEMAS[1:]:
    importlib.import_module(f"wanger_platform.modules.{schema}.models")

logging.basicConfig(level=logging.WARNING)
logging.getLogger("alembic").setLevel(logging.INFO)


def include_name(name: str | None, kind: str, _: object) -> bool:
    return kind != "schema" or name in SCHEMAS


def run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_schemas=True,
        include_name=include_name,
        compare_type=True,
        # Next to the platform's own schemas, so the default schema stays unused.
        version_table_schema="core",
    )
    connection.execute(text("CREATE SCHEMA IF NOT EXISTS core"))
    connection.commit()
    with context.begin_transaction():
        # One migration at a time, even when several instances start together.
        connection.execute(text("SET LOCAL lock_timeout = '10s'"))
        connection.execute(text("SELECT pg_advisory_xact_lock(727001)"))
        context.run_migrations()


async def main() -> None:
    engine = create_async_engine(
        sqlalchemy_url(get_settings().database_url.get_secret_value()), poolclass=pool.NullPool
    )
    async with engine.connect() as connection:
        await connection.run_sync(run)
    await engine.dispose()


asyncio.run(main())
