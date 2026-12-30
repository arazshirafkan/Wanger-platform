"""Monitoring, incidents and the public status."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, outbound
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.modules.status.models import (
    Component,
    DailyUptime,
    Incident,
    IncidentUpdate,
    Maintenance,
)

log = logging.getLogger("wanger.status")

DOWN_AFTER = 2  # one lost probe is not an outage
_ORDER = ("operational", "unknown", "maintenance", "degraded", "down")


async def _probe(url: str) -> bool:
    try:
        # Free hosting needs up to a minute to wake up; that is slow, not down.
        return 200 <= await outbound.request("GET", url, timeout=60) < 400
    except (httpx.HTTPError, outbound.UnsafeTarget) as exc:
        log.info("probe failed: %s", type(exc).__name__)
        return False


async def _active_maintenance(session: AsyncSession, moment: datetime) -> set[str]:
    rows = await session.scalars(
        select(Maintenance.components).where(Maintenance.starts_at <= moment, Maintenance.ends_at > moment)
    )
    return {slug for components in rows for slug in components}


@jobs.handler("status.check", every=timedelta(minutes=get_settings().status_check_minutes))
async def _check(session: AsyncSession, _: dict[str, Any]) -> None:
    moment = now()
    components = (
        await session.scalars(
            select(Component).where(
                Component.probe_url.is_not(None) | Component.heartbeat_seconds.is_not(None)
            )
        )
    ).all()
    slugs = [c.slug for c in components]
    probed = {c.slug: c.probe_url for c in components if c.probe_url}
    await session.rollback()  # do not hold a connection while waiting for slow sites
    gate = asyncio.Semaphore(10)

    async def one(slug: str, url: str) -> tuple[str, bool]:
        async with gate:
            return slug, await _probe(url)

    results = dict(await asyncio.gather(*(one(s, u) for s, u in probed.items())))
    maintenance = await _active_maintenance(session, moment)
    for component in (
        await session.scalars(
            select(Component).where(Component.slug.in_(slugs)).order_by(Component.slug).with_for_update()
        )
    ).all():
        healthy = results.get(component.slug, True)
        if component.heartbeat_seconds is not None:
            if component.last_heartbeat_at is None:
                if component.probe_url is None:
                    continue  # never reported: unknown, not down
            elif component.last_heartbeat_at < moment - timedelta(seconds=component.heartbeat_seconds * 2):
                healthy = False
        component.checked_at = moment
        if component.slug in maintenance:
            component.state = "maintenance"
            continue
        await session.execute(
            insert(DailyUptime)
            .values(component_slug=component.slug, day=moment.date(), checks=1, failed=int(not healthy))
            .on_conflict_do_update(
                index_elements=["component_slug", "day"],
                set_={"checks": DailyUptime.checks + 1, "failed": DailyUptime.failed + int(not healthy)},
            )
        )
        await _observe(session, component, healthy)


async def _observe(session: AsyncSession, component: Component, healthy: bool) -> None:
    if healthy:
        component.failures = 0
        recovered = component.state == "down"
        component.state = "operational"
        if recovered:
            await jobs.alert(
                session, f"component:{component.slug}", "component_down",
                product=component.product_slug, state="closed", component=component.name_en,
            )  # fmt: skip
            await _close_automatic(session, component)
        return
    component.failures += 1
    if component.failures < DOWN_AFTER or component.state == "down":
        return
    component.state = "down"
    incident = Incident(
        title=f"{component.name_fa} در دسترس نیست / {component.name_en} is unavailable",
        impact="major",
        components=[component.slug],
        automatic=True,
        public=component.public,
    )
    session.add(incident)
    await session.flush()
    session.add(
        IncidentUpdate(
            incident_id=incident.id,
            status="investigating",
            body="مانیتورینگ خودکار یک اختلال ثبت کرد. / Automatic monitoring detected a problem.",
        )
    )
    await jobs.alert(
        session, f"component:{component.slug}", "component_down",
        product=component.product_slug, component=component.name_en,
    )  # fmt: skip
    await _publish(session, component.product_slug, incident)


async def _close_automatic(session: AsyncSession, component: Component) -> None:
    incidents = await session.scalars(
        select(Incident).where(
            Incident.automatic, Incident.status != "resolved", Incident.components.contains([component.slug])
        )
    )
    for incident in incidents.all():
        await add_update(
            session,
            incident,
            "resolved",
            "سرویس دوباره پاسخ می‌دهد. / The service is responding again.",
        )
        await _publish(session, component.product_slug, incident)


async def _publish(session: AsyncSession, product: str, incident: Incident) -> None:
    await jobs.enqueue(
        session,
        "connect.publish_event",
        {
            "product": product,
            "type": "incident.updated",
            "data": {
                "incident_id": str(incident.id),
                "status": incident.status,
                "components": incident.components,
            },
        },
    )


async def add_update(session: AsyncSession, incident: Incident, status: str, body: str) -> None:
    incident.status = status
    incident.resolved_at = now() if status == "resolved" else None
    session.add(IncidentUpdate(incident_id=incident.id, status=status, body=body))
    await session.flush()


def _incident(incident: Incident, updates: list[IncidentUpdate], visible: set[str]) -> dict[str, Any]:
    return {
        "id": incident.id,
        "title": incident.title,
        "impact": incident.impact,
        "status": incident.status,
        "components": [c for c in incident.components if c in visible],
        "created_at": incident.created_at,
        "resolved_at": incident.resolved_at,
        "updates": [{"status": u.status, "body": u.body, "created_at": u.created_at} for u in updates],
    }


async def public_status(session: AsyncSession) -> dict[str, Any]:
    """What everybody may see: names and states. No URLs, hosts, error texts or hidden components."""
    moment = now()
    components = (
        await session.scalars(
            select(Component).where(Component.public).order_by(Component.position, Component.slug)
        )
    ).all()
    visible = {c.slug for c in components}
    uptime: dict[str, tuple[int, int]] = {}
    for row in await session.scalars(
        select(DailyUptime).where(DailyUptime.day > (moment - timedelta(days=90)).date())
    ):
        checks, failed = uptime.get(row.component_slug, (0, 0))
        uptime[row.component_slug] = (checks + row.checks, failed + row.failed)

    incidents = (
        await session.scalars(
            select(Incident)
            .where(
                Incident.public,
                (Incident.status != "resolved") | (Incident.resolved_at > moment - timedelta(days=14)),
            )
            .order_by(Incident.id.desc())
            .limit(30)
        )
    ).all()
    updates: dict[Any, list[IncidentUpdate]] = {}
    for update in await session.scalars(
        select(IncidentUpdate)
        .where(IncidentUpdate.incident_id.in_([i.id for i in incidents]))
        .order_by(IncidentUpdate.id.desc())
    ):
        updates.setdefault(update.incident_id, []).append(update)
    windows = await session.scalars(
        select(Maintenance).where(Maintenance.ends_at > moment).order_by(Maintenance.starts_at)
    )
    states = {c.slug: c.state for c in components}
    for slug in await _active_maintenance(session, moment):
        if slug in states:
            states[slug] = "maintenance"
    for incident in incidents:
        if incident.status == "resolved":
            continue
        implied = "down" if incident.impact == "critical" else "degraded"
        for slug in incident.components:
            if slug in states and _ORDER.index(states[slug]) < _ORDER.index(implied):
                states[slug] = implied
    worst = max(states.values(), key=_ORDER.index, default="unknown")
    return {
        "state": worst,
        "updated_at": moment,
        "components": [
            {
                "slug": c.slug,
                "name_fa": c.name_fa,
                "name_en": c.name_en,
                "state": states[c.slug],
                "uptime_90_days": round(100 * (1 - uptime[c.slug][1] / uptime[c.slug][0]), 2)
                if uptime.get(c.slug, (0, 0))[0]
                else None,
            }
            for c in components
        ],
        "incidents": [
            _incident(i, updates.get(i.id, []), visible)
            for i in incidents
            if not i.components or visible & set(i.components)
        ],
        "maintenance": [
            {
                "title": m.title,
                "components": [c for c in m.components if c in visible],
                "starts_at": m.starts_at,
                "ends_at": m.ends_at,
            }
            for m in windows
            if not m.components or visible & set(m.components)
        ],
    }


async def ready(session: AsyncSession) -> bool:
    try:
        await asyncio.wait_for(session.execute(text("SELECT 1 FROM core.jobs LIMIT 1")), 5)
    except Exception:
        log.exception("readiness check failed")
        return False
    return True


@jobs.handler("status.cleanup", every=timedelta(days=1))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    await session.execute(delete(DailyUptime).where(DailyUptime.day < (now() - timedelta(days=400)).date()))
