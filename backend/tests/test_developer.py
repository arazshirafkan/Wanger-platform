from __future__ import annotations

import pytest

from tests.helpers import Actor, Person, World

APP = {
    "name": "Study Buddy",
    "description": "Plans study sessions for students",
    "redirect_uris": ["https://buddy.test/callback"],
    "homepage_url": "https://buddy.test",
    "privacy_url": "https://buddy.test/privacy",
}


async def _app(world: World) -> tuple[Person, dict[str, str], str]:
    dev = await world.person()
    await dev.refused(403, "no_developer_account", "GET", "/v1/developer/applications")
    await dev("POST", "/v1/developer/account", 201, json={"name": "Sara Dev", "accept_terms": True})
    app = await dev("POST", "/v1/developer/applications", 201, json=APP)
    return dev, app, f"/v1/developer/applications/{app['id']}"


async def _sign_in(world: World, person: Person, client_id: str, decision: str = "allow") -> str:
    from tests.helpers import field
    from wanger_platform.core.security import pkce_challenge

    params = {
        "client_id": client_id,
        "redirect_uri": "https://buddy.test/callback",
        "response_type": "code",
        "scope": "openid profile",
        "code_challenge": pkce_challenge("v" * 43),
        "code_challenge_method": "S256",
    }
    page = await person.browser.get("/oauth/authorize", params=params)
    if page.status_code == 303:
        return page.headers["location"]
    assert "Study Buddy" in page.text
    form = {"csrf": field(page.text, "csrf"), "request": field(page.text, "request"), "decision": decision}
    return (await person.browser.post("/oauth/authorize", data=form)).text


async def test_sandbox_review_live_suspend(world: World) -> None:
    owner, (dev, app, path) = await world.owner(), await _app(world)
    visitor = await world.person()
    assert "access_denied" in await _sign_in(world, visitor, app["client_id"])
    assert "code=" in await _sign_in(world, dev, app["client_id"])
    key = await dev("POST", f"{path}/keys", 201, json={"name": "server", "scopes": ["events:publish"]})
    assert key["key"].startswith("wk_test_")

    await dev("POST", f"{path}/submit")
    waiting = await owner("GET", "/v1/admin/applications", params={"status": "in_review"})
    review = f"/v1/admin/applications/{waiting['items'][0]['id']}/review"
    await owner("POST", review, json={"decision": "approve"})
    assert "access_denied" in await _sign_in(world, visitor, app["client_id"], "deny")
    assert "code=" in await _sign_in(world, visitor, app["client_id"])
    live = await dev("POST", f"{path}/keys", 201, json={"name": "server", "scopes": ["events:publish"]})
    assert live["key"].startswith("wk_live_")
    service = Actor(world.http, live["key"])
    await service("POST", "/v1/events", 202, json={"type": "plan.created"})
    assert "access_token" not in str(await dev("GET", f"{path}/usage"))

    await owner("POST", review, json={"decision": "suspend", "note": "Spam"})
    await service.refused(401, "unauthenticated", "POST", "/v1/events", json={"type": "plan.created"})
    page = await visitor.browser.get("/oauth/authorize", params={"client_id": app["client_id"]})
    assert page.status_code == 400
    await dev.refused(
        403, "application_suspended", "POST", f"{path}/keys", json={"name": "x", "scopes": ["events:publish"]}
    )


async def test_outside_applications_cannot_get_internal_rights(world: World) -> None:
    dev, app, path = await _app(world)
    for scope in ("credits:consume", "usage:write", "notifications:send", "users:link"):
        await dev("POST", f"{path}/keys", 422, json={"name": "x", "scopes": [scope]})
    page = await dev.browser.get(
        "/oauth/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": "https://buddy.test/callback",
            "response_type": "code",
            "scope": "openid admin billing:manage",
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
        },
    )
    assert "error=invalid_scope" in page.headers["location"]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Wanger Official"},
        {"homepage_url": "javascript:alert(1)"},
        {"redirect_uris": []},
    ],
)
async def test_bad_applications_are_refused(world: World, change: dict[str, object]) -> None:
    dev, _, _ = await _app(world)
    await dev("POST", "/v1/developer/applications", 422, json={**APP, **change})


async def test_redirect_addresses_must_be_exact_https(world: World) -> None:
    dev, _, path = await _app(world)
    for uri in ("http://buddy.test/cb", "https://buddy.test/cb#x", "https://*.buddy.test/cb"):
        response = await dev.client.patch(
            path, headers={"Authorization": f"Bearer {dev.token}"}, json={"redirect_uris": [uri]}
        )
        assert response.status_code in (400, 422), uri


async def test_developers_only_reach_their_own_applications(world: World) -> None:
    _, _, path = await _app(world)
    other = await world.person()
    await other("POST", "/v1/developer/account", 201, json={"name": "Other", "accept_terms": True})
    for method, suffix in (("GET", "/keys"), ("DELETE", ""), ("GET", "/usage"), ("POST", "/submit")):
        await other.refused(404, "not_found", method, path + suffix)


async def test_deleting_the_developer_switches_the_application_off(world: World) -> None:
    dev, _, path = await _app(world)
    key = await dev("POST", f"{path}/keys", 201, json={"name": "s", "scopes": ["events:publish"]})
    await dev("DELETE", "/v1/me", 204)
    service = Actor(world.http, key["key"])
    await service.refused(401, "unauthenticated", "POST", "/v1/events", json={"type": "plan.created"})
