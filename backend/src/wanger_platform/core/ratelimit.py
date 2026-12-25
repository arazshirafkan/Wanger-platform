"""Request rate limiting.

A sliding-window counter in process memory. The first deployments run one API instance, so a shared store would
add a dependency without adding accuracy. Limits that guard credentials do not rely on this: failed logins are
counted in PostgreSQL (modules/identity/throttle.py). When a second instance is added, implement `Limiter`
on a shared store and swap it in `main.py`.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from typing import Protocol

from wanger_platform.core.errors import AppError


class Limiter(Protocol):
    def hit(self, key: str, limit: int, window: int) -> tuple[int, int]:
        """Count one request. Returns (remaining, seconds until retry); remaining is -1 when refused."""


class MemoryLimiter:
    def __init__(self, max_keys: int = 50_000) -> None:
        self._data: OrderedDict[str, tuple[int, int, int]] = OrderedDict()
        self._max = max_keys

    def hit(self, key: str, limit: int, window: int) -> tuple[int, int]:
        moment = time.monotonic()
        slot = int(moment // window)
        old_slot, count, previous = self._data.pop(key, (slot, 0, 0))
        if old_slot == slot - 1:
            count, previous = 0, count
        elif old_slot != slot:
            count = previous = 0
        elapsed = (moment % window) / window
        used = previous * (1 - elapsed) + count
        allowed = used + 1 <= limit
        self._data[key] = (slot, count + (1 if allowed else 0), previous)
        while len(self._data) > self._max:
            self._data.popitem(last=False)
        if allowed:
            return max(0, math.floor(limit - used - 1)), 0
        return -1, max(1, math.ceil(window * (1 - elapsed)))

    def clear(self) -> None:
        self._data.clear()


limiter = MemoryLimiter()


def enforce(key: str, limit: int, window: int = 60) -> int:
    remaining, retry = limiter.hit(key, limit, window)
    if remaining < 0:
        raise AppError(
            429, "rate_limited", "Too many requests, try again later", headers={"Retry-After": str(retry)}
        )
    return remaining
