"""Background work on PostgreSQL.

`enqueue` writes the job in the caller's transaction, so work is scheduled if and only if the change that caused
it is committed. Workers claim rows with SKIP LOCKED and a lease. Delivery is at least once: handlers must be
idempotent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row, delete, event, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.db import session_scope
from wanger_platform.core.ids import uuid7
from wanger_platform.core.logging import redact
from wanger_platform.core.models import Job

log = logging.getLogger("wanger.jobs")

Handler = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
LEASE = timedelta(minutes=5)

_handlers: dict[str, Handler] = {}
_schedules: dict[str, timedelta] = {}
_wake = asyncio.Event()


class RetryLater(Exception):
    """An expected, temporary failure: retry without a stack trace."""


def handler(kind: str, *, every: timedelta | None = None) -> Callable[[Handler], Handler]:
    """Register a job handler. With `every`, the job also runs once per interval, across all workers."""

    def register(function: Handler) -> Handler:
        _handlers[kind] = function
        if every is not None:
            _schedules[kind] = every
        return function

    return register


def _on_commit(_: object) -> None:
    _wake.set()


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 8,
) -> None:
    values = {
        "id": uuid7(),
        "kind": kind,
        "payload": payload or {},
        "run_at": run_at or now(),
        "dedupe_key": dedupe_key,
        "max_attempts": max_attempts,
    }
    await session.execute(insert(Job).values(values).on_conflict_do_nothing(index_elements=["dedupe_key"]))
    # Wake the worker when the job is visible to it, not before.
    if run_at is None and not event.contains(session.sync_session, "after_commit", _on_commit):
        event.listen(session.sync_session, "after_commit", _on_commit)


ALERT_JOB = "operations.alert"


async def alert(
    session: AsyncSession,
    key: str,
    kind: str,
    *,
    product: str | None = None,
    state: str = "open",
    **values: Any,
) -> None:
    """Tell the staff, in the caller's transaction. The operations module decides whom and how (its `catalog`).

    `key` names the problem: while it is open, repeats only raise its counter. `state="closed"` ends it. Values are
    shown to people, so they must not contain secrets or personal data.
    """
    payload = {"key": key[:200], "kind": kind, "product": product, "state": state, "values": values}
    await enqueue(session, ALERT_JOB, payload)


def backoff(attempt: int) -> timedelta:
    """30 s, 1 min, 2 min … capped at 6 h, with jitter so failures do not retry in step."""
    seconds = min(30 * 2 ** (attempt - 1), 6 * 3600)
    return timedelta(seconds=seconds * random.uniform(0.8, 1.2))  # noqa: S311


async def _schedule_periodic(session: AsyncSession) -> None:
    moment = now()
    for kind, every in _schedules.items():
        slot = int(moment.timestamp() // every.total_seconds())
        await enqueue(session, kind, dedupe_key=f"every:{kind}:{slot}", max_attempts=3)


async def run_due(limit: int = 20) -> int:
    """Run the jobs that are due now. Returns how many were attempted."""
    async with session_scope() as session:
        await _schedule_periodic(session)
        due = (
            select(Job.id)
            .where(Job.status.in_(("pending", "running")), Job.run_at <= now())
            .order_by(Job.run_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        claimed = (
            await session.execute(
                update(Job)
                .where(Job.id.in_(due.scalar_subquery()))
                .values(status="running", attempts=Job.attempts + 1, run_at=now() + LEASE)
                .returning(Job.id, Job.kind, Job.payload, Job.attempts, Job.max_attempts)
            )
        ).all()
        await session.commit()

    async def guarded(job: Row[Any]) -> None:
        async with gate:
            await _run(job)

    # A few at a time: one slow webhook must not hold up a password reset.
    gate = asyncio.Semaphore(4)
    await asyncio.gather(*(guarded(job) for job in claimed))
    return len(claimed)


async def _seconds_until_next(limit: float) -> float:
    moment = now()
    ahead = [
        every.total_seconds() - moment.timestamp() % every.total_seconds() for every in _schedules.values()
    ]
    async with session_scope() as session:
        due = await session.scalar(select(func.min(Job.run_at)).where(Job.status.in_(("pending", "running"))))
    if due is not None:
        ahead.append((due - moment).total_seconds())
    return max(0.5, min(limit, *ahead))


async def alert_unusual(
    session: AsyncSession, product: str, what: str, today: int, usual: float, floor: int
) -> None:
    """Tell the staff once a day when a product uses far more than in the week before. A new product has no usual
    day, so the floor alone decides."""
    factor = get_settings().alert_usage_factor
    if factor and today >= max(floor, usual * factor):
        day = now().date().isoformat()
        values = {"what": what, "amount": f"{today:,}", "usual": f"{round(usual):,}", "day": day}
        await alert(session, f"usage:{what}:{product}:{day}", "usage_unusual", product=product, **values)


class _LostLease(Exception):
    """Another worker has taken the job over."""


async def _hold(session: AsyncSession, job: Row[Any], **values: Any) -> None:
    """Change the job only while it is still ours: every claim raises `attempts`."""
    mine = (Job.id == job.id) & (Job.status == "running") & (Job.attempts == job.attempts)
    if await session.scalar(update(Job).where(mine).values(**values).returning(Job.id)) is None:
        raise _LostLease


async def _run(job: Row[Any]) -> None:
    error: str | None = None
    try:
        # The job may have waited behind slow ones of the same batch: its lease starts now.
        async with session_scope() as session:
            await _hold(session, job, run_at=now() + LEASE)
            await session.commit()
        if job.attempts > job.max_attempts:
            raise RuntimeError("the worker died during this job every time")
        function = _handlers.get(job.kind)
        if function is None:
            raise RuntimeError(f"no handler for job kind {job.kind}")
        async with session_scope() as session:
            await asyncio.wait_for(function(session, job.payload), LEASE.total_seconds() - 30)
            # The result and the job's completion commit together.
            # Finished work needs no payload any more, and payloads can hold addresses.
            await _hold(session, job, status="done", finished_at=now(), last_error=None, payload={})
            await session.commit()
    except _LostLease:
        log.warning("job taken over by another worker kind=%s id=%s", job.kind, job.id)
        return
    except RetryLater as exc:
        error = str(exc)
    except Exception as exc:
        log.exception("job failed kind=%s id=%s", job.kind, job.id)
        error = f"{type(exc).__name__}: {exc}"
    if error is not None:
        dead = job.attempts >= job.max_attempts
        with contextlib.suppress(_LostLease):
            async with session_scope() as session:
                await _hold(
                    session,
                    job,
                    status="dead" if dead else "pending",
                    run_at=now() + backoff(job.attempts),
                    last_error=redact(error)[:500],
                    finished_at=now() if dead else None,
                )
                if dead and job.kind != ALERT_JOB:  # an alert about alerts would never end
                    await alert(session, f"job:{job.kind}", "job_failed", job=job.kind)
                await session.commit()


async def worker_loop(idle_seconds: float, stop: asyncio.Event) -> None:
    """Work until the queue is empty, then sleep until the next job is due or `enqueue` in this process wakes it."""
    while not stop.is_set():
        try:
            _wake.clear()
            if await run_due():
                continue
            delay = await _seconds_until_next(idle_seconds)
        except Exception:
            log.exception("worker iteration failed")
            delay = min(30.0, idle_seconds)
        try:
            await asyncio.wait_for(_wake.wait(), delay)
        except TimeoutError:
            continue


def wake() -> None:
    _wake.set()


@handler("core.purge_jobs", every=timedelta(days=1))
async def _purge(session: AsyncSession, _: dict[str, Any]) -> None:
    done_before, dead_before = now() - timedelta(days=7), now() - timedelta(days=30)
    await session.execute(
        delete(Job).where(
            or_(
                (Job.status == "done") & (Job.finished_at < done_before),
                (Job.status == "dead") & (Job.finished_at < dead_before),
            )
        )
    )
