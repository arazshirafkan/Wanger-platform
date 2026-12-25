from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, lifecycle
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import conflict, invalid, not_found
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.support.models import Attachment, Category, Message, Ticket

MAX_FILE = 2 * 1024 * 1024
MAX_FILES = 5
MAX_OPEN = 20

# The declared type is not trusted: the content must start with the type's signature.
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
    "application/pdf": (b"%PDF-",),
}


def file_type(content: bytes, declared: str) -> str:
    if declared == "text/plain":
        try:
            if "\x00" not in content.decode("utf-8"):
                return declared
        except UnicodeDecodeError:
            pass
    elif content.startswith(_SIGNATURES.get(declared, ())) and (
        declared != "image/webp" or content[8:12] == b"WEBP"
    ):
        return declared
    raise invalid("unsupported_file", "Send a PNG, JPEG, WebP, PDF or UTF-8 text file")


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w.\- ]", "_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    return cleaned[-120:] or "file"


async def open_ticket(
    session: AsyncSession,
    user_id: uuid.UUID,
    product: str,
    *,
    kind: str,
    category: str | None,
    subject: str,
    body: str,
) -> Ticket:
    await connect.get_product(session, product)
    if category is not None:
        found = await session.get(Category, category)
        if found is None or not found.active:
            raise invalid("unknown_category", "This category does not exist")
    running = await session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.user_id == user_id, Ticket.status != "closed")
    )
    if (running or 0) >= MAX_OPEN:
        raise conflict("too_many_tickets", "Close an older ticket first")
    ticket = Ticket(user_id=user_id, product_slug=product, kind=kind, category_slug=category, subject=subject)
    session.add(ticket)
    await session.flush()
    session.add(Message(ticket_id=ticket.id, author_kind="user", author_id=user_id, body=body))
    await jobs.enqueue(
        session,
        "connect.publish_event",
        {
            "product": product,
            "type": "ticket.created",
            "data": {"ticket_id": str(ticket.id), "number": ticket.number, "kind": kind},
        },
    )
    return ticket


async def add_message(
    session: AsyncSession, ticket: Ticket, author_id: uuid.UUID, body: str, *, by_staff: bool, internal: bool
) -> Message:
    if ticket.status == "closed" and not internal:
        raise conflict("ticket_closed", "This ticket is closed; open a new one")
    message = Message(
        ticket_id=ticket.id,
        author_kind="staff" if by_staff else "user",
        author_id=author_id,
        internal=internal,
        body=body,
    )
    session.add(message)
    ticket.updated_at = now()
    if not internal:
        ticket.status = "waiting_for_user" if by_staff else "open"
    if by_staff and not internal:
        await jobs.enqueue(
            session,
            "notifications.platform_event",
            {
                "user_id": str(ticket.user_id),
                "event": "support.reply",
                # The text of the reply stays out of e-mail and push messages.
                "values": {"number": ticket.number},
                "link": f"{get_settings().dashboard_url}/tickets/{ticket.id}",
            },
        )
    await session.flush()
    return message


async def attach(
    session: AsyncSession, ticket: Ticket, user_id: uuid.UUID, name: str, declared: str, content: bytes
) -> Attachment:
    if ticket.status == "closed":
        raise conflict("ticket_closed", "This ticket is closed; open a new one")
    if not content or len(content) > MAX_FILE:
        raise invalid("file_size", "A file must have between 1 byte and 2 MB")
    media_type = file_type(content, declared)
    await session.execute(select(Ticket.id).where(Ticket.id == ticket.id).with_for_update())
    count = await session.scalar(
        select(func.count()).select_from(Attachment).where(Attachment.ticket_id == ticket.id)
    )
    if (count or 0) >= MAX_FILES:
        raise conflict("too_many_files", f"A ticket can have {MAX_FILES} files")
    attachment = Attachment(
        ticket_id=ticket.id,
        uploaded_by=user_id,
        filename=safe_name(name),
        media_type=media_type,
        size=len(content),
        content=content,
    )
    session.add(attachment)
    await session.flush()
    return attachment


async def user_ticket(
    session: AsyncSession, user_id: uuid.UUID, product: str | None, ticket_id: uuid.UUID
) -> Ticket:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None or ticket.user_id != user_id or product not in (None, ticket.product_slug):
        raise not_found("Ticket")
    return ticket


async def _export(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    result = []
    for ticket in (await session.scalars(select(Ticket).where(Ticket.user_id == user_id))).all():
        messages = await session.scalars(
            select(Message)
            .where(Message.ticket_id == ticket.id, Message.internal.is_(False))
            .order_by(Message.id)
        )
        files = await session.scalars(select(Attachment).where(Attachment.ticket_id == ticket.id))
        result.append(
            {
                "number": ticket.number,
                "product": ticket.product_slug,
                "subject": ticket.subject,
                "status": ticket.status,
                "messages": [{"from": m.author_kind, "at": m.created_at, "text": m.body} for m in messages],
                "files": [{"name": f.filename, "size": f.size} for f in files],
            }
        )
    return result


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(Ticket).where(Ticket.user_id == user_id))
    await session.execute(update(Ticket).where(Ticket.assignee_id == user_id).values(assignee_id=None))


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    await session.execute(update(Ticket).where(Ticket.user_id == source).values(user_id=target))
    await session.execute(update(Message).where(Message.author_id == source).values(author_id=target))


lifecycle.register("support", erase=_erase, export=_export, merge=_merge)


@jobs.handler("support.cleanup", every=timedelta(days=1))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    moment = now()
    await session.execute(
        update(Ticket)
        .where(
            Ticket.status.in_(("waiting_for_user", "resolved")),
            Ticket.updated_at < moment - timedelta(days=14),
        )
        .values(status="closed")
    )
    await session.execute(
        delete(Ticket).where(Ticket.status == "closed", Ticket.updated_at < moment - timedelta(days=730))
    )
