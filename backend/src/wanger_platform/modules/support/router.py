"""Wanger Support."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import undefer

from wanger_platform.core import jobs, ratelimit
from wanger_platform.core.clock import now
from wanger_platform.core.errors import forbidden, not_found
from wanger_platform.core.pagination import Page, Paging, paginate
from wanger_platform.core.principal import Principal, SessionDep, audit, staff, user
from wanger_platform.modules.identity import api as identity
from wanger_platform.modules.support import service as support
from wanger_platform.modules.support.models import Attachment, Category, Message, Ticket

router = APIRouter()
Kind = Literal["support", "bug", "feature", "feedback"]
Status = Literal["open", "waiting_for_user", "resolved", "closed"]
Priority = Literal["low", "normal", "high", "urgent"]
Body = Annotated[str, Field(min_length=1, max_length=8000)]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CategoryOut(Out):
    slug: str
    name_fa: str
    name_en: str


class CategoryIn(BaseModel):
    name_fa: str = Field(min_length=1, max_length=80)
    name_en: str = Field(min_length=1, max_length=80)
    active: bool = True


class TicketIn(BaseModel):
    product: str | None = Field(None, max_length=40)
    kind: Kind = "support"
    category: str | None = Field(None, max_length=40)
    subject: str = Field(min_length=3, max_length=200)
    body: Body


class TicketOut(Out):
    id: uuid.UUID
    number: int
    product_slug: str
    kind: str
    category_slug: str | None
    subject: str
    status: str
    created_at: datetime
    updated_at: datetime


class MessageOut(Out):
    id: uuid.UUID
    author_kind: str
    body: str
    created_at: datetime


class AttachmentOut(Out):
    id: uuid.UUID
    filename: str
    media_type: str
    size: int
    created_at: datetime


class TicketDetail(TicketOut):
    messages: list[MessageOut]
    attachments: list[AttachmentOut]


class MessageIn(BaseModel):
    body: Body


class StaffTicketOut(TicketOut):
    user_id: uuid.UUID
    priority: str
    assignee_id: uuid.UUID | None


class StaffMessageOut(MessageOut):
    internal: bool
    author_id: uuid.UUID


class StaffTicketDetail(StaffTicketOut):
    user_name: str
    messages: list[StaffMessageOut]
    attachments: list[AttachmentOut]


class StaffMessageIn(MessageIn):
    internal: bool = False


class StaffTicketUpdate(BaseModel):
    status: Status | None = None
    priority: Priority | None = None
    category: str | None = Field(None, max_length=40)
    assign_to_me: bool | None = None


async def _files(session: SessionDep, ticket: Ticket) -> list[Attachment]:
    query = select(Attachment).where(Attachment.ticket_id == ticket.id).order_by(Attachment.id)
    return list((await session.scalars(query)).all())


def _download(attachment: Attachment) -> Response:
    # Always a download, never shown in the platform's origin.
    return Response(
        attachment.content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(attachment.filename)}"},
    )


async def _attachment(session: SessionDep, ticket: Ticket, attachment_id: uuid.UUID) -> Attachment:
    found = await session.scalar(
        select(Attachment)
        .where(Attachment.id == attachment_id, Attachment.ticket_id == ticket.id)
        .options(undefer(Attachment.content))
    )
    if found is None:
        raise not_found("File")
    return found


# --- users ------------------------------------------------------------------------------------------------------


@router.get("/v1/support/categories", response_model=list[CategoryOut], tags=["Support"])
async def categories(session: SessionDep) -> Any:
    return (await session.scalars(select(Category).where(Category.active).order_by(Category.slug))).all()


@router.post("/v1/me/tickets", response_model=TicketOut, status_code=201, tags=["Support"])
async def open_ticket(body: TicketIn, session: SessionDep, principal: Principal = user("support")) -> Any:
    ratelimit.enforce(f"ticket:{principal.uid}", 5, 3600)
    if principal.own_products is not None and body.product not in (None, principal.own_products):
        raise forbidden("This token only opens tickets for its own product", "wrong_product")
    ticket = await support.open_ticket(
        session,
        principal.uid,
        body.product or principal.product,
        kind=body.kind,
        category=body.category,
        subject=body.subject,
        body=body.body,
    )
    # At most one message an hour and product: a wave of tickets must not become a wave of mail.
    key = f"tickets:{ticket.product_slug}:{now():%Y-%m-%dT%H}"
    await jobs.alert(session, key, "new_ticket", product=ticket.product_slug)
    await session.commit()
    await session.refresh(ticket)
    return ticket


@router.get("/v1/me/tickets", response_model=Page[TicketOut], tags=["Support"])
async def my_tickets(session: SessionDep, page: Paging, principal: Principal = user("support")) -> Any:
    query = select(Ticket).where(Ticket.user_id == principal.uid)
    if principal.own_products is not None:
        query = query.where(Ticket.product_slug == principal.own_products)
    return await paginate(session, query, Ticket.id, page)


@router.get("/v1/me/tickets/{ticket_id}", response_model=TicketDetail, tags=["Support"])
async def my_ticket(ticket_id: uuid.UUID, session: SessionDep, principal: Principal = user("support")) -> Any:
    ticket = await support.user_ticket(session, principal.uid, principal.own_products, ticket_id)
    messages = await session.scalars(
        select(Message)
        .where(Message.ticket_id == ticket.id, Message.internal.is_(False))
        .order_by(Message.id)
    )
    return {
        **TicketOut.model_validate(ticket).model_dump(),
        "messages": [MessageOut.model_validate(m) for m in messages],
        "attachments": [AttachmentOut.model_validate(f) for f in await _files(session, ticket)],
    }


@router.post(
    "/v1/me/tickets/{ticket_id}/messages", response_model=MessageOut, status_code=201, tags=["Support"]
)
async def reply(
    ticket_id: uuid.UUID, body: MessageIn, session: SessionDep, principal: Principal = user("support")
) -> Any:
    ratelimit.enforce(f"ticket-message:{principal.uid}", 30, 3600)
    ticket = await support.user_ticket(session, principal.uid, principal.own_products, ticket_id)
    message = await support.add_message(
        session, ticket, principal.uid, body.body, by_staff=False, internal=False
    )
    await session.commit()
    await session.refresh(message)
    return message


@router.post("/v1/me/tickets/{ticket_id}/close", status_code=204, tags=["Support"])
async def close(ticket_id: uuid.UUID, session: SessionDep, principal: Principal = user("support")) -> None:
    ticket = await support.user_ticket(session, principal.uid, principal.own_products, ticket_id)
    ticket.status, ticket.updated_at = "closed", now()
    await session.commit()


@router.post(
    "/v1/me/tickets/{ticket_id}/attachments", response_model=AttachmentOut, status_code=201, tags=["Support"]
)
async def upload(
    ticket_id: uuid.UUID,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
    principal: Principal = user("support"),
) -> Any:
    ratelimit.enforce(f"upload:{principal.uid}", 20, 3600)
    ticket = await support.user_ticket(session, principal.uid, principal.own_products, ticket_id)
    content = await file.read(support.MAX_FILE + 1)
    attachment = await support.attach(
        session, ticket, principal.uid, file.filename or "file", file.content_type or "", content
    )
    await session.commit()
    await session.refresh(attachment)
    return attachment


@router.get("/v1/me/tickets/{ticket_id}/attachments/{attachment_id}", tags=["Support"])
async def download(
    ticket_id: uuid.UUID,
    attachment_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = user("support"),
) -> Response:
    ticket = await support.user_ticket(session, principal.uid, principal.own_products, ticket_id)
    return _download(await _attachment(session, ticket, attachment_id))


# --- staff ------------------------------------------------------------------------------------------------------


async def _staff_ticket(session: SessionDep, principal: Principal, ticket_id: uuid.UUID) -> Ticket:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None or not principal.may_see(ticket.product_slug):
        raise not_found("Ticket")
    return ticket


@router.get("/v1/admin/tickets", response_model=Page[StaffTicketOut], tags=["Administration"])
async def list_tickets(
    session: SessionDep,
    page: Paging,
    status: Status | None = None,
    product: Annotated[str | None, Query(max_length=40)] = None,
    kind: Kind | None = None,
    mine: bool = False,
    q: Annotated[str | None, Query(min_length=2, max_length=80, description="Subject or number")] = None,
    principal: Principal = staff("support"),
) -> Any:
    query = select(Ticket)
    if principal.staff_products is not None:
        query = query.where(Ticket.product_slug.in_(principal.staff_products))
    if status:
        query = query.where(Ticket.status == status)
    if product:
        query = query.where(Ticket.product_slug == product)
    if kind:
        query = query.where(Ticket.kind == kind)
    if mine:
        query = query.where(Ticket.assignee_id == principal.uid)
    if q:
        matches = [Ticket.subject.icontains(q, autoescape=True)]
        if q.isascii() and q.isdigit() and len(q) < 16:
            matches.append(Ticket.number == int(q))
        query = query.where(or_(*matches))
    return await paginate(session, query, Ticket.id, page)


@router.get("/v1/admin/tickets/{ticket_id}", response_model=StaffTicketDetail, tags=["Administration"])
async def read_ticket(
    ticket_id: uuid.UUID, session: SessionDep, principal: Principal = staff("support")
) -> Any:
    ticket = await _staff_ticket(session, principal, ticket_id)
    messages = await session.scalars(
        select(Message).where(Message.ticket_id == ticket.id).order_by(Message.id)
    )
    names = await identity.names(session, {ticket.user_id})
    return {
        **StaffTicketOut.model_validate(ticket).model_dump(),
        "user_name": names.get(ticket.user_id, ""),
        "messages": [StaffMessageOut.model_validate(m) for m in messages],
        "attachments": [AttachmentOut.model_validate(f) for f in await _files(session, ticket)],
    }


@router.post(
    "/v1/admin/tickets/{ticket_id}/messages",
    response_model=StaffMessageOut,
    status_code=201,
    tags=["Administration"],
)
async def staff_reply(
    ticket_id: uuid.UUID,
    body: StaffMessageIn,
    session: SessionDep,
    principal: Principal = staff("support"),
) -> Any:
    ticket = await _staff_ticket(session, principal, ticket_id)
    message = await support.add_message(
        session, ticket, principal.uid, body.body, by_staff=True, internal=body.internal
    )
    await session.commit()
    await session.refresh(message)
    return message


@router.patch("/v1/admin/tickets/{ticket_id}", response_model=StaffTicketOut, tags=["Administration"])
async def update_ticket(
    ticket_id: uuid.UUID,
    body: StaffTicketUpdate,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("support"),
) -> Any:
    ticket = await _staff_ticket(session, principal, ticket_id)
    if body.status:
        ticket.status = body.status
    if body.priority:
        ticket.priority = body.priority
    if body.category:
        if await session.get(Category, body.category) is None:
            raise not_found("Category")
        ticket.category_slug = body.category
    if body.assign_to_me is not None:
        ticket.assignee_id = principal.uid if body.assign_to_me else None
    ticket.updated_at = now()
    audit(
        session,
        request,
        principal,
        "ticket.updated",
        "ticket",
        ticket_id,
        **body.model_dump(exclude_none=True),
    )
    await session.commit()
    return ticket


@router.get("/v1/admin/tickets/{ticket_id}/attachments/{attachment_id}", tags=["Administration"])
async def staff_download(
    ticket_id: uuid.UUID,
    attachment_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("support"),
) -> Response:
    ticket = await _staff_ticket(session, principal, ticket_id)
    attachment = await _attachment(session, ticket, attachment_id)
    audit(session, request, principal, "attachment.downloaded", "ticket", ticket_id, file=str(attachment_id))
    await session.commit()
    return _download(attachment)


@router.put("/v1/admin/support/categories/{slug}", status_code=204, tags=["Administration"])
async def put_category(
    slug: str,
    body: CategoryIn,
    request: Request,
    session: SessionDep,
    principal: Principal = staff("admin"),
) -> None:
    if principal.staff_products is not None:
        raise forbidden("This needs a role on the whole platform", "missing_role")
    category = await session.get(Category, slug)
    if category is None:
        session.add(Category(slug=slug[:40], **body.model_dump()))
    else:
        category.name_fa, category.name_en, category.active = body.name_fa, body.name_en, body.active
    audit(session, request, principal, "support_category.saved", "support_category", slug[:40])
    await session.commit()
