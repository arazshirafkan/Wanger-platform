from __future__ import annotations

import json

import pytest

from tests.helpers import Person, World
from wanger_platform.modules.notifications.channels import console_outbox

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


async def _ticket(world: World, product: str = "duo") -> tuple[Person, str]:
    person = await world.member(product, locale="en")
    body = {
        "product": product,
        "kind": "bug",
        "category": "technical",
        "subject": "It crashes",
        "body": "Help",
    }
    ticket = await person("POST", "/v1/me/tickets", 201, json=body)
    assert ticket["number"] >= 1001
    return person, f"/tickets/{ticket['id']}"


async def test_conversation_and_internal_notes(world: World) -> None:
    person, path = await _ticket(world)
    agent = await world.staff("support", "duo")
    await agent("POST", f"/v1/admin{path}/messages", 201, json={"body": "SECRET-NOTE", "internal": True})
    await agent("POST", f"/v1/admin{path}/messages", 201, json={"body": "Which version?"})
    seen = await person("GET", f"/v1/me{path}")
    assert [m["body"] for m in seen["messages"]] == ["Help", "Which version?"]
    assert seen["status"] == "waiting_for_user"
    assert "SECRET-NOTE" not in json.dumps([seen, await person("GET", "/v1/me/export")])
    await world.work()
    assert "SECRET-NOTE" not in json.dumps(console_outbox)
    assert "Which version?" not in json.dumps(console_outbox), "mail only says that there is a reply"
    assert "New reply" in console_outbox[-1]["subject"]
    await person("POST", f"/v1/me{path}/messages", 201, json={"body": "2.1"})
    full = await agent("GET", f"/v1/admin{path}")
    assert full["status"] == "open" and len(full["messages"]) == 4
    await person("POST", f"/v1/me{path}/close", 204)
    await person.refused(409, "ticket_closed", "POST", f"/v1/me{path}/messages", json={"body": "again"})


async def test_who_can_see_a_ticket(world: World) -> None:
    person, path = await _ticket(world)
    stranger, wrong_agent = await world.person(), await world.staff("support", "academy")
    await stranger.refused(404, "not_found", "GET", f"/v1/me{path}")
    await wrong_agent.refused(404, "not_found", "GET", f"/v1/admin{path}")
    assert (await wrong_agent("GET", "/v1/admin/tickets"))["items"] == []
    await person.refused(403, "missing_role", "GET", f"/v1/admin{path}")
    other_product = await person.in_product("academy")
    await other_product.refused(404, "not_found", "GET", f"/v1/me{path}")
    assert (await other_product("GET", "/v1/me/tickets"))["items"] == []


async def test_queue_search_and_triage(world: World) -> None:
    _, path = await _ticket(world)
    agent = await world.staff("support")
    for query in ({"q": "crash"}, {"q": "1001"}, {"status": "open"}, {"kind": "bug", "product": "duo"}):
        assert len((await agent("GET", "/v1/admin/tickets", params=query))["items"]) == 1, query
    for query in ({"q": "%%"}, {"q": "9999"}, {"status": "closed"}, {"mine": "true"}):
        assert (await agent("GET", "/v1/admin/tickets", params=query))["items"] == [], query
    changed = await agent(
        "PATCH", f"/v1/admin{path}", json={"assign_to_me": True, "priority": "high", "status": "resolved"}
    )
    assert (changed["assignee_id"], changed["priority"]) == (str(agent.id), "high")


async def test_attachments(world: World) -> None:
    person, path = await _ticket(world)
    url = f"/v1/me{path}/attachments"
    file = await person("POST", url, 201, files={"file": ("../../etc/عکس.png", PNG, "image/png")})
    assert file["filename"] == "عکس.png"
    response = await person("GET", f"{url}/{file['id']}")
    assert response.content == PNG
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["content-type"] == "application/octet-stream"
    stranger = await world.person()
    await stranger.refused(404, "not_found", "GET", f"{url}/{file['id']}")
    for _ in range(4):
        await person("POST", url, 201, files={"file": ("a.png", PNG, "image/png")})
    await person.refused(409, "too_many_files", "POST", url, files={"file": ("a.png", PNG, "image/png")})


@pytest.mark.parametrize(
    ("content", "media_type"),
    [
        (b"<html><script>alert(1)</script>", "text/html"),
        (b"<html><script>alert(1)</script>", "image/png"),
        (b"MZ\x00\x00", "text/plain"),
        (b"RIFF0000WAVE", "image/webp"),
        (b"<svg onload=alert(1)>", "image/svg+xml"),
    ],
)
async def test_disguised_files_are_refused(world: World, content: bytes, media_type: str) -> None:
    person, path = await _ticket(world)
    await person.refused(
        400,
        "unsupported_file",
        "POST",
        f"/v1/me{path}/attachments",
        files={"file": ("f", content, media_type)},
    )


async def test_too_large_files_are_refused(world: World) -> None:
    person, path = await _ticket(world)
    big = PNG + b"0" * (2 * 1024 * 1024)
    await person.refused(
        400, "file_size", "POST", f"/v1/me{path}/attachments", files={"file": ("f", big, "image/png")}
    )
    huge = PNG + b"0" * (4 * 1024 * 1024)
    await person.refused(
        413,
        "payload_too_large",
        "POST",
        f"/v1/me{path}/attachments",
        files={"file": ("f", huge, "image/png")},
    )
