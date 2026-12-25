"""What other modules may use from identity. Nothing else of this package may be imported from outside."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.errors import not_found
from wanger_platform.core.ids import uuid7
from wanger_platform.core.security import hash_token, new_token
from wanger_platform.modules.identity import oauth, service
from wanger_platform.modules.identity.models import Identity, Membership, OAuthClient, User


@dataclass(frozen=True)
class Contact:
    user_id: uuid.UUID
    display_name: str
    locale: str
    email: str | None  # only when verified
    telegram_id: str | None


async def contact(session: AsyncSession, user_id: uuid.UUID) -> Contact | None:
    user = await session.get(User, user_id)
    if user is None or user.status != "active":
        return None
    telegram = await session.scalar(
        select(Identity.external_id).where(Identity.user_id == user_id, Identity.provider == "telegram")
    )
    email = user.email if user.email_verified_at else None
    return Contact(user.id, user.display_name, user.locale, email, telegram)


async def staff_contacts(session: AsyncSession, roles: tuple[str, ...], product: str | None) -> list[Contact]:
    people = await service.staff_with(session, roles, product)
    found = [await contact(session, person.id) for person in people]
    return [person for person in found if person is not None]


async def names(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    rows = await session.execute(select(User.id, User.display_name, User.email).where(User.id.in_(user_ids)))
    return {row.id: row.display_name or row.email or str(row.id) for row in rows}


async def require_member(session: AsyncSession, user_id: uuid.UUID, product: str) -> None:
    """Raises 404 unless the user belongs to the product. Call this before a service touches a user's data."""
    await service.member(session, user_id, product)


async def user_exists(session: AsyncSession, user_id: uuid.UUID) -> bool:
    return await session.get(User, user_id) is not None


async def products_of(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    rows = await session.scalars(
        select(Membership.product_slug)
        .where(Membership.user_id == user_id, Membership.blocked.is_(False))
        .order_by(Membership.product_slug)
    )
    return list(rows)


async def consented(session: AsyncSession, user_id: uuid.UUID, purpose: str) -> bool:
    return (await service.consents(session, user_id))[purpose]


async def create_client(
    session: AsyncSession,
    *,
    product: str,
    name: str,
    kind: str,
    redirect_uris: list[str],
    post_logout_redirect_uris: list[str],
    scopes: list[str],
    first_party: bool,
    restricted_to: uuid.UUID | None = None,
    client_id: str | None = None,
) -> tuple[OAuthClient, str | None]:
    secret = new_token("wcs_") if kind == "confidential" else None
    client = OAuthClient(
        id=client_id or f"wci_{uuid7().hex}",
        product_slug=product,
        name=name,
        kind=kind,
        secret_hash=hash_token(secret) if secret else None,
        redirect_uris=[oauth.check_redirect_uri(u) for u in redirect_uris],
        post_logout_redirect_uris=[oauth.check_redirect_uri(u) for u in post_logout_redirect_uris],
        scopes=scopes,
        first_party=first_party,
        restricted_to=restricted_to,
    )
    session.add(client)
    await session.flush()
    return client, secret


async def clients_of(session: AsyncSession, product: str) -> list[OAuthClient]:
    query = select(OAuthClient).where(OAuthClient.product_slug == product).order_by(OAuthClient.created_at)
    return list((await session.scalars(query)).all())


async def _client(session: AsyncSession, product: str, client_id: str) -> OAuthClient:
    client = await session.get(OAuthClient, client_id)
    if client is None or client.product_slug != product:
        raise not_found("Client")
    return client


async def update_client(
    session: AsyncSession,
    product: str,
    client_id: str,
    *,
    redirect_uris: list[str] | None = None,
    post_logout_redirect_uris: list[str] | None = None,
    scopes: list[str] | None = None,
    status: str | None = None,
    unrestrict: bool = False,
) -> OAuthClient:
    client = await _client(session, product, client_id)
    if redirect_uris is not None:
        client.redirect_uris = [oauth.check_redirect_uri(u) for u in redirect_uris]
    if post_logout_redirect_uris is not None:
        client.post_logout_redirect_uris = [oauth.check_redirect_uri(u) for u in post_logout_redirect_uris]
    if scopes is not None:
        client.scopes = scopes
    if status is not None:
        client.status = status
    if unrestrict:
        client.restricted_to = None
    return client


async def rotate_client_secret(session: AsyncSession, product: str, client_id: str) -> str:
    client = await _client(session, product, client_id)
    if client.kind != "confidential":
        raise not_found("Client secret")
    secret = new_token("wcs_")
    client.secret_hash = hash_token(secret)
    return secret
