"""Account lifecycle across modules.

Every module that stores data about a user registers an exporter and an eraser. Deleting an account runs all
erasers in one transaction: either every module forgets the user or none does.

A merge happens when someone who first used a Telegram bot links that Telegram account to an existing Wanger ID.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

Eraser = Callable[[AsyncSession, uuid.UUID], Awaitable[None]]
Exporter = Callable[[AsyncSession, uuid.UUID], Awaitable[Any]]

Merger = Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[None]]

_erasers: dict[str, Eraser] = {}
_exporters: dict[str, Exporter] = {}
_mergers: dict[str, Merger] = {}


def register(module: str, *, erase: Eraser, export: Exporter, merge: Merger | None = None) -> None:
    _erasers[module], _exporters[module] = erase, export
    if merge is not None:
        _mergers[module] = merge


async def erase_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    # Identity goes last: the other erasers may still need to look the user up.
    for name in sorted(_erasers, key=lambda n: (n == "identity", n)):
        await _erasers[name](session, user_id)


async def export_user(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    return {name: await _exporters[name](session, user_id) for name in sorted(_exporters)}


async def merge_users(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    for name in sorted(_mergers):
        await _mergers[name](session, source, target)
