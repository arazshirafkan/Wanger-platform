from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx


class WangerError(Exception):
    """What the API answers when it refuses a request. Program against `code`; the message may change."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        request_id: str = "",
        details: dict[str, Any] | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.request_id = status, code, request_id
        self.details, self.retry_after = details or {}, retry_after


@dataclass(frozen=True)
class _Call:
    method: str
    path: str
    body: dict[str, Any] | None = None
    repeatable: bool = False


def _id(value: object) -> str:
    return quote(str(value), safe="")


def _key() -> str:
    return uuid.uuid4().hex


def _read(response: httpx.Response) -> Any:
    if response.is_success:
        return response.json() if response.content else None
    wait = response.headers.get("retry-after", "")
    retry_after = int(wait) if wait.isdigit() else None
    try:
        error = response.json()["error"]
        raise WangerError(
            response.status_code,
            error["code"],
            error["message"],
            error["request_id"],
            error.get("details"),
            retry_after,
        )
    except (ValueError, KeyError, TypeError):
        # Something in front of the platform answered (a proxy, or a host that is waking up).
        message = f"HTTP {response.status_code}"
        raise WangerError(response.status_code, "bad_gateway", message, retry_after=retry_after) from None


def _temporary(error: Exception) -> bool:
    return not isinstance(error, WangerError) or error.status >= 500


def _pause(attempt: int) -> float:
    return 0.3 * 2.0 ** (attempt - 1) * random.uniform(0.5, 1.5)  # noqa: S311


class _Api:
    """Every operation, once. `_send` returns the answer in the blocking client and an awaitable in the other."""

    def _send(self, call: _Call) -> Any:
        raise NotImplementedError

    # users
    def user_from_telegram(self, telegram_user_id: int, display_name: str = "", locale: str = "fa") -> Any:
        """Register a Telegram user of this product, or find them again."""
        body = {"telegram_user_id": telegram_user_id, "display_name": display_name, "locale": locale}
        return self._send(_Call("POST", "/v1/users/telegram", body, True))

    def link_telegram(self, telegram_user_id: int, code: str) -> Any:
        """Join a Telegram user with an existing Wanger ID, with the code from their account page."""
        body = {"telegram_user_id": telegram_user_id, "code": code}
        return self._send(_Call("POST", "/v1/users/telegram/link", body))

    def user(self, user_id: object) -> Any:
        return self._send(_Call("GET", f"/v1/users/{_id(user_id)}", None, True))

    # plans and quotas
    def check(self, user_id: object, feature: str, quantity: int = 1) -> Any:
        body = {"user_id": str(user_id), "feature": feature, "quantity": quantity}
        return self._send(_Call("POST", "/v1/entitlements/check", body, True))

    def entitlements(self, user_id: object) -> Any:
        return self._send(_Call("GET", f"/v1/users/{_id(user_id)}/entitlements", None, True))

    def record_usage(
        self, user_id: object, feature: str, quantity: int = 1, *, idempotency_key: str | None = None
    ) -> Any:
        """Check a quota and count against it. Raises `quota_exceeded` or `not_in_plan`."""
        body = {
            "user_id": str(user_id),
            "feature": feature,
            "quantity": quantity,
            "idempotency_key": idempotency_key or _key(),
        }
        return self._send(_Call("POST", "/v1/usage", body, True))

    # credits
    def credits(self, user_id: object) -> Any:
        return self._send(_Call("GET", f"/v1/users/{_id(user_id)}/credits", None, True))

    def consume_credits(
        self, user_id: object, amount: int, feature: str, *, idempotency_key: str | None = None
    ) -> Any:
        body = {
            "user_id": str(user_id),
            "amount": amount,
            "feature": feature,
            "idempotency_key": idempotency_key or _key(),
        }
        return self._send(_Call("POST", "/v1/credits/consume", body, True))

    def refund_credits(
        self, transaction_id: object, amount: int | None = None, *, idempotency_key: str | None = None
    ) -> Any:
        body = {
            "transaction_id": str(transaction_id),
            "amount": amount,
            "idempotency_key": idempotency_key or f"refund:{transaction_id}",
        }
        return self._send(_Call("POST", "/v1/credits/refund", body, True))

    def report_cost(self, day: str, provider: str, metric: str, quantity: int, cost_micros: int) -> Any:
        """The day's running total of what an outside provider costs. Repeating it is safe."""
        body = {
            "day": day,
            "provider": provider,
            "metric": metric,
            "quantity": quantity,
            "cost_micros": cost_micros,
        }
        return self._send(_Call("PUT", "/v1/costs", body, True))

    # messages, events, monitoring
    def define_notification(self, key: str, event: dict[str, Any]) -> Any:
        return self._send(_Call("PUT", f"/v1/notification-events/{_id(key)}", event, True))

    def notify(
        self,
        user_id: object,
        event: str,
        values: dict[str, str | int | float] | None = None,
        *,
        link: str | None = None,
        send_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        body = {
            "user_id": str(user_id),
            "event": event,
            "values": values or {},
            "link": link,
            "send_at": send_at.isoformat() if send_at else None,
            "idempotency_key": idempotency_key or _key(),
        }
        return self._send(_Call("POST", "/v1/notifications", body, True))

    def cancel_notification(self, notification_id: object) -> Any:
        return self._send(_Call("DELETE", f"/v1/notifications/{_id(notification_id)}", None, True))

    def track(self, events: list[dict[str, Any]]) -> Any:
        batch = [{"id": str(uuid.uuid4()), **event} for event in events]
        return self._send(_Call("POST", "/v1/analytics/events", {"events": batch}, True))

    def publish(self, event_type: str, data: dict[str, Any] | None = None) -> Any:
        return self._send(_Call("POST", "/v1/events", {"type": event_type, "data": data or {}}))

    def heartbeat(self, component: str) -> Any:
        return self._send(_Call("POST", f"/v1/heartbeats/{_id(component)}", None, True))


class WangerPlatform(_Api):
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 10,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._retries = retries
        headers = {"Authorization": f"Bearer {api_key}"}
        self._http = httpx.Client(base_url=base_url, headers=headers, timeout=timeout, transport=transport)

    def _send(self, call: _Call) -> Any:
        attempt = 1
        while True:
            try:
                return _read(self._http.request(call.method, call.path, json=call.body))
            except (WangerError, httpx.TransportError) as error:
                if not call.repeatable or attempt > self._retries or not _temporary(error):
                    raise
            time.sleep(_pause(attempt))
            attempt += 1

    @contextmanager
    def spend(self, user_id: object, amount: int, feature: str) -> Iterator[Any]:
        """Spend credits for the block, and give them back if it raises."""
        spent = self.consume_credits(user_id, amount, feature)
        try:
            yield spent
        except BaseException:
            self.refund_credits(spent["transaction_id"])
            raise

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> WangerPlatform:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class AsyncWangerPlatform(_Api):
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 10,
        retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._retries = retries
        headers = {"Authorization": f"Bearer {api_key}"}
        self._http = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=timeout, transport=transport
        )

    async def _send(self, call: _Call) -> Any:
        attempt = 1
        while True:
            try:
                return _read(await self._http.request(call.method, call.path, json=call.body))
            except (WangerError, httpx.TransportError) as error:
                if not call.repeatable or attempt > self._retries or not _temporary(error):
                    raise
            await asyncio.sleep(_pause(attempt))
            attempt += 1

    @asynccontextmanager
    async def spend(self, user_id: object, amount: int, feature: str) -> AsyncIterator[Any]:
        """Spend credits for the block, and give them back if it raises."""
        spent = await self.consume_credits(user_id, amount, feature)
        try:
            yield spent
        except BaseException:
            await self.refund_credits(spent["transaction_id"])
            raise

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncWangerPlatform:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()
