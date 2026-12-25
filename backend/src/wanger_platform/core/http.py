"""Request context, security headers and small HTTP helpers."""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import re
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import error_response
from wanger_platform.core.ids import uuid7

log = logging.getLogger("wanger.request")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
MAX_BODY = 1024 * 1024
MAX_UPLOAD = 3 * 1024 * 1024

# The interactive API reference loads Swagger UI from a CDN; every other page is locked down.
CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self' data:; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
DOCS_CSP = (
    "default-src 'none'; script-src https://cdn.jsdelivr.net 'unsafe-inline'; "
    "style-src https://cdn.jsdelivr.net 'unsafe-inline'; img-src https://fastapi.tiangolo.com data:; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def client_ip(request: Request) -> str:
    """The address the outermost trusted proxy saw. Entries further left are chosen by the client."""
    settings = get_settings()
    hops = settings.trusted_proxy_hops
    if settings.client_ip_header:
        with contextlib.suppress(ValueError):
            return str(ipaddress.ip_address(request.headers.get(settings.client_ip_header, "").strip()))
    if hops > 0:
        chain = [
            part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()
        ]
        if len(chain) >= hops:
            candidate = chain[-hops]
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
    return request.client.host if request.client else "unknown"


def ip_prefix(address: str) -> str:
    """Enough to recognise a network, not enough to identify a household: /24 for IPv4, /48 for IPv6."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return ""
    return str(ipaddress.ip_network(f"{ip}/{24 if ip.version == 4 else 48}", strict=False))


def _finish(request: Request, response: Response) -> None:
    headers = response.headers
    headers["X-Request-ID"] = request.state.request_id
    headers.setdefault("X-Content-Type-Options", "nosniff")
    # Not "no-referrer": with it browsers send "Origin: null" with our own forms, and the form check refuses that.
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    headers.setdefault("Content-Security-Policy", DOCS_CSP if request.url.path == "/docs" else CSP)
    headers.setdefault("Cache-Control", "no-store")
    if get_settings().is_deployed:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    rate = getattr(request.state, "rate", None)
    if rate:
        headers["X-RateLimit-Limit"], headers["X-RateLimit-Remaining"] = str(rate[0]), str(rate[1])


def install(app: FastAPI, on_complete: Callable[[Request, int], None] | None = None) -> None:
    @app.middleware("http")
    async def context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        supplied = request.headers.get("x-request-id", "")
        request.state.request_id = supplied if _REQUEST_ID.fullmatch(supplied) else uuid7().hex
        request.state.client_ip = client_ip(request)
        started = time.perf_counter()
        # Only uploads may be large. Requests without a declared length are refused, not buffered.
        limit = MAX_UPLOAD if request.url.path.endswith("/attachments") else MAX_BODY
        length = request.headers.get("content-length")
        if length is None and "chunked" in request.headers.get("transfer-encoding", "").lower():
            response: Response = error_response(request, 411, "length_required", "Content-Length is required")
        elif length is not None and (not length.isdigit() or int(length) > limit):
            response = error_response(request, 413, "payload_too_large", "The request body is too large")
        else:
            response = await call_next(request)
        _finish(request, response)
        log.info(
            "request method=%s path=%s status=%d ms=%.1f request_id=%s",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
            request.state.request_id,
        )
        if on_complete is not None:
            on_complete(request, response.status_code)
        return response
