"""Wanger Status."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from wanger_platform.core import outbound, ratelimit
from wanger_platform.core.clock import now
from wanger_platform.core.errors import forbidden, invalid, not_found
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.status import service as status
from wanger_platform.modules.status.models import Component, Incident, IncidentUpdate, Maintenance

router = APIRouter()
pages = Jinja2Templates(Path(__file__).parent / "templates")
IncidentStatus = Literal["investigating", "identified", "monitoring", "resolved"]

TEXTS: dict[str, dict[str, Any]] = {
    "fa": {
        "title": "وضعیت سرویس‌های Wanger",
        "service": "سرویس",
        "state": "وضعیت",
        "uptime": "دسترس‌پذیری ۹۰ روز",
        "maintenance": "تعمیرات برنامه‌ریزی‌شده",
        "incidents": "رویدادها",
        "no_incidents": "در ۱۴ روز گذشته رویدادی ثبت نشده است.",
        "overall": {
            "operational": "همه‌ی سرویس‌ها کار می‌کنند.",
            "degraded": "بعضی سرویس‌ها اختلال دارند.",
            "down": "دست‌کم یک سرویس در دسترس نیست.",
            "maintenance": "تعمیرات در حال انجام است.",
            "unknown": "وضعیت بعضی سرویس‌ها هنوز سنجیده نشده است.",
        },
        "states": {
            "operational": "سالم",
            "degraded": "کند یا ناقص",
            "down": "قطع",
            "maintenance": "تعمیرات",
            "unknown": "نامعلوم",
        },
        "incident": {
            "investigating": "در حال بررسی",
            "identified": "علت پیدا شد",
            "monitoring": "زیر نظر",
            "resolved": "برطرف شد",
        },
    },
    "en": {
        "title": "Wanger service status",
        "service": "Service",
        "state": "State",
        "uptime": "90-day uptime",
        "maintenance": "Planned maintenance",
        "incidents": "Incidents",
        "no_incidents": "No incidents in the last 14 days.",
        "overall": {
            "operational": "All services are working.",
            "degraded": "Some services have problems.",
            "down": "At least one service is unavailable.",
            "maintenance": "Maintenance is in progress.",
            "unknown": "Some services have not been checked yet.",
        },
        "states": {
            "operational": "Operational",
            "degraded": "Degraded",
            "down": "Down",
            "maintenance": "Maintenance",
            "unknown": "Unknown",
        },
        "incident": {
            "investigating": "Investigating",
            "identified": "Identified",
            "monitoring": "Monitoring",
            "resolved": "Resolved",
        },
    },
}


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ComponentIn(BaseModel):
    product_slug: str = Field(max_length=40)
    name_fa: str = Field(min_length=1, max_length=80)
    name_en: str = Field(min_length=1, max_length=80)
    position: int = Field(0, ge=0, le=1000)
    public: bool = True
    probe_url: str | None = Field(None, max_length=500)
    heartbeat_seconds: int | None = Field(None, ge=60, le=86_400)


class ComponentOut(ComponentIn, Out):
    slug: str
    state: str
    last_heartbeat_at: datetime | None
    checked_at: datetime | None


class IncidentIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    impact: Literal["minor", "major", "critical"]
    components: list[str] = Field(default=[], max_length=50)
    body: str = Field(min_length=3, max_length=2000)
    public: bool = True


class IncidentUpdateIn(BaseModel):
    status: IncidentStatus
    body: str = Field(min_length=3, max_length=2000)


class IncidentOut(Out):
    id: uuid.UUID
    title: str
    impact: str
    status: str
    components: list[str]
    public: bool
    automatic: bool
    created_at: datetime
    resolved_at: datetime | None


class MaintenanceIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    components: list[str] = Field(default=[], max_length=50)
    starts_at: datetime
    ends_at: datetime

    @model_validator(mode="after")
    def check(self) -> MaintenanceIn:
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("times need a time zone")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class MaintenanceOut(MaintenanceIn, Out):
    id: uuid.UUID


# --- public -----------------------------------------------------------------------------------------------------


@router.get("/healthz", tags=["Status"])
async def healthz() -> dict[str, str]:
    """The process is alive. Does not touch the database."""
    return {"status": "ok"}


@router.get("/readyz", tags=["Status"])
async def readyz(request: Request, session: SessionDep) -> Response:
    """The process can serve requests (database reachable and migrated)."""
    ratelimit.enforce(f"readyz:{request.state.client_ip}", 60)
    good = await status.ready(session)
    return JSONResponse({"status": "ok" if good else "unavailable"}, 200 if good else 503)


@router.get("/v1/status", tags=["Status"])
async def public_status(request: Request, response: Response, session: SessionDep) -> dict[str, Any]:
    ratelimit.enforce(f"status:{request.state.client_ip}", 60)
    response.headers["Cache-Control"] = "public, max-age=30"
    return await status.public_status(session)


@router.get("/status", include_in_schema=False)
async def status_page(
    request: Request, session: SessionDep, lang: Annotated[str | None, Query()] = None
) -> Response:
    ratelimit.enforce(f"status:{request.state.client_ip}", 60)
    header = request.headers.get("accept-language", "fa")
    locale = lang if lang in TEXTS else ("fa" if header.lower().startswith("fa") else "en")
    context = {"status": await status.public_status(session), "t": TEXTS[locale], "locale": locale}
    page = pages.TemplateResponse(request, "status.html", context)
    page.headers["Cache-Control"] = "public, max-age=30"
    page.headers["Vary"] = "Accept-Language"
    return page


# --- product services -------------------------------------------------------------------------------------------


@router.post("/v1/heartbeats/{component}", status_code=204, tags=["Status"])
async def heartbeat(
    component: str, session: SessionDep, principal: Principal = service("status:write")
) -> None:
    """A running service reports that it is alive. For services that cannot be reached from outside."""
    found = await session.get(Component, component)
    if found is None or found.product_slug != principal.product:
        raise not_found("Component")
    found.last_heartbeat_at = now()
    if found.state == "unknown":
        found.state = "operational"
    await session.commit()


# --- administration ---------------------------------------------------------------------------------------------


@router.get("/v1/admin/status/components", response_model=list[ComponentOut], tags=["Administration"])
async def list_components(
    session: SessionDep, principal: Principal = staff("admin", "support", "analyst")
) -> Any:
    query = select(Component).order_by(Component.position, Component.slug)
    if principal.staff_products is not None:
        query = query.where(Component.product_slug.in_(principal.staff_products))
    return (await session.scalars(query)).all()


@router.put("/v1/admin/status/components/{slug}", response_model=ComponentOut, tags=["Administration"])
async def put_component(
    slug: str, body: ComponentIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    if len(slug) > 60 or not slug.replace("-", "").isalnum() or not slug.isascii():
        raise invalid("invalid_slug", "Use letters, digits and hyphens")
    if not principal.may_see(body.product_slug):
        raise not_found("Product")
    await connect.get_product(session, body.product_slug)
    if body.probe_url:
        try:
            outbound.check_url(body.probe_url)
        except outbound.UnsafeTarget as exc:
            raise invalid("unsafe_url", str(exc)) from exc
    component = await session.get(Component, slug)
    if component is None:
        component = Component(slug=slug, **body.model_dump())
        session.add(component)
    else:
        if not principal.may_see(component.product_slug):
            raise not_found("Component")
        for field, value in body.model_dump().items():
            setattr(component, field, value)
    audit(session, request, principal, "component.saved", "component", slug)
    await session.commit()
    await session.refresh(component)
    return component


@router.delete("/v1/admin/status/components/{slug}", status_code=204, tags=["Administration"])
async def delete_component(
    slug: str, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    component = await session.get(Component, slug)
    if component is None or not principal.may_see(component.product_slug):
        raise not_found("Component")
    await session.delete(component)
    audit(session, request, principal, "component.deleted", "component", slug)
    await session.commit()


async def _check_components(session: SessionDep, principal: Principal, slugs: list[str]) -> None:
    if not slugs and principal.staff_products is not None:
        raise forbidden("Name the components of your product", "missing_role")
    rows = await session.execute(
        select(Component.slug, Component.product_slug).where(Component.slug.in_(slugs))
    )
    found = {slug for slug, product in rows if principal.may_see(product)}
    if unknown := sorted(set(slugs) - found):
        raise invalid("unknown_component", "A component does not exist", components=unknown)


async def _own_components(session: SessionDep, principal: Principal) -> list[str]:
    query = select(Component.slug).where(Component.product_slug.in_(principal.staff_products or ()))
    return list(await session.scalars(query))


@router.get("/v1/admin/status/incidents", response_model=list[IncidentOut], tags=["Administration"])
async def list_incidents(session: SessionDep, principal: Principal = staff("admin", "support")) -> Any:
    rows = (await session.scalars(select(Incident).order_by(Incident.id.desc()).limit(100))).all()
    if principal.staff_products is None:
        return rows
    own = set(await _own_components(session, principal))
    return [i for i in rows if own & set(i.components)]


@router.post(
    "/v1/admin/status/incidents", response_model=IncidentOut, status_code=201, tags=["Administration"]
)
async def open_incident(
    body: IncidentIn, request: Request, session: SessionDep, principal: Principal = staff("admin", "support")
) -> Any:
    await _check_components(session, principal, body.components)
    incident = Incident(**body.model_dump(exclude={"body"}))
    session.add(incident)
    await session.flush()
    session.add(IncidentUpdate(incident_id=incident.id, status="investigating", body=body.body))
    audit(session, request, principal, "incident.opened", "incident", incident.id)
    await session.commit()
    await session.refresh(incident)
    return incident


@router.post(
    "/v1/admin/status/incidents/{incident_id}/updates", response_model=IncidentOut, tags=["Administration"]
)
async def update_incident(
    incident_id: uuid.UUID,
    body: IncidentUpdateIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin", "support"),
) -> Any:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise not_found("Incident")
    await _check_components(session, principal, incident.components)
    await status.add_update(session, incident, body.status, body.body)
    audit(session, request, principal, "incident.updated", "incident", incident_id, status=body.status)
    await session.commit()
    return incident


@router.get("/v1/admin/status/maintenance", response_model=list[MaintenanceOut], tags=["Administration"])
async def list_maintenance(session: SessionDep, principal: Principal = staff("admin", "support")) -> Any:
    query = select(Maintenance).order_by(Maintenance.starts_at.desc()).limit(50)
    if principal.staff_products is not None:
        query = query.where(Maintenance.components.overlap(await _own_components(session, principal)))
    return (await session.scalars(query)).all()


@router.post(
    "/v1/admin/status/maintenance", response_model=MaintenanceOut, status_code=201, tags=["Administration"]
)
async def plan_maintenance(
    body: MaintenanceIn, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    await _check_components(session, principal, body.components)
    window = Maintenance(**body.model_dump())
    session.add(window)
    await session.flush()
    audit(session, request, principal, "maintenance.planned", "maintenance", window.id)
    await session.commit()
    return window


@router.delete("/v1/admin/status/maintenance/{window_id}", status_code=204, tags=["Administration"])
async def cancel_maintenance(
    window_id: uuid.UUID, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    window = await session.get(Maintenance, window_id)
    if window is None:
        raise not_found("Maintenance window")
    await _check_components(session, principal, window.components)
    await session.delete(window)
    audit(session, request, principal, "maintenance.canceled", "maintenance", window_id)
    await session.commit()
