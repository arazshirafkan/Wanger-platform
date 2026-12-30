"""Wanger Config."""

from __future__ import annotations

import json
import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from wanger_platform.core.errors import invalid, not_found
from wanger_platform.core.principal import Principal, SessionDep, audit, service, staff, user
from wanger_platform.modules.config import service as config
from wanger_platform.modules.config.models import EVERY_PRODUCT, Flag, FlagUser, Setting
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.identity import api as identity

router = APIRouter()
Key = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_.]{1,59}$")]
MAX_VALUE = 10_000
_SECRET = re.compile(r"(secret|password|token|credential|private|api_?key)")


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ConfigOut(BaseModel):
    flags: dict[str, bool]
    settings: dict[str, Any]


class FlagIn(BaseModel):
    description: str = Field("", max_length=300)
    enabled: bool = Field(description="false switches the feature off for everybody, whatever else is set")
    percentage: int = Field(100, ge=0, le=100, description="Share of users who get the feature")
    public: bool = Field(False, description="Also visible to apps on the user's device")


class FlagOut(FlagIn, Out):
    product_slug: str
    key: str


class FlagUserIn(BaseModel):
    enabled: bool


class FlagUserOut(Out):
    user_id: uuid.UUID
    enabled: bool


class SettingIn(BaseModel):
    description: str = Field("", max_length=300)
    value: Any = Field(description="Any JSON value up to 10 kB. Never a secret: settings are not encrypted")
    public: bool = Field(False, description="Also visible to apps on the user's device")

    @field_validator("value")
    @classmethod
    def small(cls, value: Any) -> Any:
        if len(json.dumps(value)) > MAX_VALUE:
            raise ValueError("the value is too large")
        return value


class SettingOut(SettingIn, Out):
    product_slug: str
    key: str


@router.get("/v1/config", response_model=ConfigOut, tags=["Config"])
async def read_config(
    session: SessionDep,
    user_id: Annotated[
        uuid.UUID | None, Query(description="Whose flags; without it only full releases are on")
    ] = None,
    principal: Principal = service("config:read"),
) -> Any:
    """The product's flags and settings. Cache the answer for about a minute and keep the last one for outages."""
    if user_id is not None:
        await identity.require_member(session, user_id, principal.product)
    return await config.evaluate(session, principal.product, user_id)


@router.get("/v1/me/config", response_model=ConfigOut, tags=["Config"])
async def my_config(session: SessionDep, principal: Principal = user("openid")) -> Any:
    """The public flags and settings of the product this token belongs to, for apps on the user's device."""
    return await config.evaluate(session, principal.product, principal.uid, public_only=True)


# --- administration ---------------------------------------------------------------------------------------------


async def _product(session: SessionDep, principal: Principal, product: str) -> None:
    if not principal.may_see(product):
        raise not_found("Product")
    if product != EVERY_PRODUCT:
        await connect.get_product(session, product)


async def _changed(session: SessionDep, product: str) -> None:
    # Changes for every product are not announced one by one; products notice them when their copy gets old.
    if product != EVERY_PRODUCT:
        await connect.publish(session, product, "config.changed", {})


@router.get("/v1/admin/config/{product}/flags", response_model=list[FlagOut], tags=["Administration"])
async def list_flags(
    product: str, session: SessionDep, principal: Principal = staff("admin", "analyst")
) -> Any:
    """`*` as the product stands for every product."""
    await _product(session, principal, product)
    return (await session.scalars(select(Flag).where(Flag.product_slug == product).order_by(Flag.key))).all()


