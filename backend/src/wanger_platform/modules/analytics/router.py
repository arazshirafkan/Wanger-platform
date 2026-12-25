"""Wanger Analytics."""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from wanger_platform.core.clock import now
from wanger_platform.core.errors import forbidden, not_found
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff
from wanger_platform.modules.analytics import service as analytics
from wanger_platform.modules.analytics.models import EventDefinition, RetentionPolicy
from wanger_platform.modules.connect import api as connect

router = APIRouter()
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
Rule = Literal["integer", "boolean"] | Annotated[list[str], Field(min_length=1, max_length=50)]


class DefinitionIn(BaseModel):
    """`properties` maps a name to `integer`, `boolean`, or the list of allowed texts. Free text is not possible:
    that is how names and messages end up in statistics."""

    description: str = Field("", max_length=300)
    properties: dict[str, Rule] = Field(default={}, max_length=20)
    active: bool = True

    @field_validator("properties")
    @classmethod
    def names(cls, value: dict[str, Any]) -> dict[str, Any]:
        for name, rule in value.items():
            if not _NAME.fullmatch(name):
                raise ValueError(f"not a property name: {name[:40]}")
            if isinstance(rule, list) and any(len(option) > 60 for option in rule):
                raise ValueError("an allowed value is longer than 60 characters")
        return value


class DefinitionOut(DefinitionIn):
    model_config = ConfigDict(from_attributes=True)

    name: str
    product_slug: str


class EventIn(BaseModel):
    id: uuid.UUID | None = Field(None, description="Send one to make retries safe")
    name: str = Field(max_length=80)
    user_id: uuid.UUID | None = Field(None, description="Stored only as a pseudonym, and only with consent")
    occurred_at: datetime | None = None
    properties: dict[str, str | int | bool] = Field(default={}, max_length=20)

    @field_validator("occurred_at")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("occurred_at needs a time zone")
        return value


class Batch(BaseModel):
    events: list[EventIn] = Field(min_length=1, max_length=100)


class IngestResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: int


class Metric(BaseModel):
    day: date
    name: str
    events: int
    actors: int


class Cohort(BaseModel):
    week: date
    size: int
    returned: list[int]


class PolicyIn(BaseModel):
    raw_days: int = Field(ge=8, le=400)


Days = Annotated[int, Query(ge=1, le=366)]


def _range(days: int) -> tuple[date, date]:
    today = now().date()
    return today - timedelta(days=days - 1), today


# --- product services -------------------------------------------------------------------------------------------


@router.post("/v1/analytics/events", response_model=IngestResult, status_code=202, tags=["Analytics"])
async def ingest(body: Batch, session: SessionDep, principal: Principal = service("analytics:write")) -> Any:
    """Store up to 100 events. Events that are not defined, or have undefined properties, are rejected."""
    if principal.test:
        raise forbidden("Test keys cannot write statistics", "test_key")
    result = await analytics.ingest(session, principal.product, [e.model_dump() for e in body.events])
    await session.commit()
    return result


@router.get("/v1/analytics/metrics", response_model=list[Metric], tags=["Analytics"])
async def own_metrics(
    session: SessionDep, days: Days = 30, principal: Principal = service("analytics:read")
) -> Any:
    return await analytics.metrics(session, principal.product, *_range(days))


@router.get("/v1/analytics/retention", response_model=list[Cohort], tags=["Analytics"])
async def own_retention(
    session: SessionDep,
    weeks: Annotated[int, Query(ge=1, le=26)] = 8,
    principal: Principal = service("analytics:read"),
) -> Any:
    return await analytics.retention(session, principal.product, weeks)


# --- administration ---------------------------------------------------------------------------------------------


async def _product(session: SessionDep, principal: Principal, slug: str) -> None:
    if not principal.may_see(slug):
        raise not_found("Product")
    await connect.get_product(session, slug)


@router.get(
    "/v1/admin/analytics/{product}/definitions", response_model=list[DefinitionOut], tags=["Administration"]
)
async def definitions(
    product: str, session: SessionDep, principal: Principal = staff("admin", "analyst")
) -> Any:
    await _product(session, principal, product)
    query = select(EventDefinition).where(EventDefinition.product_slug == product)
    return (await session.scalars(query.order_by(EventDefinition.name))).all()


@router.put(
    "/v1/admin/analytics/{product}/definitions/{name}", response_model=DefinitionOut, tags=["Administration"]
)
async def put_definition(
    product: str,
    name: str,
    body: DefinitionIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    await _product(session, principal, product)
    if not _NAME.fullmatch(name):
        raise not_found("Event name")
    values = body.model_dump()
    await session.execute(
        insert(EventDefinition)
        .values(product_slug=product, name=name, **values)
        .on_conflict_do_update(index_elements=["product_slug", "name"], set_=values)
    )
    audit(session, request, principal, "analytics.definition_saved", "product", product, event=name)
    await session.commit()
    return {"product_slug": product, "name": name, **values}


@router.get("/v1/admin/analytics/{product}/metrics", response_model=list[Metric], tags=["Administration"])
async def product_metrics(
    product: str,
    session: SessionDep,
    days: Days = 30,
    principal: Principal = staff("admin", "analyst"),
) -> Any:
    await _product(session, principal, product)
    return await analytics.metrics(session, product, *_range(days))


@router.get("/v1/admin/analytics/{product}/metrics.csv", tags=["Administration"])
async def product_metrics_csv(
    product: str,
    session: SessionDep,
    days: Days = 90,
    principal: Principal = staff("admin", "analyst"),
) -> Response:
    await _product(session, principal, product)
    out = io.StringIO()
    writer = csv.DictWriter(out, ["day", "name", "events", "actors"])
    writer.writeheader()
    writer.writerows(await analytics.metrics(session, product, *_range(days)))
    headers = {"Content-Disposition": f'attachment; filename="{product}-metrics.csv"'}
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/v1/admin/analytics/{product}/retention", response_model=list[Cohort], tags=["Administration"])
async def product_retention(
    product: str,
    session: SessionDep,
    weeks: Annotated[int, Query(ge=1, le=26)] = 8,
    principal: Principal = staff("admin", "analyst"),
) -> Any:
    await _product(session, principal, product)
    return await analytics.retention(session, product, weeks)


@router.put("/v1/admin/analytics/{product}/retention-policy", status_code=204, tags=["Administration"])
async def put_policy(
    product: str,
    body: PolicyIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    """How many days raw events are kept. Daily totals stay."""
    await _product(session, principal, product)
    await session.execute(
        insert(RetentionPolicy)
        .values(product_slug=product, raw_days=body.raw_days)
        .on_conflict_do_update(index_elements=["product_slug"], set_={"raw_days": body.raw_days})
    )
    audit(session, request, principal, "analytics.policy_saved", "product", product, raw_days=body.raw_days)
    await session.commit()
