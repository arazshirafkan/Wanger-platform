"""UUIDv7 (RFC 9562): time-ordered keys keep indexes compact and give a natural pagination order."""

from __future__ import annotations

import secrets
import threading
import time
import uuid

_lock = threading.Lock()
_last = 0


def uuid7() -> uuid.UUID:
    """Strictly increasing inside one process: 48-bit milliseconds + 12-bit sub-millisecond fraction."""
    global _last
    with _lock:
        stamp = (time.time_ns() << 12) // 1_000_000
        if stamp <= _last:
            stamp = _last + 1
        _last = stamp
    value = (stamp >> 12) << 80 | 0x7 << 76 | (stamp & 0xFFF) << 64 | 0b10 << 62 | secrets.randbits(62)
    return uuid.UUID(int=value)
