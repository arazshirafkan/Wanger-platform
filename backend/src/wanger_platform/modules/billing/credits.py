"""The credit ledger. Every change of a balance in the ecosystem goes through this file."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs
from wanger_platform.core.clock import now
from wanger_platform.core.errors import AppError, conflict, invalid, not_found
from wanger_platform.modules.billing import plans
from wanger_platform.modules.billing.models import CreditAccount, CreditLot, CreditTransaction

PLATFORM = "platform"


async def _lock(session: AsyncSession, user_id: uuid.UUID) -> CreditAccount:
    await session.execute(insert(CreditAccount).values(user_id=user_id).on_conflict_do_nothing())
    account = await session.scalar(
        select(CreditAccount)
        .where(CreditAccount.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if account is None:  # pragma: no cover - inserted above
        raise RuntimeError("credit account vanished")
    return account


async def _replayed(session: AsyncSession, source: str, key: str) -> CreditTransaction | None:
    transaction: CreditTransaction | None = await session.scalar(
        select(CreditTransaction).where(
            CreditTransaction.source == source, CreditTransaction.idempotency_key == key
        )
    )
    return transaction


def _same_request(old: CreditTransaction, user_id: uuid.UUID, kind: str, amount: int) -> CreditTransaction:
    if (old.user_id, old.kind, old.amount) != (user_id, kind, amount):
        raise conflict("idempotency_key_reused", "This idempotency key was used for a different request")
    return old


async def _write(
    session: AsyncSession,
    account: CreditAccount,
    *,
    kind: str,
    amount: int,
    source: str,
    key: str,
    feature: str | None = None,
    related_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> CreditTransaction:
    account.balance += amount
    transaction = CreditTransaction(
        user_id=account.user_id,
        kind=kind,
        amount=amount,
        balance_after=account.balance,
        source=source,
        idempotency_key=key,
        feature=feature,
        related_id=related_id,
        details=details or {},
    )
    session.add(transaction)
    await session.flush()
    return transaction


async def _refresh(session: AsyncSession, account: CreditAccount) -> None:
    """Expire old lots and allocate this month's credits. Done on access, so idle accounts cost nothing."""
    moment = now()
    expired = await session.scalars(
        select(CreditLot).where(
            CreditLot.user_id == account.user_id, CreditLot.remaining > 0, CreditLot.expires_at <= moment
        )
    )
    for lot in expired.all():
        amount, lot.remaining = lot.remaining, 0
        await _write(session, account, kind="expiry", amount=-amount, source=PLATFORM, key=f"expiry:{lot.id}")
    plan, _ = await plans.current(session, account.user_id)
    if plan.monthly_credits > 0:
        key = f"allocation:{account.user_id}:{plan.code}:{moment:%Y-%m}"
        if await _replayed(session, PLATFORM, key) is None:
            await _grant(
                session,
                account,
                kind="allocation",
                amount=plan.monthly_credits,
                key=key,
                expires_at=plans.month_end(moment),
            )


