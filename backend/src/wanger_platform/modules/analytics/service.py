from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, lifecycle
from wanger_platform.core.clock import now
from wanger_platform.core.ids import uuid7
from wanger_platform.core.security import keyed_hashes
from wanger_platform.modules.analytics.models import DailyMetric, Event, EventDefinition, RetentionPolicy
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.identity import api as identity

ANY = "*"
RAW_DAYS = 90
LATE = timedelta(days=7)  # offline-first products deliver late
MIN_COHORT = 5  # smaller groups could point to a person


def pseudonyms(product: str, user_id: uuid.UUID) -> list[str]:
    """The current pseudonym, then those made with retired root secrets."""
    return keyed_hashes(f"analytics.actor.{product}", str(user_id))


def _valid(definition: EventDefinition, properties: dict[str, Any]) -> bool:
    for name, value in properties.items():
        rule = definition.properties.get(name)
        if isinstance(rule, list):
            good = value in rule
        elif rule == "integer":
            good = isinstance(value, int) and not isinstance(value, bool)
        elif rule == "boolean":
            good = isinstance(value, bool)
        else:
            good = False
        if not good:
            return False
    return True


async def ingest(session: AsyncSession, product: str, events: list[dict[str, Any]]) -> dict[str, int]:
    definitions = {
        d.name: d
        for d in await session.scalars(
            select(EventDefinition).where(EventDefinition.product_slug == product, EventDefinition.active)
        )
    }
    sensitive = await connect.is_sensitive(session, product)
    actors: dict[uuid.UUID, str | None] = {}
    moment = now()
    rows = []
    for event in events:
        definition = definitions.get(event["name"])
        at: datetime = event["occurred_at"] or moment
        if definition is None or not _valid(definition, event["properties"]):
            continue
        if not moment - LATE <= at <= moment + timedelta(minutes=5):
            continue
        actor = None
        user_id = event["user_id"]
        if user_id is not None and not sensitive:
            if user_id not in actors:
                member = product in await identity.products_of(session, user_id)
                allowed = member and await identity.consented(session, user_id, "analytics")
                actors[user_id] = pseudonyms(product, user_id)[0] if allowed else None
            actor = actors[user_id]
        rows.append(
            {
                "id": event["id"] or uuid7(),
                "product_slug": product,
                "name": event["name"],
                "actor": actor,
                "occurred_at": at,
                "properties": event["properties"],
            }
        )
    stored = 0
    if rows:
        inserted = await session.scalars(
            insert(Event).values(rows).on_conflict_do_nothing(index_elements=["id"]).returning(Event.id)
        )
        stored = len(inserted.all())
    return {"accepted": stored, "duplicates": len(rows) - stored, "rejected": len(events) - len(rows)}


async def roll_up(session: AsyncSession, first_day: date) -> None:
    """Recompute whole days, so running it twice or late changes nothing."""
    since = datetime.combine(first_day, time(), UTC)
    day = func.date(func.timezone("UTC", Event.occurred_at))
    per_event = (
        select(Event.product_slug, day, Event.name, func.count(), func.count(Event.actor.distinct()))
        .where(Event.occurred_at >= since)
        .group_by(Event.product_slug, day, Event.name)
    )
    in_total = (
        select(
            Event.product_slug,
            day,
            text(f"'{ANY}'"),
            func.count(),
            func.count(Event.actor.distinct()),
        )
        .where(Event.occurred_at >= since)
        .group_by(Event.product_slug, day)
    )
    for query in (per_event, in_total):
        statement = insert(DailyMetric).from_select(
            ["product_slug", "day", "name", "events", "actors"], query
        )
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=["product_slug", "day", "name"],
                set_={"events": statement.excluded.events, "actors": statement.excluded.actors},
            )
        )


async def metrics(session: AsyncSession, product: str, first: date, last: date) -> list[dict[str, Any]]:
    query = (
        select(DailyMetric)
        .where(DailyMetric.product_slug == product, DailyMetric.day.between(first, last))
        .order_by(DailyMetric.day, DailyMetric.name)
    )
    return [
        {"day": m.day, "name": m.name, "events": m.events, "actors": m.actors}
        for m in await session.scalars(query)
    ]


async def retention(session: AsyncSession, product: str, weeks: int) -> list[dict[str, Any]]:
    """Weekly cohorts: of the consenting users first seen in week N, how many came back in week N+k."""
    since = now() - timedelta(weeks=weeks)
    week = func.date_trunc("week", func.timezone("UTC", Event.occurred_at))
    seen = (
        select(Event.actor, week.label("week"))
        .where(Event.product_slug == product, Event.actor.is_not(None), Event.occurred_at >= since)
        .distinct()
        .cte("seen")
    )
    first = select(seen.c.actor, func.min(seen.c.week).label("cohort")).group_by(seen.c.actor).cte("first")
    rows = await session.execute(
        select(first.c.cohort, seen.c.week, func.count())
        .join(seen, seen.c.actor == first.c.actor)
        .group_by(first.c.cohort, seen.c.week)
        .order_by(first.c.cohort, seen.c.week)
    )
    cohorts: dict[date, dict[int, int]] = {}
    for cohort, seen_week, count in rows:
        cohorts.setdefault(cohort.date(), {})[(seen_week - cohort).days // 7] = count
    return [
        {
            "week": cohort,
            "size": sizes[0],
            "returned": [sizes.get(k, 0) for k in range(1, max(sizes) + 1)],
        }
        for cohort, sizes in cohorts.items()
        if sizes[0] >= MIN_COHORT
    ]


@jobs.handler("analytics.roll_up", every=timedelta(hours=1))
async def _hourly(session: AsyncSession, _: dict[str, Any]) -> None:
    await roll_up(session, now().date() - timedelta(days=1))


@jobs.handler("analytics.daily", every=timedelta(days=1))
async def _daily(session: AsyncSession, _: dict[str, Any]) -> None:
    today = now().date()
    await roll_up(session, today - LATE - timedelta(days=1))
    policies = {p.product_slug: p.raw_days for p in await session.scalars(select(RetentionPolicy))}
    for product in (await session.scalars(select(Event.product_slug).distinct())).all():
        limit = now() - timedelta(days=policies.get(product, RAW_DAYS))
        await session.execute(delete(Event).where(Event.product_slug == product, Event.occurred_at < limit))


async def _pseudonyms(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    products = await session.scalars(select(EventDefinition.product_slug).distinct())
    return [actor for product in products for actor in pseudonyms(product, user_id)]


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(Event).where(Event.actor.in_(await _pseudonyms(session, user_id))))


@jobs.handler("analytics.forget")
async def _forget(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Consent was withdrawn: what was collected under it goes, too. Anonymous daily totals stay."""
    await _erase(session, uuid.UUID(payload["user_id"]))


async def _export(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    actors = await _pseudonyms(session, user_id)
    rows = await session.scalars(select(Event).where(Event.actor.in_(actors)).order_by(Event.id))
    return [
        {"at": e.occurred_at, "product": e.product_slug, "event": e.name, "properties": e.properties}
        for e in rows
    ]


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    keep = await identity.consented(session, target, "analytics")
    for product in (await session.scalars(select(EventDefinition.product_slug).distinct())).all():
        new = pseudonyms(product, target)[0] if keep else None
        old = pseudonyms(product, source)
        await session.execute(update(Event).where(Event.actor.in_(old)).values(actor=new))


lifecycle.register("analytics", erase=_erase, export=_export, merge=_merge)
