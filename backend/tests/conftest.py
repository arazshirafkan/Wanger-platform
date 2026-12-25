"""Tests run against a real PostgreSQL (WP_TEST_DATABASE_URL). Nothing of the database is mocked.

The role must be a superuser of a throw-away server: every parallel worker (`pytest -n 4`) creates its own database.
"""

from __future__ import annotations

import os

import psycopg
from psycopg import sql

BASE_URL = os.environ.get("WP_TEST_DATABASE_URL", "postgresql://wanger:wanger@localhost:5433/wanger_test")
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
DATABASE = BASE_URL.rsplit("/", 1)[1] + (f"_{WORKER}" if WORKER else "")
if WORKER:
    with psycopg.connect(BASE_URL, autocommit=True) as _admin:
        if not _admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone():
            _admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))

os.environ.update(
    WP_ENVIRONMENT="test",
    WP_DATABASE_URL=f"{BASE_URL.rsplit('/', 1)[0]}/{DATABASE}",
    WP_PUBLIC_URL="http://platform.test",
    WP_DASHBOARD_URL="http://dashboard.test",
    WP_CORS_ORIGINS="http://dashboard.test",
    WP_OWNER_EMAILS="owner@example.com",
    WP_EMBEDDED_WORKER="false",
    WP_TICK_SECRET="tick-secret-for-tests",
    WP_ALLOW_PRIVATE_TARGETS="true",
)

from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text

from tests.helpers import World
from wanger_platform.cli import migrate
from wanger_platform.core import db, ratelimit
from wanger_platform.main import create_app
from wanger_platform.modules.connect import service as connect
from wanger_platform.modules.connect.events import EVENTS
from wanger_platform.modules.notifications import channels
from wanger_platform.seed import seed


@pytest.fixture(scope="session", autouse=True)
def _schema() -> Iterator[None]:
    migrate("base")
    migrate()
    yield


@pytest.fixture(scope="session")
def app(_schema: None) -> FastAPI:
    return create_app()


@pytest_asyncio.fixture(autouse=True)
async def _clean(_schema: None) -> AsyncIterator[None]:
    names = ", ".join(str(t) for t in db.Base.metadata.sorted_tables)
    async with db.session_scope() as session:
        await session.execute(text("SET LOCAL session_replication_role = replica"))  # append-only triggers
        await session.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        await session.commit()
        await seed(session)
    ratelimit.limiter.clear()
    channels.console_outbox.clear()
    connect._pending.clear()
    yield
    # Whatever a test published must be what the contract promises.
    async with db.session_scope() as session:
        for kind, data in await session.execute(text("SELECT type, data FROM connect.events")):
            if kind.startswith(connect.RESERVED_PREFIXES):
                EVENTS[kind].model_validate(data)


@pytest_asyncio.fixture
async def world(app: FastAPI) -> AsyncIterator[World]:
    async with World(app) as w:
        yield w
