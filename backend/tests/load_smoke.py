"""A short load test against a running server: `python tests/load_smoke.py URL API_KEY USER_ID [seconds]`.

It answers "does it fall over and roughly how fast is it", not "how much can production take".
"""

from __future__ import annotations

import asyncio
import statistics
import sys
import time
import uuid

import httpx


async def main(url: str, key: str, user: str, seconds: float) -> None:
    calls = {
        "status": ("GET", "/v1/status", None),
        "check": ("POST", "/v1/entitlements/check", {"user_id": user, "feature": "exports"}),
        "usage": ("POST", "/v1/usage", {"user_id": user, "feature": "exports"}),
        "consume": ("POST", "/v1/credits/consume", {"user_id": user, "feature": "ai", "amount": 1}),
    }
    async with httpx.AsyncClient(
        base_url=url, headers={"Authorization": f"Bearer {key}"}, timeout=30
    ) as http:
        for name, (method, path, body) in calls.items():
            times: list[float] = []
            statuses: dict[int, int] = {}
            end = time.monotonic() + seconds

            async def worker(method: str = method, path: str = path, body: object = body) -> None:
                while time.monotonic() < end:  # noqa: B023
                    payload = body
                    if isinstance(body, dict) and path != "/v1/entitlements/check":
                        payload = {**body, "idempotency_key": uuid.uuid4().hex}
                    started = time.perf_counter()
                    response = await http.request(method, path, json=payload)
                    times.append((time.perf_counter() - started) * 1000)  # noqa: B023
                    statuses[response.status_code] = statuses.get(response.status_code, 0) + 1  # noqa: B023

            await asyncio.gather(*(worker() for _ in range(10)))
            cuts = statistics.quantiles(times, n=100)
            print(
                f"{name:8} {len(times) / seconds:6.0f}/s  p50 {cuts[49]:5.0f} ms  p95 {cuts[94]:5.0f} ms  {statuses}"
            )


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4], float(sys.argv[4]) if len(sys.argv) > 4 else 5))