@router.put("/v1/admin/config/{product}/flags/{key}", response_model=FlagOut, tags=["Administration"])
async def put_flag(
    product: str,
    key: Key,
    body: FlagIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    await _product(session, principal, product)
    values = body.model_dump()
    await session.execute(
        insert(Flag)
        .values(product_slug=product, key=key, **values)
        .on_conflict_do_update(index_elements=["product_slug", "key"], set_=values)
    )
    change = body.model_dump(exclude={"description"})
    audit(session, request, principal, "flag.saved", "flag", key, product=product, **change)
    await _changed(session, product)
    await session.commit()
    return await session.get_one(Flag, (product, key), populate_existing=True)


@router.delete("/v1/admin/config/{product}/flags/{key}", status_code=204, tags=["Administration"])
async def delete_flag(
    product: str, key: Key, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    """Products treat an unknown flag as off."""
    flag = await _flag(session, principal, product, key)
    await session.delete(flag)
    audit(session, request, principal, "flag.deleted", "flag", key, product=product)
    await _changed(session, product)
    await session.commit()


async def _flag(session: SessionDep, principal: Principal, product: str, key: str) -> Flag:
    await _product(session, principal, product)
    flag = await session.get(Flag, (product, key))
    if flag is None:
        raise not_found("Flag")
    return flag


@router.get(
    "/v1/admin/config/{product}/flags/{key}/users", response_model=list[FlagUserOut], tags=["Administration"]
)
async def list_flag_users(
    product: str, key: Key, session: SessionDep, principal: Principal = staff("admin")
) -> Any:
    await _flag(session, principal, product, key)
    query = select(FlagUser).where(FlagUser.product_slug == product, FlagUser.key == key)
    return (await session.scalars(query.order_by(FlagUser.user_id).limit(500))).all()


@router.put(
    "/v1/admin/config/{product}/flags/{key}/users/{user_id}", status_code=204, tags=["Administration"]
)
async def put_flag_user(
    product: str,
    key: Key,
    user_id: uuid.UUID,
    body: FlagUserIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    """Switch a feature on or off for one person, whatever the share says."""
    await _flag(session, principal, product, key)
    if product != EVERY_PRODUCT:
        await identity.require_member(session, user_id, product)
    elif not await identity.user_exists(session, user_id):
        raise not_found("User")
    await session.execute(
        insert(FlagUser)
        .values(product_slug=product, key=key, user_id=user_id, enabled=body.enabled)
        .on_conflict_do_update(
            index_elements=["product_slug", "key", "user_id"], set_={"enabled": body.enabled}
        )
    )
    audit(
        session,
        request,
        principal,
        "flag.user_set",
        "user",
        user_id,
        product=product,
        flag=key,
        enabled=body.enabled,
    )
    await _changed(session, product)
    await session.commit()


@router.delete(
    "/v1/admin/config/{product}/flags/{key}/users/{user_id}", status_code=204, tags=["Administration"]
)
async def delete_flag_user(
    product: str,
    key: Key,
    user_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    await _flag(session, principal, product, key)
    row = await session.get(FlagUser, (product, key, user_id))
    if row is None:
        raise not_found("Exception")
    await session.delete(row)
    audit(session, request, principal, "flag.user_removed", "user", user_id, product=product, flag=key)
    await _changed(session, product)
    await session.commit()


@router.get("/v1/admin/config/{product}/settings", response_model=list[SettingOut], tags=["Administration"])
async def list_settings(
    product: str, session: SessionDep, principal: Principal = staff("admin", "analyst")
) -> Any:
    await _product(session, principal, product)
    query = select(Setting).where(Setting.product_slug == product).order_by(Setting.key)
    return (await session.scalars(query)).all()


@router.put("/v1/admin/config/{product}/settings/{key}", response_model=SettingOut, tags=["Administration"])
async def put_setting(
    product: str,
    key: Key,
    body: SettingIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> Any:
    await _product(session, principal, product)
    if _SECRET.search(key):
        raise invalid(
            "secret_setting", "Secrets do not belong here; keep them in the product's hosting settings"
        )
    values = body.model_dump()
    await session.execute(
        insert(Setting)
        .values(product_slug=product, key=key, **values)
        .on_conflict_do_update(index_elements=["product_slug", "key"], set_=values)
    )
    audit(session, request, principal, "setting.saved", "setting", key, product=product, public=body.public)
    await _changed(session, product)
    await session.commit()
    return await session.get_one(Setting, (product, key), populate_existing=True)


@router.delete("/v1/admin/config/{product}/settings/{key}", status_code=204, tags=["Administration"])
async def delete_setting(
    product: str, key: Key, request: Request, session: SessionDep, principal: Principal = staff("admin")
) -> None:
    await _product(session, principal, product)
    setting = await session.get(Setting, (product, key))
    if setting is None:
        raise not_found("Setting")
    await session.delete(setting)
    audit(session, request, principal, "setting.deleted", "setting", key, product=product)
    await _changed(session, product)
    await session.commit()
