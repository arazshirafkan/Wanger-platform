"""The foundation: architecture rules, configuration, jobs, HTTP behaviour and migrations."""

from __future__ import annotations

import ast
import asyncio
import json
import logging as std_logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from tests.helpers import World, code_of
from wanger_platform.core import jobs, logging, outbound, ratelimit, security
from wanger_platform.core.clock import now
from wanger_platform.core.config import Settings
from wanger_platform.core.db import SCHEMAS, Base, session_scope
from wanger_platform.core.ids import uuid7
from wanger_platform.core.ratelimit import MemoryLimiter

SOURCE = Path(__file__).parents[1] / "src" / "wanger_platform"

# The allowed directions. Everything else goes through jobs and events.
MAY_IMPORT = {
    "identity": set(),
    "connect": {"identity"},
    "billing": {"identity", "connect"},
    "notifications": {"identity", "connect"},
    "support": {"identity", "connect"},
    "status": {"identity", "connect"},
    "analytics": {"identity", "connect"},
    "developer": {"identity", "connect"},
    "config": {"identity", "connect"},
    "operations": {"identity"},
}


def _imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
    return found


def test_modules_only_use_each_others_api() -> None:
    problems = []
    for path in SOURCE.rglob("*.py"):
        parts = path.relative_to(SOURCE).parts
        for name in _imports(path):
            if not name.startswith("wanger_platform.modules."):
                continue
            target, inner = name.split(".")[2], name.split(".")[3]
            if parts[0] == "core":
                problems.append(f"{path.name}: core must not know {name}")
            elif (
                parts[0] == "modules"
                and target != parts[1]
                and (inner != "api" or target not in MAY_IMPORT[parts[1]])
            ):
                problems.append(f"{parts[1]}/{path.name}: {name}")
    assert problems == []


def test_no_foreign_key_crosses_a_schema() -> None:
    for table in Base.metadata.tables.values():
        assert table.schema in SCHEMAS
        for key in table.foreign_keys:
            assert key.column.table.schema == table.schema, f"{table} -> {key.column}"


def test_every_module_with_user_data_joins_the_lifecycle() -> None:
    from wanger_platform.core import lifecycle

    # "core" holds staff notes about users: identity erases them, and an export must not show them.
    owners = {
        t.schema for t in Base.metadata.tables.values() if {"user_id", "owner_id"} & set(t.columns.keys())
    } - {"core"}
    assert owners <= set(lifecycle._erasers) and owners <= set(lifecycle._exporters)


def test_the_models_match_the_migrations(_schema: None) -> None:
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(SOURCE / "migrations"))
    command.check(config)


@pytest.mark.parametrize(
    "change",
    [
        {"secret_key": "short"},
        {"secret_key": "development-only-secret-not-for-production"},
        {"jwt_private_key": ""},
        {"public_url": "http://id.example.com"},
        {"cors_origins": "*"},
        {"allow_private_targets": True},
    ],
)
def test_unsafe_production_settings_are_refused(change: dict[str, Any]) -> None:
    good = {
        "environment": "production",
        "secret_key": "x" * 40,
        "jwt_private_key": "pem",
        "public_url": "https://id.example.com",
        "allow_private_targets": False,
    }
    Settings(**good)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Settings(**{**good, **change})  # type: ignore[arg-type]


def test_secrets_never_reach_the_logs() -> None:
    from wanger_platform.core.security import new_token

    samples = [
        f"wk_live_0123456789_{new_token()}",
        new_token("wrt_"),
        "123456789:AAH" + "x" * 32,
        "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln",
        'password="hunter2hunter2"',
    ]
    for sample in samples:
        record = std_logging.LogRecord("x", 20, "", 0, "failed with %s", (sample,), None)
        line = json.loads(logging.JsonFormatter().format(record))["message"]
        assert "[redacted]" in line and sample not in line


def test_encryption_survives_key_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import SecretStr

    from wanger_platform.core.config import get_settings

    settings = get_settings()
    old = security.encrypt("webhook secret")
    monkeypatch.setattr(settings, "previous_secret_keys", [settings.secret_key.get_secret_value()])
    monkeypatch.setattr(settings, "secret_key", SecretStr("a new root secret of enough length"))
    security._fernet.cache_clear() if hasattr(security._fernet, "cache_clear") else None
    assert security.decrypt(old) == "webhook secret"
    assert security.decrypt(security.encrypt("new")) == "new"
    monkeypatch.undo()
    security._fernet.cache_clear() if hasattr(security._fernet, "cache_clear") else None


