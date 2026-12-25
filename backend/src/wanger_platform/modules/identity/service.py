"""Accounts, sessions, memberships, consent and roles."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core import jobs, lifecycle
from wanger_platform.core.clock import now
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError, conflict, forbidden, invalid, not_found
from wanger_platform.core.http import ip_prefix
from wanger_platform.core.models import AuditEntry, AuditNote, Job
from wanger_platform.core.principal import Principal
from wanger_platform.core.security import (
    encrypt,
    hash_password,
    hash_token,
    new_token,
    password_needs_rehash,
    verify_password,
)
from wanger_platform.modules.identity import factors, throttle
from wanger_platform.modules.identity.google import GoogleProfile
from wanger_platform.modules.identity.models import (
    AuthorizationCode,
    Consent,
    Identity,
    KnownDevice,
    LoginThrottle,
    Membership,
    OneTimeToken,
    RefreshToken,
    RoleAssignment,
    SecurityEvent,
    Session,
    User,
)

POLICY_VERSION = "2026-12"
REAUTH_WINDOW = timedelta(minutes=10)
TOKEN_LIFETIMES = {
    "verify_email": timedelta(hours=24),
    "reset_password": timedelta(minutes=30),
    "link_telegram": timedelta(minutes=10),
}
_COMMON = {"password12", "password123", "1234567890", "qwertyuiop", "iloveyou12", "0987654321", "1q2w3e4r5t"}


@dataclass(frozen=True)
class Device:
    ip: str
    user_agent: str
    # The browser's long-lived random cookie, and the one that replaces it at this sign-in. A copied or planted
    # cookie is therefore only good until the next one.
    cookie: str = ""
    next_cookie: str = ""

    @property
    def summary(self) -> str:
        """Fixed words only: the raw text is chosen by whoever signs in and must not reach a mail."""
        systems = ("iPhone", "iPad", "Android", "Windows", "Mac OS", "Linux")
        browsers = {
            "Edg/": "Edge",
            "OPR/": "Opera",
            "Firefox/": "Firefox",
            "Chrome/": "Chrome",
            "Safari/": "Safari",
        }
        system = next((s for s in systems if s in self.user_agent), "?")
        return f"{next((b for mark, b in browsers.items() if mark in self.user_agent), '?')} · {system}"

    @property
    def fields(self) -> dict[str, str]:
        return {"ip_prefix": ip_prefix(self.ip), "user_agent": self.user_agent[:200]}


def record(
    session: AsyncSession, user_id: uuid.UUID, kind: str, device: Device | None, **details: Any
) -> None:
    session.add(
        SecurityEvent(user_id=user_id, kind=kind, details=details, **(device.fields if device else {}))
    )


async def system_mail(session: AsyncSession, user: User, template: str, **values: str) -> None:
    """Handed over as a job; the notifications module delivers it. Links are encrypted while they wait."""
    if user.email:
        await jobs.enqueue(
            session,
            "notifications.system_mail",
            {
                "to": user.email,
                "template": template,
                "locale": user.locale,
                "values": encrypt(json.dumps(values)),
            },
        )


# --- passwords and one-time tokens -----------------------------------------------------------------------------


def check_password_rules(password: str, email: str) -> None:
    if not 10 <= len(password) <= 128:
        raise invalid("weak_password", "The password must have 10 to 128 characters")
    lowered = password.lower()
    if lowered in _COMMON or len(set(password)) < 5 or lowered in (email, email.split("@")[0]):
        raise invalid("weak_password", "This password is too easy to guess")


async def issue_token(session: AsyncSession, user_id: uuid.UUID, purpose: str) -> str:
    """Only the newest token of a kind is valid."""
    await session.execute(
        delete(OneTimeToken).where(OneTimeToken.user_id == user_id, OneTimeToken.purpose == purpose)
    )
    if purpose == "link_telegram":  # typed or tapped inside Telegram: short, but 60 bits and 10 minutes
        raw = uuid.uuid4().hex[:15].upper()
    else:
        raw = new_token()
    session.add(
        OneTimeToken(
            token_hash=hash_token(f"{purpose}:{raw}"),
            user_id=user_id,
            purpose=purpose,
            expires_at=now() + TOKEN_LIFETIMES[purpose],
        )
    )
    return raw


async def redeem_token(session: AsyncSession, raw: str, purpose: str) -> uuid.UUID | None:
    user_id: uuid.UUID | None = await session.scalar(
        delete(OneTimeToken)
        .where(
            OneTimeToken.token_hash == hash_token(f"{purpose}:{raw}"),
            OneTimeToken.purpose == purpose,
            OneTimeToken.expires_at > now(),
        )
        .returning(OneTimeToken.user_id)
    )
    return user_id


def _link(path: str, token: str) -> str:
    return f"{get_settings().public_url}{path}?token={token}"


async def register(session: AsyncSession, email: str, password: str, name: str, locale: str) -> None:
    """Says nothing about whether the address already has an account; its owner learns it by e-mail."""
    email = email.lower()
    check_password_rules(password, email)
    digest = hash_password(password)
    user = await session.scalar(select(User).where(User.email == email))
    if user is not None and user.email_verified_at is not None:
        await system_mail(session, user, "already_registered", link=f"{get_settings().public_url}/login")
        return
    if user is None:
        user = User(email=email, display_name=name.strip()[:120], locale=locale)
        session.add(user)
    # An unverified account belongs to nobody yet: the latest registration defines it.
    user.password_hash, user.display_name, user.locale = digest, name.strip()[:120], locale
    await session.flush()
    token = await issue_token(session, user.id, "verify_email")
    await system_mail(session, user, "verify_email", link=_link("/verify-email", token))


async def verify_email(session: AsyncSession, token: str) -> None:
    user_id = await redeem_token(session, token, "verify_email")
    user = await session.get(User, user_id) if user_id else None
    if user is None:
        raise invalid("invalid_link", "This link is not valid any more")
    user.email_verified_at = user.email_verified_at or now()
    record(session, user.id, "email_verified", None)


async def request_reset(session: AsyncSession, email: str) -> None:
    user = await session.scalar(select(User).where(User.email == email.lower(), User.status == "active"))
    if user is not None and user.email_verified_at is not None:
        token = await issue_token(session, user.id, "reset_password")
        await system_mail(session, user, "reset_password", link=_link("/reset-password", token))


async def reset_password(session: AsyncSession, token: str, password: str, device: Device) -> None:
    user_id = await redeem_token(session, token, "reset_password")
    user = await session.get(User, user_id) if user_id else None
    if user is None:
        raise invalid("invalid_link", "This link is not valid any more")
    check_password_rules(password, user.email or "")
    user.password_hash = hash_password(password)
    await revoke_sessions(session, user.id)
    record(session, user.id, "password_changed", device)
    await system_mail(session, user, "password_changed")


async def password_login(session: AsyncSession, email: str, password: str, device: Device) -> User:
    """Checks the password only. The caller asks for the second factor, if there is one, and opens the session."""
    email = email.lower()
    await throttle.check(session, email, device.ip)
    user = await session.scalar(select(User).where(User.email == email))
    if not verify_password(user.password_hash if user else None, password) or user is None:
        await throttle.fail(session, email, device.ip)
        if user is not None:
            record(session, user.id, "login_failed", device)
        await session.commit()  # the failure must be counted although the request fails
        raise AppError(401, "invalid_login", "The e-mail or password is wrong")
    if user.email_verified_at is None:
        token = await issue_token(session, user.id, "verify_email")
        await system_mail(session, user, "verify_email", link=_link("/verify-email", token))
        await session.commit()
        raise forbidden("Confirm your e-mail address first; we sent you a new link", "email_not_verified")
    await throttle.succeed(session, email, device.ip)
    if user.password_hash and password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


async def google_login(session: AsyncSession, profile: GoogleProfile, locale: str, device: Device) -> User:
    identity = await session.scalar(
        select(Identity).where(Identity.provider == "google", Identity.external_id == profile.subject)
    )
    if identity is not None:
        user = await session.get_one(User, identity.user_id)
    else:
        if not profile.email or not profile.email_verified:
            raise forbidden("Google has not verified this e-mail address", "email_not_verified")
        found = await session.scalar(select(User).where(User.email == profile.email))
        if found is None:
            user = User(
                email=profile.email, email_verified_at=now(), display_name=profile.name, locale=locale
            )
            session.add(user)
            await session.flush()
        else:
            user = found
            if user.email_verified_at is None:
                # Whoever registered this address never proved it was theirs (account pre-hijacking).
                user.password_hash, user.email_verified_at = None, now()
                await revoke_sessions(session, user.id)
            other = await session.scalar(
                select(Identity).where(Identity.user_id == user.id, Identity.provider == "google")
            )
            if other is not None:
                raise conflict("google_account_conflict", "Another Google account is linked to this address")
        session.add(Identity(user_id=user.id, provider="google", external_id=profile.subject))
        record(session, user.id, "google_linked", device)
    return user


# --- sessions ---------------------------------------------------------------------------------------------------


async def open_session(session: AsyncSession, user: User, method: str, device: Device) -> str:
    if user.status != "active":
        raise forbidden("This account is suspended", "account_suspended")
    raw = new_token("wss_")
    moment = now()
    session.add(
        Session(
            user_id=user.id,
            token_hash=hash_token(raw),
            auth_method=method,
            auth_time=moment,
            expires_at=moment + timedelta(days=get_settings().session_days),
            **device.fields,
        )
    )
    record(session, user.id, "login", device, method=method)
    await _recognise(session, user, device)
    if user.email in {e.lower() for e in get_settings().owner_emails} and user.email_verified_at:
        await session.execute(
            insert(RoleAssignment)
            .values(id=uuid.uuid4(), user_id=user.id, role="owner")
            .on_conflict_do_nothing()
        )
    return raw


async def _recognise(session: AsyncSession, user: User, device: Device) -> None:
    """Mail the owner when a browser signs in that this account has never seen. The first one is no news."""
    if not device.next_cookie:
        return
    known = await session.scalar(
        update(KnownDevice)
        .where(KnownDevice.user_id == user.id, KnownDevice.token_hash == hash_token(device.cookie))
        .values(token_hash=hash_token(device.next_cookie), last_seen_at=now())
        .returning(KnownDevice.user_id)
    )
    if known is not None:
        return
    earlier = await session.scalar(select(KnownDevice.user_id).where(KnownDevice.user_id == user.id).limit(1))
    await session.execute(
        insert(KnownDevice)
        .values(user_id=user.id, token_hash=hash_token(device.next_cookie))
        .on_conflict_do_nothing()
    )
    if earlier is not None:
        record(session, user.id, "new_device", device)
        await system_mail(
            session,
            user,
            "new_device",
            device=device.summary,
            network=ip_prefix(device.ip) or "?",
            time=now().strftime("%Y-%m-%d %H:%M UTC"),
            link=f"{get_settings().public_url}/account",
        )


def _live(moment: datetime) -> Any:
    return (Session.revoked_at.is_(None)) & (Session.expires_at > moment) & (User.status == "active")


async def session_by_token(session: AsyncSession, raw: str) -> tuple[Session, User] | None:
    return await _session_where(session, Session.token_hash == hash_token(raw))


async def session_by_id(session: AsyncSession, session_id: uuid.UUID) -> tuple[Session, User] | None:
    return await _session_where(session, Session.id == session_id)


async def _session_where(session: AsyncSession, condition: Any) -> tuple[Session, User] | None:
    moment = now()
    row = (
        await session.execute(
            select(Session, User).join(User, User.id == Session.user_id).where(condition, _live(moment))
        )
    ).first()
    if row is None:
        return None
    if row[0].last_seen_at < moment - timedelta(minutes=15):  # at most one write per quarter of an hour
        await session.execute(update(Session).where(Session.id == row[0].id).values(last_seen_at=moment))
        await session.commit()
    return row[0], row[1]


async def revoke_sessions(
    session: AsyncSession, user_id: uuid.UUID, *, only: uuid.UUID | None = None, keep: uuid.UUID | None = None
) -> int:
    query = update(Session).where(Session.user_id == user_id, Session.revoked_at.is_(None))
    if only is not None:
        query = query.where(Session.id == only)
    if keep is not None:
        query = query.where(Session.id != keep)
    revoked = (await session.scalars(query.values(revoked_at=now()).returning(Session.id))).all()
    if revoked:
        await session.execute(
            update(RefreshToken)
            .where(RefreshToken.session_id.in_(revoked), RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now())
        )
    return len(revoked)


async def active_sessions(session: AsyncSession, user_id: uuid.UUID) -> list[Session]:
    query = (
        select(Session)
        .where(Session.user_id == user_id, Session.revoked_at.is_(None), Session.expires_at > now())
        .order_by(Session.last_seen_at.desc())
        .limit(50)
    )
    return list((await session.scalars(query)).all())


def require_recent_login(auth_time: datetime | None) -> None:
    if auth_time is None or now() - auth_time > REAUTH_WINDOW:
        raise forbidden("Sign in again to confirm this action", "reauthentication_required")


# --- memberships ------------------------------------------------------------------------------------------------


async def join_product(session: AsyncSession, user_id: uuid.UUID, product: str) -> None:
    await session.execute(
        insert(Membership).values(user_id=user_id, product_slug=product).on_conflict_do_nothing()
    )
    if await session.scalar(
        select(Membership.blocked).where(Membership.user_id == user_id, Membership.product_slug == product)
    ):
        raise forbidden("Your access to this product is blocked", "product_access_blocked")


async def member(session: AsyncSession, user_id: uuid.UUID, product: str) -> User:
    """The user, if a service of `product` may act on them. Strangers look exactly like missing users."""
    user = await session.scalar(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            User.id == user_id,
            User.status == "active",
            Membership.product_slug == product,
            Membership.blocked.is_(False),
        )
    )
    if user is None:
        raise not_found("User")
    return user


async def sync_telegram_user(
    session: AsyncSession, product: str, telegram_id: int, name: str, locale: str
) -> User:
    lookup = (
        select(User)
        .join(Identity, Identity.user_id == User.id)
        .where(Identity.provider == "telegram", Identity.external_id == str(telegram_id))
    )
    user = await session.scalar(lookup)
    if user is None:
        user = User(display_name=name.strip()[:120], locale=locale)
        async with session.begin_nested() as savepoint:
            session.add(user)
            await session.flush()
            inserted = await session.scalar(
                insert(Identity)
                .values(id=uuid.uuid4(), user_id=user.id, provider="telegram", external_id=str(telegram_id))
                .on_conflict_do_nothing()
                .returning(Identity.id)
            )
            if inserted is None:  # another request created the same user a moment ago
                await savepoint.rollback()
        if inserted is None:
            user = (await session.scalars(lookup)).one()
    if user.status != "active":
        raise forbidden("This account is suspended", "account_suspended")
    await join_product(session, user.id, product)
    return user


async def link_telegram(session: AsyncSession, product: str, telegram_id: int, code: str) -> User:
    target_id = await redeem_token(session, code.strip().upper(), "link_telegram")
    if target_id is None:
        raise invalid("invalid_code", "This code is not valid any more")
    target = await session.get_one(User, target_id)
    owned = await session.scalar(
        select(Identity).where(Identity.user_id == target.id, Identity.provider == "telegram")
    )
    if owned is not None and owned.external_id != str(telegram_id):
        raise conflict("telegram_already_linked", "Another Telegram account is linked to this Wanger ID")
    current = await session.scalar(
        select(Identity).where(Identity.provider == "telegram", Identity.external_id == str(telegram_id))
    )
    if current is not None and current.user_id != target.id:
        source = await session.get_one(User, current.user_id)
        others = await session.scalar(
            select(func.count()).select_from(Identity).where(Identity.user_id == source.id)
        )
        if source.email is not None or others != 1:
            raise conflict("telegram_in_use", "This Telegram account belongs to another Wanger ID")
        # The Telegram-only profile becomes part of the full account, with its credits, tickets and history.
        await lifecycle.merge_users(session, source.id, target.id)
        await session.delete(source)
        await session.flush()
        current = None
    if current is None and owned is None:
        session.add(Identity(user_id=target.id, provider="telegram", external_id=str(telegram_id)))
    await join_product(session, target.id, product)
    record(session, target.id, "telegram_linked", None, product=product)
    return target


async def unlink(session: AsyncSession, user: User, provider: str) -> None:
    identities = (await session.scalars(select(Identity).where(Identity.user_id == user.id))).all()
    chosen = next((i for i in identities if i.provider == provider), None)
    if chosen is None:
        raise not_found("Identity")
    if provider == "google" and not user.password_hash:
        raise conflict("last_login_method", "Set a password before removing Google sign-in")
    await session.delete(chosen)
    record(session, user.id, f"{provider}_unlinked", None)


# --- consent and roles ------------------------------------------------------------------------------------------


async def consents(session: AsyncSession, user_id: uuid.UUID) -> dict[str, bool]:
    """No choice means no."""
    rows = await session.execute(
        select(Consent.purpose, Consent.granted)
        .where(Consent.user_id == user_id)
        .ext(distinct_on(Consent.purpose))
        .order_by(Consent.purpose, Consent.id.desc())
    )
    return {"analytics": False, "marketing": False} | {purpose: granted for purpose, granted in rows}


async def set_consent(session: AsyncSession, user_id: uuid.UUID, purpose: str, granted: bool) -> None:
    if (await consents(session, user_id))[purpose] != granted:
        session.add(Consent(user_id=user_id, purpose=purpose, granted=granted, policy_version=POLICY_VERSION))
        if purpose == "analytics" and not granted:
            await jobs.enqueue(session, "analytics.forget", {"user_id": str(user_id)})


async def roles_of(session: AsyncSession, user_id: uuid.UUID) -> list[RoleAssignment]:
    return list(
        (await session.scalars(select(RoleAssignment).where(RoleAssignment.user_id == user_id))).all()
    )


_IMPLIES = {"owner": {"owner", "admin", "support", "analyst"}, "admin": {"admin", "support", "analyst"}}


async def staff_access(session: AsyncSession, principal: Principal, wanted: frozenset[str]) -> Principal:
    strong = set(principal.auth_method.split("+")) & set(get_settings().admin_login_methods)
    if not strong and get_settings().is_deployed:
        raise forbidden(
            "Switch on two-step verification on your account page to use administration",
            "stronger_login_required",
        )
    matching = [r for r in await roles_of(session, principal.uid) if _IMPLIES.get(r.role, {r.role}) & wanted]
    if not matching:
        raise forbidden("Your account does not have the required role", "missing_role")
    everywhere = any(r.product_slug is None for r in matching)
    products = None if everywhere else frozenset(r.product_slug for r in matching if r.product_slug)
    return replace(principal, staff_products=products)


async def staff_with(session: AsyncSession, roles: tuple[str, ...], product: str | None) -> list[User]:
    """Active people with one of these roles, for the whole platform or for this product."""
    everywhere = RoleAssignment.product_slug.is_(None)
    query = (
        select(User)
        .where(
            User.status == "active",
            User.id.in_(
                select(RoleAssignment.user_id).where(
                    RoleAssignment.role.in_(roles),
                    everywhere
                    if product is None
                    else or_(everywhere, RoleAssignment.product_slug == product),
                )
            ),
        )
        .order_by(User.id)
        .limit(20)
    )
    return list((await session.scalars(query)).all())


async def reset_second_factor(session: AsyncSession, user: User) -> None:
    """For somebody who lost the phone and the recovery codes. Whoever calls this has checked who is asking."""
    await factors.remove(session, user.id)
    await revoke_sessions(session, user.id)
    record(session, user.id, "second_factor_reset", None)
    await system_mail(session, user, "second_factor_off", link=f"{get_settings().public_url}/account")


async def set_role(session: AsyncSession, user_id: uuid.UUID, role: str, product: str | None) -> None:
    await session.execute(
        insert(RoleAssignment)
        .values(id=uuid.uuid4(), user_id=user_id, role=role, product_slug=product)
        .on_conflict_do_nothing()
    )


async def drop_role(session: AsyncSession, user_id: uuid.UUID, role: str, product: str | None) -> None:
    if role == "owner":
        # Lock all owner rows so that two owners cannot remove each other at the same time.
        owners = (
            await session.scalars(
                select(RoleAssignment.user_id).where(RoleAssignment.role == "owner").with_for_update()
            )
        ).all()
        if list(owners) == [user_id]:
            raise conflict("last_owner", "The platform must keep at least one owner")
    await session.execute(
        delete(RoleAssignment).where(
            RoleAssignment.user_id == user_id,
            RoleAssignment.role == role,
            RoleAssignment.product_slug.is_not_distinct_from(product),
        )
    )


# --- lifecycle --------------------------------------------------------------------------------------------------


async def delete_account(session: AsyncSession, user_id: uuid.UUID) -> None:
    user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise not_found("User")
    roles = await roles_of(session, user_id)
    if any(r.role == "owner" for r in roles):
        await drop_role(session, user_id, "owner", None)
    await system_mail(session, user, "account_deleted")
    products = (
        await session.scalars(select(Membership.product_slug).where(Membership.user_id == user_id))
    ).all()
    await lifecycle.erase_user(session, user_id)
    # Products keep their own data, so each of them is told to erase its copy.
    for product in products:
        await jobs.enqueue(
            session,
            "connect.publish_event",
            {"product": product, "type": "user.deleted", "data": {"user_id": str(user_id)}},
        )


async def _erase(session: AsyncSession, user_id: uuid.UUID) -> None:
    # Failed mail waits for a retry with its address; the staff has no reason to repeat it now.
    email = await session.scalar(select(User.email).where(User.id == user_id))
    if email:
        await session.execute(delete(Job).where(Job.status == "dead", Job.payload["to"].astext == email))
    notes = select(AuditEntry.id).where(
        AuditEntry.target_type == "user", AuditEntry.target_id == str(user_id)
    )
    await session.execute(
        delete(AuditNote).where(or_(AuditNote.user_id == user_id, AuditNote.audit_id.in_(notes)))
    )
    await session.execute(delete(User).where(User.id == user_id))  # everything else cascades


async def _export(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    user = await session.get_one(User, user_id)
    identities = await session.scalars(select(Identity).where(Identity.user_id == user_id))
    events = await session.scalars(
        select(SecurityEvent).where(SecurityEvent.user_id == user_id).order_by(SecurityEvent.id)
    )
    history = await session.scalars(select(Consent).where(Consent.user_id == user_id).order_by(Consent.id))
    products = await session.scalars(select(Membership.product_slug).where(Membership.user_id == user_id))
    return {
        "email": user.email,
        "display_name": user.display_name,
        "locale": user.locale,
        "created_at": user.created_at,
        "identities": [{"provider": i.provider, "id": i.external_id} for i in identities],
        "second_factor": await factors.active(session, user_id),
        "products": list(products),
        "sessions": [
            {"created_at": s.created_at, "user_agent": s.user_agent, "network": s.ip_prefix}
            for s in await active_sessions(session, user_id)
        ],
        "consents": [{"purpose": c.purpose, "granted": c.granted, "at": c.created_at} for c in history],
        "security_events": [
            {"kind": e.kind, "at": e.created_at, "network": e.ip_prefix, "user_agent": e.user_agent}
            for e in events
        ],
    }


async def _merge(session: AsyncSession, source: uuid.UUID, target: uuid.UUID) -> None:
    rows = await session.execute(select(Membership).where(Membership.user_id == source))
    for (membership,) in rows.all():
        statement = insert(Membership).values(
            user_id=target, product_slug=membership.product_slug, blocked=membership.blocked
        )
        # A block survives the merge; otherwise linking would be a way around it.
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=["user_id", "product_slug"],
                set_={"blocked": or_(Membership.blocked, statement.excluded.blocked)},
            )
        )


lifecycle.register("identity", erase=_erase, export=_export, merge=_merge)


@jobs.handler("identity.cleanup", every=timedelta(hours=6))
async def _cleanup(session: AsyncSession, _: dict[str, Any]) -> None:
    moment = now()
    await session.execute(delete(OneTimeToken).where(OneTimeToken.expires_at < moment))
    await session.execute(delete(LoginThrottle).where(LoginThrottle.window_ends_at < moment))
    await session.execute(
        delete(AuthorizationCode).where(AuthorizationCode.expires_at < moment - timedelta(days=1))
    )
    old = moment - timedelta(days=30)
    await session.execute(delete(RefreshToken).where(RefreshToken.expires_at < old))
    await session.execute(delete(Session).where(or_(Session.expires_at < old, Session.revoked_at < old)))
    await session.execute(
        delete(SecurityEvent).where(SecurityEvent.created_at < moment - timedelta(days=365))
    )
    await session.execute(delete(KnownDevice).where(KnownDevice.last_seen_at < moment - timedelta(days=400)))
    await session.execute(
        delete(User).where(
            User.email.is_not(None),
            User.email_verified_at.is_(None),
            User.created_at < moment - timedelta(days=7),
            ~select(Identity.id).where(Identity.user_id == User.id).exists(),
        )
    )
