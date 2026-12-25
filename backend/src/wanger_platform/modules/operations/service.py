"""Alerts to the staff, and a look into the background work."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.ids import uuid7
from wanger_platform.core.models import Job
from wanger_platform.core.security import encrypt
from wanger_platform.modules.identity import api as identity
from wanger_platform.modules.operations.catalog import KINDS, Kind, words
from wanger_platform.modules.operations.models import Alert

log = logging.getLogger("wanger.operations")
UNHEARD = timedelta(minutes=15)


@jobs.handler(jobs.ALERT_JOB)
async def _alert(session: AsyncSession, payload: dict[str, Any]) -> None:
    kind, key, product = KINDS[payload["kind"]], payload["key"], payload["product"]
    values = {name: str(value) for name, value in payload["values"].items()} | {"product": product or "-"}
    # One at a time for each problem: jobs run in parallel, and two of them must not both tell people.
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"alert:{key}", 0))))
    if payload["state"] == "closed":
        ended = await session.scalar(
            update(Alert)
            .where(Alert.key == key, Alert.resolved_at.is_(None))
            .values(resolved_at=now())
            .returning(Alert)
        )
        if ended is not None and kind.ended:
            await _tell(session, ended, kind, values, ended=True)
        return
    row = {
        "id": uuid7(),
        "key": key,
        "kind": payload["kind"],
        "severity": kind.severity,
        "product_slug": product,
        "details": values,
    }
    if kind.severity == "info":
        if await session.scalar(select(Alert.id).where(Alert.key == key).limit(1)) is not None:
            return
        row["resolved_at"] = now()
    if kind.once:
        closed = select(Alert.id).where(Alert.key == key, Alert.resolved_at.is_not(None)).limit(1)
        if await session.scalar(closed) is not None:
            return
    found = await session.scalar(
        insert(Alert)
        .values(row)
        .on_conflict_do_update(
            index_elements=["key"],
            index_where=text("resolved_at IS NULL"),
            set_={"count": Alert.count + 1, "last_at": now(), "details": values},
        )
        .returning(Alert)
    )
    if found is not None and found.id == row["id"]:
        # The log is the last resort when no message gets through.
        log.error("alert kind=%s key=%s product=%s", payload["kind"], key, product)
        await _tell(session, found, kind, values)


async def _tell(
    session: AsyncSession, alert: Alert, kind: Kind, values: dict[str, str], *, ended: bool = False
) -> None:
    link = get_settings().dashboard_url + kind.page
    for person in await identity.staff_contacts(session, kind.roles, alert.product_slug):
        title, body = words(kind, person.locale, values, ended=ended)
        if person.email:
            await jobs.enqueue(
                session,
                "notifications.system_mail",
                {
                    "to": person.email,
                    "template": "alert",
                    "locale": person.locale,
                    "values": encrypt(json.dumps({"title": title, "body": body, "link": link})),
                    "alert": str(alert.id),
                },
            )
        if person.telegram_id:
            message = {"chat_id": person.telegram_id, "title": title, "body": body, "link": link}
            await jobs.enqueue(session, "notifications.system_telegram", {**message, "alert": str(alert.id)})


@jobs.handler("operations.alert_reached")
async def _reached(session: AsyncSession, payload: dict[str, Any]) -> None:
    await session.execute(
        update(Alert)
        .where(Alert.id == uuid.UUID(payload["id"]), Alert.reached_at.is_(None))
        .values(reached_at=now())
    )


async def unheard(session: AsyncSession) -> int:
    """Open alerts that no message has carried to anybody. The outside scheduler turns these into its own alarm."""
    query = select(func.count()).where(
        Alert.resolved_at.is_(None), Alert.reached_at.is_(None), Alert.created_at < now() - UNHEARD
    )
    return await session.scalar(query) or 0


async def close_when_empty(session: AsyncSession, kind: str) -> None:
    """The alert about failed jobs ends when none of that kind is left."""
    left = select(Job.id).where(Job.kind == kind, Job.status == "dead").limit(1)
    if await session.scalar(left) is None:
        await jobs.alert(session, f"job:{kind}", "job_failed", state="closed", job=kind)


@jobs.handler("operations.daily", every=timedelta(days=1))
async def _daily(session: AsyncSession, _: dict[str, Any]) -> None:
    await session.execute(delete(Alert).where(Alert.resolved_at < now() - timedelta(days=180)))
    past = [name for name, kind in KINDS.items() if kind.once]
    await session.execute(
        update(Alert)
        .where(Alert.kind.in_(past), Alert.resolved_at.is_(None), Alert.last_at < now() - timedelta(days=2))
        .values(resolved_at=now())
    )
    limit = get_settings().database_limit_mb
    if limit:
        used = int(await session.scalar(text("SELECT pg_database_size(current_database())")) or 0) // 2**20
        state = "open" if used >= limit * 0.8 else "closed"
        await jobs.alert(session, "database_full", "database_full", state=state, used=used, limit=limit)
