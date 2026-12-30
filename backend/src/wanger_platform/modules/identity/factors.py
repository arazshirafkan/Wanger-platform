"""Wanger ID's own second factor: codes from an authenticator app (RFC 6238) and recovery codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
import uuid
from datetime import timedelta
from urllib.parse import quote, urlencode

import segno
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.clock import now
from wanger_platform.core.errors import AppError, conflict, invalid
from wanger_platform.core.security import decrypt, encrypt, hash_token
from wanger_platform.modules.identity import throttle
from wanger_platform.modules.identity.models import RecoveryCode, SecondFactor, User

STEP = 30
RECOVERY_CODES = 10
METHOD = "totp"


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret)
    digest = hmac.new(
        key, struct.pack(">Q", step), hashlib.sha1
    ).digest()  # what every authenticator app expects
    offset = digest[-1] & 15
    return f"{(int.from_bytes(digest[offset : offset + 4]) & 0x7FFFFFFF) % 1_000_000:06d}"


def _digits(code: str) -> str:
    """People type spaces, and Persian keyboards type Persian digits."""
    code = "".join(code.split())
    return "".join(str(int(c)) for c in code) if code.isdecimal() else ""


def _matching_step(secret: str, code: str) -> int | None:
    """One step before and after: phones do not keep perfect time."""
    current = int(time.time()) // STEP
    code = _digits(code)
    return next(
        (s for s in (current, current - 1, current + 1) if hmac.compare_digest(totp(secret, s), code)), None
    )


async def active(session: AsyncSession, user_id: uuid.UUID) -> bool:
    query = select(SecondFactor.user_id).where(
        SecondFactor.user_id == user_id, SecondFactor.confirmed_at.is_not(None)
    )
    return await session.scalar(query) is not None


async def recovery_left(session: AsyncSession, user_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).where(RecoveryCode.user_id == user_id)) or 0


async def start(session: AsyncSession, user: User) -> tuple[str, str]:
    """A new secret, as text and as a QR picture (data URI). It counts once `confirm` has seen a code."""
    if await active(session, user.id):
        raise conflict("factor_exists", "Two-step verification is already on")
    begun = await session.get(SecondFactor, user.id)
    if begun is not None and begun.created_at > now() - timedelta(minutes=10):
        secret = decrypt(begun.secret_encrypted)  # after a mistyped code the app's entry stays right
    else:
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        await remove(session, user.id)
        session.add(SecondFactor(user_id=user.id, secret_encrypted=encrypt(secret), last_step=0))
    label = quote(f"Wanger:{user.email or user.id}")
    uri = f"otpauth://totp/{label}?{urlencode({'secret': secret, 'issuer': 'Wanger'})}"
    return secret, segno.make(uri, error="m").svg_data_uri(scale=5, border=3)


async def confirm(session: AsyncSession, user: User, code: str) -> list[str]:
    factor = await session.get(SecondFactor, user.id, with_for_update=True)
    if factor is None or factor.confirmed_at is not None:
        raise invalid("factor_not_started", "Start two-step verification again")
    step = _matching_step(decrypt(factor.secret_encrypted), code)
    if step is None:
        raise invalid("wrong_code", "This code is not correct")
    factor.confirmed_at, factor.last_step = now(), step
    codes = [f"{raw[:5]}-{raw[5:]}" for raw in (secrets.token_hex(5) for _ in range(RECOVERY_CODES))]
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    session.add_all([RecoveryCode(code_hash=_recovery_hash(user.id, c), user_id=user.id) for c in codes])
    return codes


def _recovery_hash(user_id: uuid.UUID, code: str) -> str:
    return hash_token(f"recovery:{user_id}:{code.strip().lower().replace('-', '')}")


async def check(session: AsyncSession, user_id: uuid.UUID, code: str, ip: str) -> str:
    """Accept a code once. Returns which kind it was. Wrong codes are counted in the database, like passwords."""
    account = f"totp:{user_id}"
    await throttle.check(session, account, ip)
    factor = await session.get(SecondFactor, user_id)
    if factor is not None and factor.confirmed_at is not None:
        step = _matching_step(decrypt(factor.secret_encrypted), code)
        if step is not None:
            used = (
                update(SecondFactor)
                .where(SecondFactor.user_id == user_id, SecondFactor.last_step < step)
                .values(last_step=step)
                .returning(SecondFactor.user_id)
            )
            if await session.scalar(used) is not None:
                await throttle.succeed(session, account, ip)
                return "totp"
        recovery = delete(RecoveryCode).where(RecoveryCode.code_hash == _recovery_hash(user_id, code))
        if await session.scalar(recovery.returning(RecoveryCode.user_id)) is not None:
            await throttle.succeed(session, account, ip)
            return "recovery"
    await throttle.fail(session, account, ip)
    await session.commit()  # the failure must be counted although the request fails
    raise AppError(401, "wrong_code", "This code is not correct")


async def remove(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(SecondFactor).where(SecondFactor.user_id == user_id))
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
