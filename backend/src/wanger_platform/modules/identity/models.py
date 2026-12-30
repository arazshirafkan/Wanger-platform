from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wanger_platform.core.db import Base, Created, Id

SCHEMA = {"schema": "identity"}
ROLES = ("owner", "admin", "support", "analyst")
CONSENT_PURPOSES = ("analytics", "marketing")


def _user_fk() -> Any:
    return ForeignKey("identity.users.id", ondelete="CASCADE")


class User(Id, Created, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended')", name="status"),
        CheckConstraint("locale IN ('fa', 'en')", name="locale"),
        CheckConstraint("email = lower(email)", name="email_lower"),
        Index("uq_users_email", "email", unique=True),
        SCHEMA,
    )

    email: Mapped[str | None] = mapped_column(String(320))
    email_verified_at: Mapped[datetime | None]
    password_hash: Mapped[str | None] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(120), default="")
    locale: Mapped[str] = mapped_column(String(2), default="fa", server_default="fa")
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Identity(Id, Created, Base):
    """A login method at an external provider. The provider's stable id is the key, never an e-mail address."""

    __tablename__ = "identities"
    __table_args__ = (
        UniqueConstraint("provider", "external_id"),
        UniqueConstraint("user_id", "provider"),
        CheckConstraint("provider IN ('google', 'telegram')", name="provider"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    provider: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(255))


class OAuthClient(Created, Base):
    __tablename__ = "oauth_clients"
    __table_args__ = (
        CheckConstraint("kind IN ('public', 'confidential')", name="kind"),
        CheckConstraint("status IN ('active', 'disabled')", name="status"),
        CheckConstraint("(kind = 'public') = (secret_hash IS NULL)", name="secret"),
        SCHEMA,
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_slug: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(16))
    secret_hash: Mapped[str | None] = mapped_column(String(64))
    redirect_uris: Mapped[list[str]] = mapped_column(ARRAY(String(500)), default=list)
    post_logout_redirect_uris: Mapped[list[str]] = mapped_column(ARRAY(String(500)), default=list)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    # First-party clients are Wanger's own products: no consent screen.
    first_party: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # When set, only this user can sign in through the client (developer sandbox).
    restricted_to: Mapped[uuid.UUID | None]
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")


class Session(Id, Created, Base):
    """One signed-in device. Every token issued from it dies with it."""

    __tablename__ = "sessions"
    __table_args__ = (Index("ix_sessions_user_id", "user_id"), SCHEMA)

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    auth_method: Mapped[str] = mapped_column(String(16))
    auth_time: Mapped[datetime]
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    ip_prefix: Mapped[str] = mapped_column(String(50), default="")
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class AuthorizationCode(Created, Base):
    __tablename__ = "authorization_codes"
    __table_args__ = (SCHEMA,)

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("identity.oauth_clients.id", ondelete="CASCADE"))
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.sessions.id", ondelete="CASCADE"))
    redirect_uri: Mapped[str] = mapped_column(String(500))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    nonce: Mapped[str | None] = mapped_column(String(255))
    code_challenge: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]
    # The refresh-token family it was exchanged for; a second exchange revokes that family.
    used_family: Mapped[uuid.UUID | None]


class RefreshToken(Id, Created, Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_family_id", "family_id"),
        Index("ix_refresh_tokens_session_id", "session_id"),
        SCHEMA,
    )

    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    family_id: Mapped[uuid.UUID]
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.sessions.id", ondelete="CASCADE"))
    client_id: Mapped[str] = mapped_column(ForeignKey("identity.oauth_clients.id", ondelete="CASCADE"))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class ClientGrant(Created, Base):
    """What the user allowed a third-party application to see."""

    __tablename__ = "client_grants"
    __table_args__ = (PrimaryKeyConstraint("user_id", "client_id"), SCHEMA)

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    client_id: Mapped[str] = mapped_column(ForeignKey("identity.oauth_clients.id", ondelete="CASCADE"))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)))


class Consent(Id, Created, Base):
    """History of privacy choices. The newest row per purpose is the current choice."""

    __tablename__ = "user_consents"
    __table_args__ = (
        Index("ix_user_consents_user_purpose", "user_id", "purpose", "id"),
        CheckConstraint("purpose IN ('analytics', 'marketing')", name="purpose"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    purpose: Mapped[str] = mapped_column(String(20))
    granted: Mapped[bool]
    policy_version: Mapped[str] = mapped_column(String(20))


class Membership(Created, Base):
    """The user has used this product. Services only reach users that are members of their product."""

    __tablename__ = "product_memberships"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", "product_slug"),
        Index("ix_product_memberships_product", "product_slug"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    product_slug: Mapped[str] = mapped_column(String(40))
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class RoleAssignment(Id, Created, Base):
    __tablename__ = "role_assignments"
    __table_args__ = (
        Index("uq_role_assignments", "user_id", "role", text("coalesce(product_slug, '')"), unique=True),
        CheckConstraint("role IN ('owner', 'admin', 'support', 'analyst')", name="role"),
        CheckConstraint("role <> 'owner' OR product_slug IS NULL", name="owner_is_global"),
        SCHEMA,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    role: Mapped[str] = mapped_column(String(16))
    product_slug: Mapped[str | None] = mapped_column(String(40))


class OneTimeToken(Created, Base):
    """E-mail verification, password reset and Telegram link codes."""

    __tablename__ = "one_time_tokens"
    __table_args__ = (
        CheckConstraint("purpose IN ('verify_email', 'reset_password', 'link_telegram')", name="purpose"),
        Index("ix_one_time_tokens_user_purpose", "user_id", "purpose"),
        SCHEMA,
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    purpose: Mapped[str] = mapped_column(String(20))
    expires_at: Mapped[datetime]


class SecondFactor(Created, Base):
    """The authenticator app. Without `confirmed_at` the person has not finished setting it up."""

    __tablename__ = "second_factors"
    __table_args__ = (SCHEMA,)

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    secret_encrypted: Mapped[str] = mapped_column(String(300))
    # The newest accepted time step: a code works once.
    last_step: Mapped[int] = mapped_column(Integer, default=0)
    confirmed_at: Mapped[datetime | None]


class RecoveryCode(Created, Base):
    __tablename__ = "recovery_codes"
    __table_args__ = (Index("ix_recovery_codes_user_id", "user_id"), SCHEMA)

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())


class KnownDevice(Created, Base):
    """A browser that has signed in to this account before, recognised by a random cookie."""

    __tablename__ = "known_devices"
    __table_args__ = (SCHEMA,)

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SecurityEvent(Id, Created, Base):
    """The user's own security history (sign-ins, password changes, revoked devices)."""

    __tablename__ = "security_events"
    __table_args__ = (Index("ix_security_events_user", "user_id", "id"), SCHEMA)

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    kind: Mapped[str] = mapped_column(String(40))
    ip_prefix: Mapped[str] = mapped_column(String(50), default="")
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class LoginThrottle(Base):
    """Failure counters. They live in PostgreSQL so that a restart does not reset them."""

    __tablename__ = "login_throttles"
    __table_args__ = (SCHEMA,)

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    window_ends_at: Mapped[datetime]
