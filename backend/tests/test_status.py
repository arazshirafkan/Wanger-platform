from __future__ import annotations

from datetime import timedelta

from tests.helpers import World
from tests.test_connect import Receiver, receiver  # noqa: F401
from wanger_platform.core.clock import now


def component(**values: object) -> dict[str, object]:
    return {"product_slug": "duo", "name_fa": "بازی", "name_en": "Game", **values}


async def _check(world: World) -> None:
    await world.sql("DELETE FROM core.jobs WHERE kind = 'status.check'")
    await world.work()


async def _state(world: World, slug: str) -> str:
    public = (await world.http.get("/v1/status")).json()
    return next(c["state"] for c in public["components"] if c["slug"] == slug)


async def test_an_outage_opens_and_closes_an_incident(world: World, receiver: Receiver) -> None:  # noqa: F811
    owner = await world.owner()
    await owner("PUT", "/v1/admin/status/components/duo-web", json=component(probe_url=receiver.url))
    await _check(world)
    assert await _state(world, "duo-web") == "operational"
    receiver.status = 503
    await _check(world)
    assert await _state(world, "duo-web") == "operational", "one failure is not an outage"
    await _check(world)
    assert await _state(world, "duo-web") == "down"
    await _check(world)
    public = await world.http.get("/v1/status")
    assert len(public.json()["incidents"]) == 1
    assert "127.0.0.1" not in public.text and "503" not in public.text, "internals stay inside"
    receiver.status = 200
    await _check(world)
    assert await _state(world, "duo-web") == "operational"
    incident = (await world.http.get("/v1/status")).json()["incidents"][0]
    assert incident["status"] == "resolved"
    uptime = next(
        c["uptime_90_days"]
        for c in (await world.http.get("/v1/status")).json()["components"]
        if c["slug"] == "duo-web"
    )
    assert uptime == 40.0
    events = await world.sql("SELECT count(*) FROM connect.events WHERE type = 'incident.updated'")
    assert events[0][0] == 2


async def test_heartbeats(world: World) -> None:
    owner, service = await world.owner(), await world.service("bots", "status:write")
    body = component(product_slug="bots", heartbeat_seconds=60)
    await owner("PUT", "/v1/admin/status/components/news-bot", json=body)
    await _check(world)
    assert await _state(world, "news-bot") == "unknown"
    await service("POST", "/v1/heartbeats/news-bot", 204)
    await _check(world)
    assert await _state(world, "news-bot") == "operational"
    await world.sql("UPDATE status.components SET last_heartbeat_at = now() - interval '10 minutes'")
    await _check(world)
    await _check(world)
    assert await _state(world, "news-bot") == "down"
    stranger = await world.service("duo", "status:write")
    await stranger.refused(404, "not_found", "POST", "/v1/heartbeats/news-bot")


async def test_maintenance_hides_failures(world: World, receiver: Receiver) -> None:  # noqa: F811
    owner = await world.owner()
    receiver.status = 500
    await owner("PUT", "/v1/admin/status/components/duo-web", json=component(probe_url=receiver.url))
    window = {
        "title": "Upgrade",
        "components": ["duo-web"],
        "starts_at": (now() - timedelta(minutes=1)).isoformat(),
        "ends_at": (now() + timedelta(hours=1)).isoformat(),
    }
    await owner("POST", "/v1/admin/status/maintenance", 201, json=window)
    for _ in range(3):
        await _check(world)
    public = (await world.http.get("/v1/status")).json()
    assert await _state(world, "duo-web") == "maintenance"
    assert public["incidents"] == [] and len(public["maintenance"]) == 1


async def test_manual_incidents_and_hidden_components(world: World) -> None:
    owner = await world.owner()
    await owner("PUT", "/v1/admin/status/components/internal-db", json=component(public=False))
    await owner("PUT", "/v1/admin/status/components/duo-web", json=component())
    hidden = {"title": "Database disk", "impact": "major", "components": ["internal-db"], "body": "Working"}
    await owner("POST", "/v1/admin/status/incidents", 201, json=hidden)
    shown = {**hidden, "title": "Login problems", "components": ["duo-web", "internal-db"]}
    incident = await owner("POST", "/v1/admin/status/incidents", 201, json=shown)
    text = (await world.http.get("/v1/status")).text
    assert "Login problems" in text and "Database disk" not in text and "internal-db" not in text
    assert await _state(world, "duo-web") == "degraded"
    agent = await world.staff("support", "academy")
    await agent.refused(
        400, "unknown_component", "POST", "/v1/admin/status/incidents", json={**shown, "title": "Fake"}
    )
    update = {"status": "resolved", "body": "Fixed <script>alert(1)</script>"}
    await owner("POST", f"/v1/admin/status/incidents/{incident['id']}/updates", json=update)
    page = await world.http.get("/status", params={"lang": "en"})
    assert "Login problems" in page.text and "<script>" not in page.text
    assert 'dir="rtl"' in (await world.http.get("/status", params={"lang": "fa"})).text


async def test_health_endpoints(world: World) -> None:
    assert (await world.http.get("/healthz")).json() == {"status": "ok"}
    assert (await world.http.get("/readyz")).status_code == 200
