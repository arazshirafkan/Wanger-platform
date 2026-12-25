"""Google sign-in against a stand-in for Google, and the remaining OpenID Connect and account functions."""

from __future__ import annotations

import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from tests.helpers import Browser, World, field
from wanger_platform.core.config import get_settings
from wanger_platform.modules.identity import google
from wanger_platform.seed import DASHBOARD_CLIENT

KEY = rsa.generate_private_key(65537, 2048)
Claims = dict[str, Any]


@pytest.fixture
def google_says(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Replaces only the network: the token endpoint and the key download. Signatures are really checked."""
    settings = get_settings()
    monkeypatch.setattr(settings, "google_client_id", "google-client")
    monkeypatch.setattr(settings, "google_client_secret", SecretStr("google-secret"))
    answer: Claims = {}

    def respond(request: httpx.Request) -> httpx.Response:
        sent = parse_qs(request.content.decode())
        assert sent["code_verifier"] and sent["client_secret"] == ["google-secret"]
        return httpx.Response(200, json={"id_token": jwt.encode(answer, KEY, algorithm="RS256")})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        google.httpx,
        "AsyncClient",
        lambda **k: real(transport=httpx.MockTransport(respond), **k),
    )
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=KEY.public_key()))
    monkeypatch.setattr(google, "_keys", lambda: keys)

    def says(**claims: Any) -> None:
        moment = int(time.time())
        answer.clear()
        answer.update(
            {
                "iss": "https://accounts.google.com",
                "aud": "google-client",
                "sub": "g-1",
                "email": "Mina@Example.com",
                "email_verified": True,
                "name": "Mina",
                "iat": moment,
                "exp": moment + 600,
                **claims,
            }
        )

    return says


async def _google(browser: Browser, says: Callable[..., None], **claims: Any) -> httpx.Response:
    start = await browser.get("/login/google")
    query = parse_qs(urlsplit(start.headers["location"]).query)
    says(**{"nonce": query["nonce"][0], **claims})
    return await browser.get("/login/google/callback", params={"state": query["state"][0], "code": "c"})


async def test_google_sign_in_creates_then_finds_the_account(
    world: World, google_says: Callable[..., None]
) -> None:
    for _ in range(2):
        browser = world.browser()
        assert (await _google(browser, google_says)).status_code == 200
        assert "mina@example.com" in (await browser.get("/account")).text
    # The subject is the key: a changed address does not make a new account.
    assert (await _google(world.browser(), google_says, email="new@example.com")).status_code == 200
    assert await world.sql("SELECT email FROM identity.users") == [("mina@example.com",)]


@pytest.mark.parametrize(
    ("claims", "status"),
    [
        ({"nonce": "other"}, 502),
        ({"aud": "someone-else"}, 502),
        ({"iss": "https://evil.test"}, 502),
        ({"exp": 1}, 502),
        ({"email_verified": False}, 403),
    ],
)
async def test_google_answers_are_checked(
    world: World, google_says: Callable[..., None], claims: Claims, status: int
) -> None:
    assert (await _google(world.browser(), google_says, **claims)).status_code == status
    assert await world.sql("SELECT 1 FROM identity.users") == []


async def test_google_callback_needs_the_browser_that_started(
    world: World, google_says: Callable[..., None]
) -> None:
    start = await world.browser().get("/login/google")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    other = await world.browser().get("/login/google/callback", params={"state": state, "code": "c"})
    assert other.status_code == 403


async def test_google_takes_over_an_unproven_registration(
    world: World, google_says: Callable[..., None]
) -> None:
    """An attacker who registered the victim's address first must not keep a working password."""
    attacker = world.browser()
    await attacker.submit("/register", name="", email="mina@example.com", password="attacker password 1")
    assert (await _google(world.browser(), google_says)).status_code == 200
    assert (await attacker.log_in("mina@example.com", "attacker password 1")).status_code == 401


async def test_unlinking_the_only_login_is_refused(world: World, google_says: Callable[..., None]) -> None:
    browser = world.browser()
    await _google(browser, google_says)
    tokens = await world.authorize(
        browser, DASHBOARD_CLIENT, "http://dashboard.test/callback", "openid account"
    )
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    refused = await world.http.delete("/v1/me/identities/google", headers=headers)
    assert refused.status_code == 409
    assert len((await world.http.get("/v1/me/identities", headers=headers)).json()) == 1


async def test_discovery_userinfo_revoke_introspect(world: World) -> None:
    config = (await world.http.get("/.well-known/openid-configuration")).json()
    assert config["issuer"] == "http://platform.test"
    assert config["code_challenge_methods_supported"] == ["S256"]
    owner, person = await world.owner(), await world.member("duo")
    assert (await person("GET", "/oauth/userinfo"))["email"] == person.email

    client = {"name": "backend", "kind": "confidential", "scopes": ["users:read"]}
    made = await owner("POST", "/v1/admin/products/duo/clients", 201, json=client)
    login = (made["id"], made["client_secret"])
    duo = await person.in_product("duo")
    active = await world.http.post("/oauth/introspect", data={"token": duo.token}, auth=login)
    assert active.json()["active"] is True and active.json()["sub"] == str(person.id)
    foreign = await world.http.post("/oauth/introspect", data={"token": person.token}, auth=login)
    assert foreign.json() == {"active": False}, "another product's token"
    public = await world.http.post(
        "/oauth/introspect", data={"token": duo.token, "client_id": DASHBOARD_CLIENT}
    )
    assert public.status_code == 401

    form = {"token": person.tokens["refresh_token"], "client_id": DASHBOARD_CLIENT}
    assert (await world.http.post("/oauth/revoke", data=form)).status_code == 200
    again = {
        "grant_type": "refresh_token",
        "client_id": DASHBOARD_CLIENT,
        "refresh_token": person.tokens["refresh_token"],
    }
    assert (await world.http.post("/oauth/token", data=again)).json()["error"] == "invalid_grant"


async def test_logout_from_a_product(world: World) -> None:
    person = await world.person()
    asked = await person.browser.get("/oauth/logout")
    assert asked.status_code == 200 and "csrf" in asked.text, "a bare link only asks"
    await person("GET", "/v1/me")
    params = {
        "id_token_hint": person.tokens["id_token"],
        "post_logout_redirect_uri": "http://dashboard.test/",
        "state": "x",
    }
    gone = await person.browser.get("/oauth/logout", params=params)
    assert gone.headers["location"] == "http://dashboard.test/?state=x"
    await person.refused(401, "unauthenticated", "GET", "/v1/me")
    other = await world.person()
    params |= {"id_token_hint": other.tokens["id_token"], "post_logout_redirect_uri": "https://evil.test/"}
    response = await other.browser.get("/oauth/logout", params=params)
    assert "location" not in response.headers


async def test_account_page_actions(world: World) -> None:
    person = await world.person(locale="en")
    second = world.browser()
    await second.log_in(person.email)

    async def act(action: str, **fields: str) -> httpx.Response:
        page = await person.browser.get("/account")
        return await person.browser.post(
            f"/account/{action}", data={"csrf": field(page.text, "csrf"), **fields}
        )

    assert (await act("profile", display_name="<b>Neda</b>", locale="fa")).status_code == 303
    page = (await person.browser.get("/account")).text
    assert "<b>Neda</b>" not in page and "&lt;b&gt;Neda" in page
    await act("consent", purpose="analytics", granted="1")
    assert (await person("GET", "/v1/me/consents"))["analytics"] is True
    await act("end-others")
    assert (await second.get("/account")).status_code == 303
    assert 'class="code"' in (await act("telegram-code")).text
    assert (await act("nonsense")).status_code == 400
    assert (await act("end-session", session_id="not-a-uuid")).status_code == 400
    export = await person.browser.get("/account/export")
    assert export.json()["identity"]["email"] == person.email
    kinds = [e["kind"] for e in (await person("GET", "/v1/me/security-events"))["items"]]
    assert "other_sessions_revoked" in kinds
    updated = await person("PATCH", "/v1/me", json={"display_name": "Neda"})
    assert updated["display_name"] == "Neda"
    await person("DELETE", "/v1/me/sessions", 204)
    await person.refused(401, "unauthenticated", "GET", "/v1/me")


async def test_pages_speak_both_languages(world: World) -> None:
    browser = world.browser()
    assert 'dir="rtl"' in (await browser.get("/login")).text
    assert 'dir="ltr"' in (await browser.get("/login?lang=en")).text
    assert 'dir="ltr"' in (await browser.get("/register")).text, "the choice is remembered"
    assert (await browser.get("/")).status_code in (303, 307)
    assert "color-scheme" in (await browser.get("/static/style.css")).text


async def test_administrators_manage_users(world: World) -> None:
    owner, person = await world.owner(), await world.member("duo")
    found = await owner("GET", "/v1/admin/users", params={"q": person.email[:6]})
    assert [u["id"] for u in found["items"]] == [str(person.id)]
    detail = await owner("GET", f"/v1/admin/users/{person.id}")
    assert "password_hash" not in str(detail)
    assert {"product": "duo", "blocked": False} in detail["products"]
    await owner("POST", f"/v1/admin/users/{person.id}/roles", 204, json={"role": "analyst"})
    assert await person("GET", "/v1/admin/overview/users")
    await owner("DELETE", f"/v1/admin/users/{person.id}/roles/analyst", 204)
    await person.refused(403, "missing_role", "GET", "/v1/admin/overview/users")
    pages, cursor = [], None
    while True:
        page = await owner(
            "GET", "/v1/admin/users", params={"limit": 1, **({"cursor": cursor} if cursor else {})}
        )
        pages += [u["id"] for u in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(pages) == len(set(pages)) == 2
