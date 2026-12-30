"""Wanger Admin: alerts and background jobs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from wanger_platform.core import jobs
from wanger_platform.core.clock import now
from wanger_platform.core.errors import conflict, forbidden, not_found
from wanger_platform.core.models import Job
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, staff
from wanger_platform.modules.operations import service as operations
from wanger_platform.modules.operations.catalog import KINDS, words
from wanger_platform.modules.operations.models import Alert

router = APIRouter(tags=["Administration"])


class AlertOut(BaseModel):
    id: uuid.UUID
    kind: str
    severity: str
    product: str | None
    title_fa: str
    title_en: str
    count: int
    created_at: datetime
    last_at: datetime
    told: bool
    resolved_at: datetime | None


class JobOut(BaseModel):
    """Never the payload: it can hold addresses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    status: str
    attempts: int
    max_attempts: int
    last_error: str | None
    created_at: datetime
    run_at: datetime
    finished_at: datetime | None


class JobCount(BaseModel):
    kind: str
    status: str
    count: int


class JobOverview(BaseModel):
    counts: list[JobCount]
    waiting_seconds: int


def _alert(alert: Alert) -> AlertOut:
    kind = KINDS[alert.kind]
    return AlertOut(
        id=alert.id,
        kind=alert.kind,
        severity=alert.severity,
        product=alert.product_slug,
        title_fa=words(kind, "fa", alert.details)[0],
        title_en=words(kind, "en", alert.details)[0],
        count=alert.count,
        created_at=alert.created_at,
        last_at=alert.last_at,
        told=alert.reached_at is not None,
        resolved_at=alert.resolved_at,
    )


@router.get("/v1/admin/alerts", response_model=Page[AlertOut])
async def list_alerts(
    session: SessionDep,
    page: Paging,
    open: bool = False,
    principal: Principal = staff("admin", "support"),
) -> Any:
    query = select(Alert)
    if open:
        query = query.where(Alert.resolved_at.is_(None))
    if principal.staff_products is not None:
        query = query.where(Alert.product_slug.in_(principal.staff_products))
    found = await paginate(session, query, Alert.id, page)
    return {**found, "items": [_alert(a) for a in found["items"]]}


@router.post("/v1/admin/alerts/{alert_id}/resolve", status_code=204)
async def resolve_alert(
    alert_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    """Close an alert by hand. The next occurrence of the problem opens a new one."""
    alert = await session.get(Alert, alert_id)
    if alert is None or not principal.may_see(alert.product_slug):
        raise not_found("Alert")
    if alert.resolved_at is None:
        alert.resolved_at, alert.resolved_by = now(), principal.uid
        audit(session, request, principal, "alert.resolved", "alert", alert_id, kind=alert.kind)
        await session.commit()


def _global(principal: Principal) -> None:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")


@router.get("/v1/admin/jobs/overview", response_model=JobOverview)
async def job_overview(session: SessionDep, principal: Principal = staff("admin")) -> Any:
    """Counts per kind, and how long the oldest due job has been waiting."""
    _global(principal)
    query = (
        select(Job.kind, Job.status, func.count())
        .group_by(Job.kind, Job.status)
        .order_by(Job.kind, Job.status)
    )
    oldest = await session.scalar(select(func.min(Job.run_at)).where(Job.status == "pending"))
    waiting = max(0, int((now() - oldest).total_seconds())) if oldest else 0
    counts = [{"kind": k, "status": s, "count": n} for k, s, n in await session.execute(query)]
    return {"counts": counts, "waiting_seconds": waiting}


@router.get("/v1/admin/jobs", response_model=Page[JobOut])
async def list_jobs(
    session: SessionDep,
    page: Paging,
    status: Literal["pending", "running", "done", "dead"] = "dead",
    kind: Annotated[str | None, Query(max_length=64)] = None,
    principal: Principal = staff("admin"),
) -> Any:
    _global(principal)
    query = select(Job).where(Job.status == status)
    if kind:
        query = query.where(Job.kind == kind)
    return await paginate(session, query, Job.id, page)


async def _dead_job(session: SessionDep, job_id: uuid.UUID) -> Job:
    job = await session.get(Job, job_id, with_for_update=True)
    if job is None:
        raise not_found("Job")
    if job.status != "dead":
        raise conflict("job_not_failed", "Only a failed job can be changed")
    return job


@router.post("/v1/admin/jobs/{job_id}/retry", status_code=202)
async def retry_job(
    job_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> dict[str, str]:
    """Give a failed job all its attempts again. Do this after the cause is repaired."""
    _global(principal)
    job = await _dead_job(session, job_id)
    job.status, job.attempts, job.run_at, job.finished_at = "pending", 0, now(), None
    audit(session, request, principal, "job.retried", "job", job_id, kind=job.kind)
    await session.flush()
    await operations.close_when_empty(session, job.kind)
    await session.commit()
    jobs.wake()
    return {"status": "pending"}


@router.delete("/v1/admin/jobs/{job_id}", status_code=204)
async def discard_job(
    job_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    """Give up on a failed job."""
    _global(principal)
    job = await _dead_job(session, job_id)
    audit(session, request, principal, "job.discarded", "job", job_id, kind=job.kind)
    await session.delete(job)
    await session.flush()
    await operations.close_when_empty(session, job.kind)
    await session.commit()
