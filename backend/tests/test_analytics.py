from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from tests.helpers import Actor, Person, World
from wanger_platform.core.clock import now
from wanger_platform.core.db import session_scope
from wanger_platform.modules.analytics import service as analytics

DEFINITION = {"properties": {"level": "integer", "mode": ["solo", "duo"]}}


async def _setup(world: World, product: str = "duo") -> tuple[Actor, Person]:
    owner = await world.owner()
    await owner("PUT", f"/v1/admin/analytics/{product}/definitions/game_started", json=DEFINITION)
    return await world.service(product), owner


async def _send(service: Actor, *events: dict[str, Any]) -> dict[str, int]:
    body = {"events": [{"name": "game_started", **e} for e in events]}
    return dict(await service("POST", "/v1/analytics/events", 202, json=body))


async def _actors(world: World) -> list[str | None]:
    return [r[0] for r in await world.sql("SELECT actor FROM analytics.events ORDER BY id")]


async def test_only_defined_events_are_stored(world: World) -> None:
    service, _ = await _setup(world)
    event_id = str(uuid.uuid4())
    result = await _send(
        service,
        {"id": event_id, "properties": {"level": 3, "mode": "duo"}},
        {"properties": {"level": "ali@example.com"}},
        {"properties": {"mode": "ali@example.com"}},
        {"properties": {"email": "ali@example.com"}},
        {"properties": {"level": True}},
        {"name": "undefined"},
        {"occurred_at": (now() - timedelta(days=30)).isoformat()},
    )
    assert result == {"accepted": 1, "duplicates": 0, "rejected": 6}
    assert await _send(service, {"id": event_id}) == {"accepted": 0, "duplicates": 1, "rejected": 0}


async def test_users_need_consent_and_withdrawing_it_erases(world: World) -> None:
    service, _ = await _setup(world)
    person = await world.member("duo")
    await _send(service, {"user_id": str(person.id)})
    assert await _actors(world) == [None]
    await person("PUT", "/v1/me/consents/analytics", json={"granted": True})
    await _send(service, {"user_id": str(person.id)}, {"user_id": str(uuid.uuid4())})
    actors = await _actors(world)
    assert sum(a is not None for a in actors) == 1
    assert str(person.id) not in str(actors)
    assert len((await person("GET", "/v1/me/export"))["analytics"]) == 1
    await person("PUT", "/v1/me/consents/analytics", json={"granted": False})
    await world.work()
    assert await _actors(world) == [None, None]


async def test_sensitive_products_never_have_actors(world: World) -> None:
    service, _ = await _setup(world, "medtrack")
    person = await world.member("medtrack")
    await person("PUT", "/v1/me/consents/analytics", json={"granted": True})
    await _send(service, {"user_id": str(person.id)})
    assert await _actors(world) == [None]


async def test_metrics_and_export(world: World) -> None:
    service, owner = await _setup(world)
    await _send(service, {}, {}, {"occurred_at": (now() - timedelta(days=1)).isoformat()})
    async with session_scope() as session:
        for _ in range(2):  # repeating changes nothing
            await analytics.roll_up(session, now().date() - timedelta(days=2))
        await session.commit()
    rows = await service("GET", "/v1/analytics/metrics", params={"days": 2})
    assert [(r["name"], r["events"]) for r in rows] == [
        ("*", 1),
        ("game_started", 1),
        ("*", 2),
        ("game_started", 2),
    ]
    csv = await owner("GET", "/v1/admin/analytics/duo/metrics.csv")
    assert csv.text.splitlines()[0] == "day,name,events,actors" and len(csv.text.splitlines()) == 5
    analyst = await world.staff("analyst", "academy")
    await analyst.refused(404, "not_found", "GET", "/v1/admin/analytics/duo/metrics")


async def test_retention_hides_small_groups(world: World) -> None:
    service, _ = await _setup(world)
    monday = now() - timedelta(days=now().weekday(), weeks=2)
    for n in range(6):
        for week in (0, 1) if n < 3 else (0,):
            await world.sql(
                "INSERT INTO analytics.events (id, product_slug, name, actor, occurred_at, properties)"
                " VALUES (gen_random_uuid(), 'duo', 'game_started', :a, :t, '{}')",
                a=f"actor-{n}",
                t=monday + timedelta(weeks=week),
            )
    cohorts = await service("GET", "/v1/analytics/retention")
    assert [(c["size"], c["returned"]) for c in cohorts] == [(6, [3])]
    await world.sql("DELETE FROM analytics.events WHERE actor IN ('actor-4', 'actor-5')")
    assert await service("GET", "/v1/analytics/retention") == []


async def test_raw_events_are_deleted_after_the_policy(world: World) -> None:
    service, owner = await _setup(world)
    await owner("PUT", "/v1/admin/analytics/duo/retention-policy", 204, json={"raw_days": 8})
    await _send(service, {})
    await world.sql("UPDATE analytics.events SET occurred_at = now() - interval '9 days'")
    await world.sql("DELETE FROM core.jobs")
    await world.work()
    assert await _actors(world) == []
