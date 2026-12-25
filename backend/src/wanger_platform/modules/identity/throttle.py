"""Brute-force protection for credentials.

Three counters: this address against this account (tight), this account from anywhere (loose, so that a stranger
cannot easily lock the owner out) and this address against all accounts (credential stuffing).
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.clock import now
from wanger_platform.core.errors import AppError
from wanger_platform.core.security import keyed_hash
from wanger_platform.modules.identity.models import LoginThrottle

WINDOW = timedelta(minutes=15)


def _limits(account: str, ip: str) -> dict[str, int]:
    return {
        keyed_hash("throttle", f"pair:{account}:{ip}"): 5,
        keyed_hash("throttle", f"account:{account}"): 50,
        keyed_hash("throttle", f"ip:{ip}"): 60,
    }


async def check(session: AsyncSession, account: str, ip: str) -> None:
    limits = _limits(account, ip)
    rows = await session.scalars(
        select(LoginThrottle).where(LoginThrottle.key.in_(limits), LoginThrottle.window_ends_at > now())
    )
    for row in rows:
        if row.failures >= limits[row.key]:
            seconds = max(1, int((row.window_ends_at - now()).total_seconds()))
            raise AppError(
                429,
                "too_many_attempts",
                "Too many failed attempts, try again later",
                headers={"Retry-After": str(seconds)},
            )


async def fail(session: AsyncSession, account: str, ip: str) -> None:
    moment = now()
    # Sorted: concurrent failures take the row locks in the same order.
    for key in sorted(_limits(account, ip)):
        statement = insert(LoginThrottle).values(key=key, failures=1, window_ends_at=moment + WINDOW)
        expired = LoginThrottle.window_ends_at <= moment
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=["key"],
                set_={
                    "failures": case((expired, 1), else_=LoginThrottle.failures + 1),
                    "window_ends_at": case((expired, moment + WINDOW), else_=LoginThrottle.window_ends_at),
                },
            )
        )


async def succeed(session: AsyncSession, account: str, ip: str) -> None:
    pair = keyed_hash("throttle", f"pair:{account}:{ip}")
    await session.execute(delete(LoginThrottle).where(LoginThrottle.key == pair))
