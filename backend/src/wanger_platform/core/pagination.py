"""Keyset pagination over UUIDv7 ids, newest first. Stable while rows are being added."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, TypeVar

from fastapi import Depends, Query
from pydantic import BaseModel
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")


class Page[T](BaseModel):
    items: list[T]
    next_cursor: uuid.UUID | None = None


class PageQuery:
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        cursor: Annotated[uuid.UUID | None, Query(description="`next_cursor` of the last page")] = None,
    ) -> None:
        self.limit, self.cursor = limit, cursor


Paging = Annotated[PageQuery, Depends()]


async def paginate(session: AsyncSession, query: Select[Any], column: Any, page: PageQuery) -> dict[str, Any]:
    if page.cursor is not None:
        query = query.where(column < page.cursor)
    rows = list((await session.scalars(query.order_by(column.desc()).limit(page.limit + 1))).all())
    more = len(rows) > page.limit
    rows = rows[: page.limit]
    return {"items": rows, "next_cursor": getattr(rows[-1], column.key) if more else None}
