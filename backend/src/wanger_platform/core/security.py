"""Cryptographic building blocks. Nothing here is home-made: Argon2id, HMAC-SHA-256, Fernet and ES256."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from wanger_platform.core.config import get_settings

# OWASP's Argon2id minimum (19 MiB, t=2, p=1); it also fits the 512 MB of free hosting.
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    """Takes the same time whether or not the account (or its password) exists."""
    try:
        return _hasher.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerificationError, InvalidHashError):
        return False


def password_needs_rehash(stored: str) -> bool:
    return _hasher.check_needs_rehash(stored)


def new_token(prefix: str = "", size: int = 32) -> str:
    return prefix + secrets.token_urlsafe(size)


def hash_token(token: str) -> str:
    """For random 256-bit tokens a plain digest is enough; they cannot be guessed offline."""
    return hashlib.sha256(token.encode()).hexdigest()


def same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def _derive(root: str, purpose: str) -> bytes:
    return hmac.new(root.encode(), f"wanger-platform:{purpose}".encode(), hashlib.sha256).digest()


def keyed_hashes(purpose: str, value: str) -> list[str]:
    """With the current root secret first, then with the retired ones, to find rows written before a rotation."""
    settings = get_settings()
    roots = [settings.secret_key.get_secret_value(), *settings.previous_secret_keys]
    return [hmac.new(_derive(root, purpose), value.encode(), hashlib.sha256).hexdigest() for root in roots]


def keyed_hash(purpose: str, value: str) -> str:
    return keyed_hashes(purpose, value)[0]


@lru_cache
def _fernet() -> MultiFernet:
    settings = get_settings()
    roots = [settings.secret_key.get_secret_value(), *settings.previous_secret_keys]
    return MultiFernet([Fernet(base64.urlsafe_b64encode(_derive(root, "encryption"))) for root in roots])


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("stored secret cannot be decrypted with the configured keys") from exc


def pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
