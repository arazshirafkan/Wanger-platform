"""Who is calling. Modules register how a credential becomes a Principal; routers declare what they require."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import ratelimit
from wanger_platform.core.config import get_settings
from wanger_platform.core.db import get_session
from wanger_platform.core.errors import AppError, forbidden
from wanger_platform.core.ids import uuid7
from wanger_platform.core.models import AuditEntry, AuditNote
from wanger_platform.core.scopes import PLATFORM_PRODUCT


@dataclass(frozen=True)
class Principal:
    kind: Literal["user", "service"]
    scopes: frozenset[str]
    product: str
    client_id: str | None = None
    # users
    user_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    auth_time: datetime | None = None
    auth_method: str = ""
    # services
    key_id: uuid.UUID | None = None
    test: bool = False
    # filled in by `staff`
    staff_products: frozenset[str] | None = field(default=None)

    @property
    def uid(self) -> uuid.UUID:
        if self.user_id is None:  # pragma: no cover - guarded by `user()`
            raise RuntimeError("not a user")
        return self.user_id

    @property
    def actor_id(self) -> str:
        return str(self.user_id or self.key_id or self.client_id)

    @property
    def own_products(self) -> str | None:
        """The product a user token may read data of; None for the platform's own client, which shows everything.
        A game's token must not list the notifications or tickets of a health product."""
        return None if self.product == PLATFORM_PRODUCT else self.product

    def may_see(self, product: str | None) -> bool:
        """For staff: a role that is limited to some products only reaches those products."""
        return self.staff_products is None or product in self.staff_products


Resolver = Callable[[AsyncSession, str], Awaitable[Principal | None]]
RoleLookup = Callable[[AsyncSession, Principal, frozenset[str]], Awaitable[Principal]]

_resolvers: list[Resolver] = []
_role_lookup: list[RoleLookup] = []

bearer = HTTPBearer(auto_error=False, description="A Wanger ID access token or a `wk_…` API key")
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def configure(*resolvers: Resolver, role_lookup: RoleLookup) -> None:
    """Called once by main.py, so this file does not need to know the modules behind it."""
    _resolvers[:] = resolvers
    _role_lookup[:] = [role_lookup]


async def current_principal(
    request: Request,
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if credentials is not None:
        for resolver in _resolvers:
            principal = await resolver(session, credentials.credentials)
            if principal is not None:
                settings = get_settings()
                is_service = principal.kind == "service"
                limit = (
                    settings.service_requests_per_minute if is_service else settings.user_requests_per_minute
                )
                if principal.test:
                    limit = 60
                remaining = ratelimit.enforce(f"principal:{principal.actor_id}", limit)
                request.state.principal = principal
                request.state.rate = (limit, remaining)
                return principal
        ratelimit.enforce(f"badauth:{request.state.client_ip}", 30, 300)
    raise AppError(
        401, "unauthenticated", "Valid credentials are required", headers={"WWW-Authenticate": "Bearer"}
    )


PrincipalDep = Annotated[Principal, Depends(current_principal)]


def _need(principal: Principal, kind: str, scope: str) -> None:
    if principal.kind != kind:
        raise forbidden(f"This endpoint needs {kind} credentials", "wrong_credential_kind")
    if scope not in principal.scopes:
        raise AppError(
            403, "missing_scope", f"The credential lacks the scope {scope}", details={"scope": scope}
        )


def user(scope: str) -> Any:
    async def dependency(principal: PrincipalDep) -> Principal:
        _need(principal, "user", scope)
        return principal

    return Depends(dependency)


def service(scope: str) -> Any:
    async def dependency(principal: PrincipalDep) -> Principal:
        _need(principal, "service", scope)
        return principal

    return Depends(dependency)


def staff(*roles: str) -> Any:
    """Roles are read from the database on every call, so revoking one takes effect at once."""

    async def dependency(principal: PrincipalDep, session: SessionDep) -> Principal:
        _need(principal, "user", "admin")
        return await _role_lookup[0](session, principal, frozenset(roles))

    return Depends(dependency)


def audit(
    session: AsyncSession,
    request: Request | None,
    principal: Principal | None,
    action: str,
    target_type: str,
    target_id: object,
    note: str | None = None,
    about: uuid.UUID | None = None,
    **details: Any,
) -> None:
    """`note` is the only place for free text: it is erased with the user it is `about`, the entry never changes."""
    entry_id = uuid7()
    session.add(
        AuditEntry(
            id=entry_id,
            actor_kind=principal.kind if principal else "system",
            actor_id=principal.actor_id if principal else "system",
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details,
            request_id=getattr(request.state, "request_id", None) if request else None,
        )
    )
    if note:
        if about is None and target_type == "user" and isinstance(target_id, uuid.UUID):
            about = target_id
        session.add(AuditNote(audit_id=entry_id, user_id=about, text=note[:500]))
