"""Bounces and complaints. Sending on to dead or annoyed addresses ruins the delivery of everybody's mail."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError, invalid, not_found
from wanger_platform.core.security import keyed_hash, keyed_hashes, same
from wanger_platform.modules.notifications.models import MailBlock

# Sign-up and password mail tries a bounced address again after this: mailboxes get repaired.
ACCOUNT_MAIL_PAUSE = timedelta(days=7)
KEEP = timedelta(days=180)
_BREVO = {"hard_bounce": "bounced", "invalid_email": "bounced", "blocked": "bounced", "spam": "complained"}


def _svix_ok(headers: Mapping[str, str], body: bytes, secret: str) -> bool:
    """Resend signs with Svix: HMAC-SHA-256 over `id.timestamp.body`, base64, possibly several signatures."""
    message_id, sent, given = (headers.get(f"svix-{name}", "") for name in ("id", "timestamp", "signature"))
    if not message_id or not sent.isdigit() or abs(time.time() - int(sent)) > 300:
        return False
    key = base64.b64decode(secret.removeprefix("whsec_"))
    digest = hmac.new(key, f"{message_id}.{sent}.".encode() + body, hashlib.sha256).digest()
    wanted = base64.b64encode(digest).decode()
    return any(same(part.removeprefix("v1,"), wanted) for part in given.split(" ") if part.startswith("v1,"))


def _brevo_ok(headers: Mapping[str, str], secret: str) -> bool:
    """Brevo does not sign. It sends a fixed credential: a bearer token, or name and password from the URL."""
    basic = base64.b64encode(f"wanger:{secret}".encode()).decode()
    given = headers.get("authorization", "")
    return same(given, f"Bearer {secret}") or same(given, f"Basic {basic}")


def read(provider: str, headers: Mapping[str, str], body: bytes) -> list[tuple[str, str]]:
    """Verified (address, reason) pairs; empty for events that do not matter here."""
    settings = get_settings()
    secret = settings.email_webhook_secret.get_secret_value()
    if not secret or provider != settings.email_provider or provider not in ("resend", "brevo"):
        raise not_found("Provider")
    try:
        genuine = _svix_ok(headers, body, secret) if provider == "resend" else _brevo_ok(headers, secret)
    except ValueError:  # the configured secret is not base64
        genuine = False
    if not genuine:
        raise AppError(401, "invalid_signature", "The signature is not valid")
    try:
        event: Any = json.loads(body)
        if provider == "brevo":
            reason, addresses = _BREVO.get(str(event.get("event"))), [event.get("email")]
        else:
            data = event.get("data") or {}
            addresses = data.get("to") or []
            addresses = [addresses] if isinstance(addresses, str) else addresses
            kind = str((data.get("bounce") or {}).get("type", "")).lower()
            passing = kind in ("transient", "temporary", "undetermined")
            reason = {"email.bounced": None if passing else "bounced", "email.complained": "complained"}.get(
                str(event.get("type"))
            )
    except (ValueError, AttributeError) as exc:
        raise invalid("invalid_event", "The event cannot be read") from exc
    return [(a, reason) for a in addresses if isinstance(a, str) and "@" in a] if reason else []


async def block(session: AsyncSession, address: str, reason: str) -> None:
    values = {"reason": reason, "created_at": now()}
    await session.execute(
        insert(MailBlock)
        .values(address_hash=keyed_hash("mail", address.strip().lower()), **values)
        .on_conflict_do_update(index_elements=["address_hash"], set_=values)
    )


async def find(session: AsyncSession, address: str) -> MailBlock | None:
    hashes = keyed_hashes("mail", address.lower())
    return (
        await session.scalars(select(MailBlock).where(MailBlock.address_hash.in_(hashes)).limit(1))
    ).first()


async def unblock(session: AsyncSession, address: str) -> None:
    hashes = keyed_hashes("mail", address.lower())
    await session.execute(delete(MailBlock).where(MailBlock.address_hash.in_(hashes)))
