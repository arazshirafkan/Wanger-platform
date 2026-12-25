"""The application: every module behind one API."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from wanger_platform import __version__
from wanger_platform.core import db, errors, http, jobs, logging, principal, ratelimit
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import ErrorResponse, not_found
from wanger_platform.core.security import same
from wanger_platform.modules.analytics.router import router as analytics
from wanger_platform.modules.billing.router import router as billing
from wanger_platform.modules.config.router import router as config
from wanger_platform.modules.connect import events as webhook_events
from wanger_platform.modules.connect import service as connect
from wanger_platform.modules.connect.router import router as connect_router
from wanger_platform.modules.developer.router import router as developer
from wanger_platform.modules.identity import oauth
from wanger_platform.modules.identity import service as accounts
from wanger_platform.modules.identity.pages import router as identity_pages
from wanger_platform.modules.identity.router import router as identity
from wanger_platform.modules.notifications.router import router as notifications
from wanger_platform.modules.operations import service as operations
from wanger_platform.modules.operations.router import router as operations_router
from wanger_platform.modules.status.router import router as status
from wanger_platform.modules.support.router import router as support

DESCRIPTION = """
Shared services for Wanger products: identity, billing, connect, notifications, support, status, analytics,
configuration and the developer platform.

**Users** authenticate with a Wanger ID access token (OpenID Connect, authorization code with PKCE).
**Services** authenticate with an API key (`wk_…`) or a client-credentials token. A service only ever reaches the
users and data of its own product; anything else looks as if it did not exist.

Lists are paged with `limit` and `cursor`. Errors have the shape `{"error": {"code", "message", "request_id",
"details"}}`; program against `code`. Requests that change credits, usage or messages take an `idempotency_key`
and are safe to repeat.
"""


async def run_worker(stop: asyncio.Event) -> None:
    await jobs.worker_loop(get_settings().worker_idle_seconds, stop)


@jobs.handler("connect.flush_usage", every=timedelta(minutes=get_settings().status_check_minutes))
async def _flush_usage(*_: object) -> None:
    await connect.flush_usage()


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logging.configure(get_settings().log_level)
    stop = asyncio.Event()
    worker = asyncio.create_task(run_worker(stop)) if get_settings().embedded_worker else None
    yield
    stop.set()
    jobs.wake()
    if worker is not None:
        try:
            await asyncio.wait_for(worker, 20)
        except TimeoutError:  # an interrupted job becomes due again when its lease ends
            worker.cancel()
    with contextlib.suppress(Exception):
        await connect.flush_usage()
    await db.dispose()


def _operation_id(route: APIRoute) -> str:
    module = route.endpoint.__module__.split(".")
    return f"{module[-2] if len(module) > 2 else 'core'}_{route.name}"


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Wanger Platform API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        redoc_url=None,
        generate_unique_id_function=_operation_id,
        responses={"4XX": {"model": ErrorResponse, "description": "The request was refused"}},
    )
    errors.install(app)
    http.install(app, connect.count_request)
    # Bearer tokens only: no cookies cross origins, so credentials stay off.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining", "Retry-After"],
        max_age=600,
    )
    principal.configure(connect.resolve, oauth.resolve, role_lookup=accounts.staff_access)
    app.include_router(identity_pages, include_in_schema=False)
    for router in (
        identity,
        billing,
        connect_router,
        notifications,
        support,
        status,
        analytics,
        developer,
        config,
        operations_router,
    ):
        app.include_router(router)

    webhook_events.document(app.webhooks)

    @app.post("/internal/tick", include_in_schema=False)
    async def tick(request: Request) -> dict[str, int]:
        """Lets a free scheduler wake a sleeping instance and run due jobs."""
        ratelimit.enforce(f"tick:{request.state.client_ip}", 10)
        secret = settings.tick_secret.get_secret_value()
        if not secret or not same(request.headers.get("authorization", ""), f"Bearer {secret}"):
            raise not_found("Page")
        total = 0
        for _ in range(5):
            done = await jobs.run_due()
            total += done
            if not done:
                break
        async with db.session_scope() as session:
            return {"jobs": total, "unheard_alerts": await operations.unheard(session)}

    return app
