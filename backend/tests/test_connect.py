from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.helpers import World
from wanger_platform.core.config import get_settings
from wanger_platform.modules.connect import service as connect


class Receiver:
    """A product's webhook endpoint: a real HTTP server on the loopback interface."""

    def __init__(self) -> None:
        self.status = 200
        self.requests: list[tuple[dict[str, str], bytes]] = []
        self.url = ""

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        headers = {k.lower(): v for k, v in (x.split(": ", 1) for x in head.split("\r\n")[1:] if x)}
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        self.requests.append((headers, body))
        writer.write(f"HTTP/1.1 {self.status} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        writer.close()


@pytest_asyncio.fixture
async def receiver() -> AsyncIterator[Receiver]:
    receiver = Receiver()
    server = await asyncio.start_server(receiver.handle, "127.0.0.1", 0)
    receiver.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/hook"
    async with server:
        yield receiver


async def _endpoint(world: World, receiver: Receiver) -> tuple[object, dict[str, object]]:
    service = await world.service("academy")
    body = {"url": receiver.url, "event_types": ["course.*"]}
    return service, await service("POST", "/v1/webhook-endpoints", 201, json=body)


async def test_signed_delivery(world: World, receiver: Receiver) -> None:
    service, endpoint = await _endpoint(world, receiver)
    await service("POST", "/v1/events", 202, json={"type": "course.finished", "data": {"course": "پایتون"}})
    await service("POST", "/v1/events", 202, json={"type": "other.thing"})
    await world.work()
    assert len(receiver.requests) == 1
    headers, body = receiver.requests[0]
    parts = dict(p.split("=", 1) for p in headers["wanger-signature"].split(","))
    expected = hmac.new(
        str(endpoint["secret"]).encode(), f"{parts['t']}.".encode() + body, hashlib.sha256
    ).hexdigest()
    assert parts["v1"] == expected
    assert json.loads(body)["data"] == {"course": "پایتون"}


async def test_failed_delivery_is_retried_then_given_up(world: World, receiver: Receiver) -> None:
    service, _ = await _endpoint(world, receiver)
    receiver.status = 500
    await service("POST", "/v1/events", 202, json={"type": "course.finished"})
    await world.work()
    delivery = (await service("GET", "/v1/webhook-deliveries"))["items"][0]
    assert (delivery["status"], delivery["attempts"], delivery["error"]) == ("pending", 1, "HTTP 500")
    receiver.status = 200
    await world.later(minutes=2)
    delivery = (await service("GET", "/v1/webhook-deliveries"))["items"][0]
    assert (delivery["status"], delivery["attempts"]) == ("delivered", 2)

    receiver.status = 500
    await service("POST", "/v1/events", 202, json={"type": "course.finished"})
    await world.work()
    for _ in range(10):
        await world.later(hours=8)
    delivery = (await service("GET", "/v1/webhook-deliveries"))["items"][0]
    assert (delivery["status"], delivery["attempts"]) == ("failed", 10)
    receiver.status = 200
    await service("POST", f"/v1/webhook-deliveries/{delivery['id']}/retry", 202)
    await world.work()
    assert (await service("GET", "/v1/webhook-deliveries"))["items"][0]["status"] == "delivered"
    other = await world.service("duo")
    await other.refused(404, "not_found", "POST", f"/v1/webhook-deliveries/{delivery['id']}/retry")


async def test_a_dead_receiver_is_switched_off_and_the_staff_told(
    world: World, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connect, "DISABLE_AFTER", 1)
    service, _ = await _endpoint(world, receiver)
    receiver.status = 500
    await service("POST", "/v1/events", 202, json={"type": "course.finished"})
    await world.work()
    for _ in range(10):
        await world.later(hours=8)
    (endpoint,) = await service("GET", "/v1/webhook-endpoints")
    assert endpoint["active"] is False
    alerts = (await (await world.owner())("GET", "/v1/admin/alerts"))["items"]
    assert [(a["kind"], a["product"]) for a in alerts] == [("webhook_disabled", "academy")]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/hook",
        "https://[::ffff:10.0.0.1]/hook",
        "https://localhost/hook",
        "https://user:pw@example.com/hook",
        "https://example.com:22/hook",
        "https://2130706433/hook",
        "ftp://example.com/hook",
    ],
)
async def test_webhooks_cannot_reach_internal_addresses(
    world: World, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(get_settings(), "allow_private_targets", False)
    service = await world.service("academy")
    body = {"url": url, "event_types": ["*"]}
    await service.refused(400, "unsafe_url", "POST", "/v1/webhook-endpoints", json=body)


async def test_key_lifecycle(world: World) -> None:
    owner = await world.owner()
    base = "/v1/admin/products/duo/keys"
    key = await owner("POST", base, 201, json={"name": "server", "scopes": ["users:read"]})
    assert key["key"].startswith(key["prefix"])
    listed = await owner("GET", base)
    assert "key" not in listed[0] and key["key"] not in json.dumps(listed)
    stored = await world.sql("SELECT key_hash FROM connect.api_keys")
    assert key["key"] not in stored[0][0]

    async def works(raw: str) -> bool:
        r = await world.http.get("/v1/users/" + "0" * 32, headers={"Authorization": f"Bearer {raw}"})
        return r.status_code == 404

    new = await owner("POST", f"{base}/{key['id']}/rotate", 201, json={"overlap_hours": 1})
    assert await works(key["key"]) and await works(new["key"])
    await world.sql("UPDATE connect.api_keys SET expires_at = now() WHERE expires_at IS NOT NULL")
    assert not await works(key["key"]) and await works(new["key"])
    await owner("DELETE", f"{base}/{new['id']}", 204)
    assert not await works(new["key"])
    await owner("POST", base, 422, json={"name": "x", "scopes": ["admin"]})


async def test_product_administrators_stay_in_their_product(world: World) -> None:
    admin = await world.staff("admin", "duo")
    assert [p["slug"] for p in await admin("GET", "/v1/admin/products")] == ["duo"]
    await admin.refused(404, "not_found", "GET", "/v1/admin/products/academy/keys")
    client = {"name": "x", "redirect_uris": ["https://duo.test/cb"], "scopes": ["openid", "admin"]}
    await admin.refused(403, "missing_role", "POST", "/v1/admin/products/duo/clients", json=client)
    made = await admin("POST", "/v1/admin/products/duo/clients", 201, json={**client, "scopes": ["openid"]})
    assert made["client_secret"] is None
    client["scopes"] = ["openid", "admin"]
    path = f"/v1/admin/products/duo/clients/{made['id']}"
    await admin.refused(403, "missing_role", "PATCH", path, json={"scopes": ["openid", "admin"]})


async def test_client_credentials(world: World) -> None:
    owner = await world.owner()
    client = {"name": "backend", "kind": "confidential", "scopes": ["entitlements:read"]}
    made = await owner("POST", "/v1/admin/products/duo/clients", 201, json=client)
    form = {"grant_type": "client_credentials", "scope": "entitlements:read"}
    good = await world.http.post("/oauth/token", data=form, auth=(made["id"], made["client_secret"]))
    assert good.status_code == 200, good.text
    bad = await world.http.post("/oauth/token", data=form, auth=(made["id"], "wrong"))
    assert bad.status_code == 401
    person = await world.member("duo")
    response = await world.http.get(
        f"/v1/users/{person.id}/entitlements",
        headers={"Authorization": f"Bearer {good.json()['access_token']}"},
    )
    assert response.status_code == 200


async def test_usage_is_counted(world: World) -> None:
    owner, service = await world.owner(), await world.service("duo")
    for _ in range(3):
        await service("GET", "/v1/webhook-endpoints")
    await service("GET", "/v1/users/" + "0" * 32, 404)
    await connect.flush_usage()
    await service("GET", "/v1/webhook-endpoints")
    await connect.flush_usage()
    usage = await owner("GET", "/v1/admin/products/duo/usage")
    assert (usage[0]["requests"], usage[0]["errors"]) == (5, 1)


async def test_reserved_events_cannot_be_forged(world: World) -> None:
    service = await world.service("duo")
    await service("POST", "/v1/events", 422, json={"type": "user.deleted", "data": {}})
