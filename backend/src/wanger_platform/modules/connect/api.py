"""What other modules may use from connect."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.errors import conflict
from wanger_platform.modules.connect import service
from wanger_platform.modules.connect.models import ApiKey, ApiUsage, Product

get_product = service.get_product
publish = service.publish
create_key = service.create_key
rotate_key = service.rotate_key
product_key = service.product_key


async def is_sensitive(session: AsyncSession, slug: str) -> bool:
    return (await service.get_product(session, slug)).sensitive


async def create_external_product(session: AsyncSession, slug: str, name: str) -> Product:
    if await session.get(Product, slug) is not None:
        raise conflict("product_exists", "This product already exists")
    product = Product(slug=slug, name_fa=name, name_en=name, external=True)
    session.add(product)
    await session.flush()
    return product


async def set_product(
    session: AsyncSession, slug: str, *, status: str | None = None, name: str | None = None
) -> None:
    product = await service.get_product(session, slug)
    if status is not None:
        product.status = status
    if name is not None:
        product.name_fa = product.name_en = name


async def keys_of(session: AsyncSession, product: str) -> list[ApiKey]:
    query = select(ApiKey).where(ApiKey.product_slug == product).order_by(ApiKey.id.desc())
    return list((await session.scalars(query)).all())


async def usage_of(session: AsyncSession, product: str, days: int) -> list[dict[str, Any]]:
    query = (
        select(ApiUsage)
        .where(ApiUsage.product_slug == product)
        .order_by(ApiUsage.day.desc())
        .limit(days * 20)
    )
    return [
        {
            "day": u.day,
            "credential": u.credential,
            "requests": u.requests,
            "errors": u.errors,
            "limited": u.limited,
        }
        for u in await session.scalars(query)
    ]


__all__ = [
    "create_external_product",
    "create_key",
    "get_product",
    "is_sensitive",
    "keys_of",
    "product_key",
    "publish",
    "rotate_key",
    "set_product",
    "usage_of",
]