def test_ids_are_unique_and_sorted() -> None:
    ids = [uuid7() for _ in range(10_000)]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


def test_rate_limiter() -> None:
    limiter = MemoryLimiter(max_keys=3)
    assert [limiter.hit("a", 2, 3600)[0] >= 0 for _ in range(3)] == [True, True, False]
    assert limiter.hit("b", 2, 3600)[0] == 1
    for key in "cdef":
        limiter.hit(key, 2, 3600)
    assert len(limiter._data) == 3, "memory is bounded"


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("2606:4700::1", True),
        ("10.0.0.1", False),
        ("100.64.0.1", False),
        ("169.254.169.254", False),
        ("0.0.0.0", False),
        ("::ffff:127.0.0.1", False),
        ("fd00::1", False),
        ("64:ff9b::7f00:1", False),
        ("224.0.0.1", False),
    ],
)
def test_public_addresses(address: str, public: bool) -> None:
    assert outbound.is_public(address) is public


# --- jobs -------------------------------------------------------------------------------------------------------


@pytest.fixture
def job_log(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []

    async def record(session: AsyncSession, payload: dict[str, Any]) -> None:
        calls.append(payload)
        await asyncio.sleep(0.02)
        if payload.get("fail"):
            raise RuntimeError("password=topsecret123")

    monkeypatch.setitem(jobs._handlers, "test.job", record)
    monkeypatch.setattr(jobs, "_schedules", {})
    return calls


async def _enqueue(payload: dict[str, Any], commit: bool = True, **options: Any) -> None:
    async with session_scope() as session:
        await jobs.enqueue(session, "test.job", payload, **options)
        if commit:
            await session.commit()


async def test_jobs_follow_the_transaction(world: World, job_log: list[Any]) -> None:
    await _enqueue({"n": 1}, commit=False)
    await _enqueue({"n": 2}, dedupe_key="k")
    await _enqueue({"n": 3}, dedupe_key="k")
    await _enqueue({"n": 4}, run_at=now() + timedelta(hours=1))
    await world.work()
    assert job_log == [{"n": 2}]
    await world.later(hours=2)
    assert job_log == [{"n": 2}, {"n": 4}]


async def test_parallel_workers_share_the_queue(world: World, job_log: list[Any]) -> None:
    for n in range(30):
        await _enqueue({"n": n})
    await asyncio.gather(*(jobs.run_due(10) for _ in range(4)))
    await world.work()
    assert sorted(c["n"] for c in job_log) == list(range(30)), "each exactly once"


async def test_failing_jobs_back_off_and_die(world: World, job_log: list[Any]) -> None:
    await _enqueue({"fail": True}, max_attempts=2)
    await world.work()
    assert len(job_log) == 1, "not retried at once"
    await world.later(hours=1)
    status, error = (await world.sql("SELECT status, last_error FROM core.jobs"))[0]
    assert (len(job_log), status) == (2, "dead") and "topsecret123" not in error


async def test_jobs_of_a_crashed_worker_run_again(world: World, job_log: list[Any]) -> None:
    await _enqueue({"n": 1})
    await world.sql(
        "UPDATE core.jobs SET status = 'running', attempts = 1, run_at = now() + interval '5 min'"
    )
    await world.work()
    assert job_log == []
    await world.sql("UPDATE core.jobs SET run_at = now() - interval '1 second'")
    await world.work()
    assert job_log == [{"n": 1}]


async def test_the_worker_wakes_on_commit_and_stops(world: World, job_log: list[Any]) -> None:
    stop = asyncio.Event()
    worker = asyncio.create_task(jobs.worker_loop(600, stop))
    await asyncio.sleep(0.2)
    async with session_scope() as session:
        await jobs.enqueue(session, "test.job", {"n": 1})
        await asyncio.sleep(0.3)  # a slow transaction
        await session.commit()
    await asyncio.sleep(0.3)
    assert job_log == [{"n": 1}]
    stop.set()
    jobs.wake()
    await asyncio.wait_for(worker, 2)


# --- HTTP -------------------------------------------------------------------------------------------------------


async def test_every_operation_needs_credentials_unless_listed(world: World, app: FastAPI) -> None:
    public = {
        "GET /.well-known/openid-configuration",
        "GET /.well-known/jwks.json",
        "POST /oauth/token",
        "POST /oauth/revoke",
        "POST /oauth/introspect",
        "GET /v1/plans",
        "GET /v1/products",
        "GET /v1/support/categories",
        "GET /v1/push/public-key",
        "GET /v1/status",
        "GET /v1/developer/platform",
        "GET /healthz",
        "GET /readyz",
        "POST /v1/payments/{provider}/events",
        "POST /v1/mail/{provider}/events",
    }
    unprotected = set()
    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            if not operation.get("security"):
                unprotected.add(f"{method.upper()} {path}")
                continue
            url = path
            for parameter in operation.get("parameters", []):
                if parameter["in"] == "path":
                    url = url.replace(f"{{{parameter['name']}}}", "0" * 32)
            response = await world.http.request(method, url)
            assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
            ratelimit.limiter.clear()
    assert unprotected == public


async def test_admin_operations_refuse_ordinary_users(world: World, app: FastAPI) -> None:
    person = await world.person()
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/v1/admin"):
            continue
        for method, operation in operations.items():
            url = path
            for parameter in operation.get("parameters", []):
                if parameter["in"] == "path":
                    url = url.replace(f"{{{parameter['name']}}}", "0" * 32)
            response = await world.http.request(
                method, url, headers={"Authorization": f"Bearer {person.token}"}
            )
            assert response.status_code == 403, f"{method} {path} -> {response.status_code}"
            ratelimit.limiter.clear()


async def test_errors_headers_and_request_ids(world: World) -> None:
    response = await world.http.get("/v1/me", headers={"X-Request-ID": "trace-12345"})
    assert response.json()["error"]["request_id"] == "trace-12345" == response.headers["x-request-id"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    odd = await world.http.get("/v1/me", headers={"X-Request-ID": "a\tb<script>"})
    assert "<" not in odd.headers["x-request-id"]
    missing = await world.http.get("/nothing-here")
    assert missing.status_code == 404 and code_of(missing) == "not_found"
    big = await world.http.post("/oauth/token", content=b"x" * (1024 * 1024 + 1))
    assert code_of(big) == "payload_too_large"
    person = await world.person()
    bad = await world.http.patch(
        "/v1/me", headers={"Authorization": f"Bearer {person.token}"}, json={"locale": "SECRET-INPUT"}
    )
    assert code_of(bad) == "validation_error" and "SECRET-INPUT" not in bad.text


async def test_cors_only_for_known_origins(world: World) -> None:
    ask = {"Access-Control-Request-Method": "GET"}
    good = await world.http.options("/v1/me", headers={**ask, "Origin": "http://dashboard.test"})
    bad = await world.http.options("/v1/me", headers={**ask, "Origin": "https://evil.test"})
    assert good.headers["access-control-allow-origin"] == "http://dashboard.test"
    assert "access-control-allow-origin" not in bad.headers
    assert "access-control-allow-credentials" not in good.headers


async def test_rate_limits_answer_with_retry_after(world: World) -> None:
    responses = [await world.http.get("/v1/me", headers={"Authorization": "Bearer nope"}) for _ in range(31)]
    assert responses[-1].status_code == 429 and int(responses[-1].headers["retry-after"]) > 0


async def test_tick_needs_its_secret(world: World) -> None:
    assert (await world.http.post("/internal/tick")).status_code == 404
    headers = {"Authorization": "Bearer tick-secret-for-tests"}
    assert "jobs" in (await world.http.post("/internal/tick", headers=headers)).json()


async def test_forwarded_addresses_need_a_trusted_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.requests import Request

    from wanger_platform.core.config import get_settings
    from wanger_platform.core.http import client_ip

    def request(chain: str) -> Request:
        return Request(
            {"type": "http", "headers": [(b"x-forwarded-for", chain.encode())], "client": ("10.0.0.9", 1)}
        )

    assert client_ip(request("1.2.3.4")) == "10.0.0.9"
    monkeypatch.setattr(get_settings(), "trusted_proxy_hops", 1)
    assert client_ip(request("6.6.6.6, 1.2.3.4")) == "1.2.3.4", "the client cannot choose its address"
    monkeypatch.setattr(get_settings(), "client_ip_header", "X-Forwarded-For")
    assert client_ip(request("5.5.5.5")) == "5.5.5.5"
    assert client_ip(request("nonsense")) == "10.0.0.9"


def test_the_published_contract_is_current() -> None:
    from wanger_platform.cli import openapi

    contract = Path(__file__).parents[2] / "contracts" / "openapi.json"
    assert contract.read_text() == openapi(), "run `make contract`"