async def _grant(
    session: AsyncSession,
    account: CreditAccount,
    *,
    kind: str,
    amount: int,
    key: str,
    expires_at: datetime | None,
    source: str = PLATFORM,
    related_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> CreditTransaction:
    session.add(
        CreditLot(user_id=account.user_id, kind=kind, granted=amount, remaining=amount, expires_at=expires_at)
    )
    return await _write(
        session,
        account,
        kind=kind,
        amount=amount,
        source=source,
        key=key,
        related_id=related_id,
        details=details,
    )


async def _take(session: AsyncSession, account: CreditAccount, amount: int) -> list[list[Any]]:
    """Spend lots, earliest expiry first. Returns [[amount, expiry], …] so a refund can restore them."""
    if account.balance < amount:
        raise AppError(
            402,
            "insufficient_credits",
            "Not enough credits",
            details={"balance": account.balance, "required": amount},
        )
    lots = await session.scalars(
        select(CreditLot)
        .where(CreditLot.user_id == account.user_id, CreditLot.remaining > 0)
        .order_by(CreditLot.expires_at.asc().nulls_last(), CreditLot.id)
    )
    taken: list[list[Any]] = []
    left = amount
    for lot in lots.all():
        part = min(lot.remaining, left)
        lot.remaining -= part
        left -= part
        taken.append([part, lot.expires_at.isoformat() if lot.expires_at else None])
        if left == 0:
            return taken
    raise RuntimeError(f"credit lots do not add up to the balance of {account.user_id}")


async def balance(session: AsyncSession, user_id: uuid.UUID) -> int:
    account = await _lock(session, user_id)
    await _refresh(session, account)
    return account.balance


async def consume(
    session: AsyncSession, user_id: uuid.UUID, amount: int, *, product: str, key: str, feature: str
) -> CreditTransaction:
    account = await _lock(session, user_id)
    if old := await _replayed(session, product, key):
        return _same_request(old, user_id, "consumption", -amount)
    await _refresh(session, account)
    taken = await _take(session, account, amount)
    transaction = await _write(
        session,
        account,
        kind="consumption",
        amount=-amount,
        source=product,
        key=key,
        feature=feature,
        details={"lots": taken},
    )
    plan, _ = await plans.current(session, user_id)
    threshold = plan.monthly_credits // 10
    if threshold and account.balance < threshold <= account.balance + amount:
        await jobs.enqueue(
            session,
            "notifications.platform_event",
            {"user_id": str(user_id), "event": "billing.credits_low", "values": {"balance": account.balance}},
        )
    return transaction


async def refund(
    session: AsyncSession, transaction_id: uuid.UUID, amount: int | None, *, product: str, key: str
) -> CreditTransaction:
    """Give back (part of) one consumption of the same product, never more than was consumed."""
    original = await session.get(CreditTransaction, transaction_id)
    if original is None or original.source != product or original.kind != "consumption":
        raise not_found("Transaction")
    account = await _lock(session, original.user_id)
    refunded = (
        await session.scalar(
            select(func.coalesce(func.sum(CreditTransaction.amount), 0)).where(
                CreditTransaction.related_id == original.id, CreditTransaction.kind == "refund"
            )
        )
        or 0
    )
    if old := await _replayed(session, product, key):
        same = old.related_id == original.id and (amount is None or old.amount == amount)
        if old.kind != "refund" or not same:
            raise conflict("idempotency_key_reused", "This idempotency key was used for a different request")
        return old
    open_amount = -original.amount - int(refunded)
    amount = open_amount if amount is None else amount
    if amount <= 0 or amount > open_amount:
        raise invalid(
            "refund_too_large", "The refund exceeds what is left of this consumption", left=open_amount
        )
    # Credits come back with their old expiry, but usable for at least a week.
    earliest = now() + timedelta(days=7)
    expiries = [datetime.fromisoformat(e) if e else None for _, e in original.details["lots"]]
    expires_at = None if None in expiries else max(earliest, *[e for e in expiries if e])
    return await _grant(
        session,
        account,
        kind="refund",
        amount=amount,
        key=key,
        source=product,
        expires_at=expires_at,
        related_id=original.id,
    )


async def grant(
    session: AsyncSession,
    user_id: uuid.UUID,
    amount: int,
    *,
    kind: str,
    key: str,
    expires_at: datetime | None,
    details: dict[str, Any],
) -> CreditTransaction:
    """Positive or negative changes made by administrators and promotions."""
    account = await _lock(session, user_id)
    if old := await _replayed(session, PLATFORM, key):
        return _same_request(old, user_id, kind, amount)
    await _refresh(session, account)
    if amount > 0:
        return await _grant(
            session, account, kind=kind, amount=amount, key=key, expires_at=expires_at, details=details
        )
    await _take(session, account, -amount)
    return await _write(session, account, kind=kind, amount=amount, source=PLATFORM, key=key, details=details)


async def transfer(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    """Move credits when two accounts merge. Only credits that a person granted move: monthly allocations and
    promotions stay behind, otherwise merging throw-away accounts would mint credits."""
    accounts = {user_id: await _lock(session, user_id) for user_id in sorted((source, target))}  # fixed order
    lots = await session.scalars(
        select(CreditLot).where(
            CreditLot.user_id == source,
            CreditLot.remaining > 0,
            CreditLot.kind.in_(("adjustment", "transfer")),
            or_(CreditLot.expires_at.is_(None), CreditLot.expires_at > now()),
        )
    )
    for lot in lots.all():
        amount, lot.remaining = lot.remaining, 0
        await _write(
            session,
            accounts[source],
            kind="transfer",
            amount=-amount,
            source=PLATFORM,
            key=f"merge-out:{lot.id}",
        )
        await _grant(
            session,
            accounts[target],
            kind="transfer",
            amount=amount,
            key=f"merge-in:{lot.id}",
            expires_at=lot.expires_at,
        )


async def erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    """The ledger keeps its rows under an id that no longer leads to a person; the balance is written off."""
    account = await _lock(session, user_id)
    if account.balance > 0:
        await _take(session, account, account.balance)
        await _write(
            session, account, kind="expiry", amount=-account.balance, source=PLATFORM, key=f"closed:{user_id}"
        )
    await session.delete(account)
