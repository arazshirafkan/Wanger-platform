"""Feature flags and settings of the products."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import lifecycle
from wanger_platform.modules.config.models import EVERY_PRODUCT, Flag, FlagUser, Setting


def in_share(key: str, user_id: uuid.UUID, percentage: int) -> bool:
    """Stable per person and different per flag, so not always the same people try new things first."""
    bucket = int(hashlib.sha256(f"{key}:{user_id}".encode()).hexdigest()[:8], 16) % 100
    return bucket < percentage


async def evaluate(
    session: AsyncSession, product: str, user_id: uuid.UUID | None, *, public_only: bool = False
) -> dict[str, dict[str, Any]]:
    """A product's own value wins over the one for every product."""
    where = (EVERY_PRODUCT, product)
    flags = {
        flag.key: flag
        # "*" sorts before every slug, so the product's own row overwrites it.
        for flag in sorted(
            await session.scalars(select(Flag).where(Flag.product_slug.in_(where))),
            key=lambda f: f.product_slug,
        )
    }
    settings = {
        setting.key: setting
        for setting in sorted(
            await session.scalars(select(Setting).where(Setting.product_slug.in_(where))),
            key=lambda s: s.product_slug,
        )
    }
    chosen: dict[tuple[str, str], bool] = {}
    if user_id is not None:
        rows = await session.scalars(
            select(FlagUser).where(FlagUser.user_id == user_id, FlagUser.product_slug.in_(where))
        )
        chosen = {(row.product_slug, row.key): row.enabled for row in rows}

    def on(flag: Flag) -> bool:
        if not flag.enabled:
            return False
        exception = chosen.get((flag.product_slug, flag.key))
        if exception is not None:
            return exception
        if user_id is None:
            return flag.percentage == 100
        return in_share(flag.key, user_id, flag.percentage)

    return {
        "flags": {key: on(flag) for key, flag in flags.items() if flag.public or not public_only},
        "settings": {key: s.value for key, s in settings.items() if s.public or not public_only},
    }


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(FlagUser).where(FlagUser.user_id == user_id))


async def _export(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = await session.scalars(select(FlagUser).where(FlagUser.user_id == user_id))
    return [{"product": r.product_slug, "flag": r.key, "enabled": r.enabled} for r in rows]


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    kept = select(FlagUser.product_slug, FlagUser.key).where(FlagUser.user_id == target)
    taken = {tuple(row) for row in await session.execute(kept)}
    for row in (await session.scalars(select(FlagUser).where(FlagUser.user_id == source))).all():
        if (row.product_slug, row.key) in taken:
            await session.delete(row)
        else:
            await session.execute(
                update(FlagUser)
                .where(
                    FlagUser.product_slug == row.product_slug,
                    FlagUser.key == row.key,
                    FlagUser.user_id == source,
                )
                .values(user_id=target)
                .execution_options(synchronize_session=False)
            )


lifecycle.register("config", erase=_erase, export=_export, merge=_merge)
