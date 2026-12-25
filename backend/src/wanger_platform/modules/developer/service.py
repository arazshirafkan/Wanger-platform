from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import lifecycle
from wanger_platform.core.errors import conflict, forbidden, not_found
from wanger_platform.core.scopes import THIRD_PARTY_USER_SCOPES
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.developer.models import Application, DeveloperAccount
from wanger_platform.modules.identity import api as identity

MAX_APPLICATIONS = 5
MAX_KEYS = 5


async def account(session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> DeveloperAccount:
    query = select(DeveloperAccount).where(DeveloperAccount.user_id == user_id)
    found = await session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise forbidden("Create a developer account first", "no_developer_account")
    if found.status != "active":
        raise forbidden("This developer account is suspended", "developer_suspended")
    return found


async def application(session: AsyncSession, user_id: uuid.UUID, application_id: uuid.UUID) -> Application:
    await account(session, user_id)
    found = await session.get(Application, application_id)
    if found is None or found.owner_id != user_id:
        raise not_found("Application")
    return found


async def create(
    session: AsyncSession, user_id: uuid.UUID, *, kind: str, redirect_uris: list[str], **fields: Any
) -> tuple[Application, str | None]:
    """A new application starts in the sandbox: only its owner can sign in, and it only gets test keys."""
    await account(session, user_id, lock=True)
    count = await session.scalar(
        select(func.count()).select_from(Application).where(Application.owner_id == user_id)
    )
    if (count or 0) >= MAX_APPLICATIONS:
        raise conflict("too_many_applications", f"A developer can have {MAX_APPLICATIONS} applications")
    slug = f"dev-{uuid.uuid4().hex[:16]}"
    await connect.create_external_product(session, slug, fields["name"])
    client, secret = await identity.create_client(
        session,
        product=slug,
        name=fields["name"],
        kind=kind,
        redirect_uris=redirect_uris,
        post_logout_redirect_uris=[],
        scopes=sorted(THIRD_PARTY_USER_SCOPES),
        first_party=False,
        restricted_to=user_id,
    )
    app = Application(owner_id=user_id, product_slug=slug, client_id=client.id, **fields)
    session.add(app)
    await session.flush()
    return app, secret


async def approve(session: AsyncSession, app: Application) -> None:
    app.status, app.review_note = "live", None
    await connect.set_product(session, app.product_slug, status="active")
    await identity.update_client(session, app.product_slug, app.client_id, status="active", unrestrict=True)


async def suspend(session: AsyncSession, app: Application, note: str) -> None:
    app.status, app.review_note = "suspended", note
    await _switch_off(session, app)


async def _switch_off(session: AsyncSession, app: Application) -> None:
    # A retired product's API keys and a disabled client's tokens stop working at once.
    await connect.set_product(session, app.product_slug, status="retired")
    await identity.update_client(session, app.product_slug, app.client_id, status="disabled")


async def remove(session: AsyncSession, app: Application) -> None:
    await _switch_off(session, app)
    await session.delete(app)


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    for app in (await session.scalars(select(Application).where(Application.owner_id == user_id))).all():
        await remove(session, app)
    await session.flush()
    await session.execute(delete(DeveloperAccount).where(DeveloperAccount.user_id == user_id))


async def _export(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any] | None:
    found = await session.get(DeveloperAccount, user_id)
    if found is None:
        return None
    apps = await session.scalars(select(Application).where(Application.owner_id == user_id))
    return {
        "name": found.name,
        "website": found.website,
        "applications": [{"name": a.name, "status": a.status, "created_at": a.created_at} for a in apps],
    }


lifecycle.register("developer", erase=_erase, export=_export)
