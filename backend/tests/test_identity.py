from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from tests.helpers import ORIGIN, PASSWORD, World, code_of, field
from wanger_platform.core.security import new_token, pkce_challenge
from wanger_platform.modules.identity.models import User
from wanger_platform.modules.notifications.channels import console_outbox
from wanger_platform.seed import DASHBOARD_CLIENT

CALLBACK = "http://dashboard.test/callback"


def link_in_mail() -> str:
    found = re.search(r"http://platform\.test(\S+)", console_outbox[-1]["text"])
    assert found
    return found[1]


async def test_register_verify_login(world: World) -> None:
    browser = world.browser()
    page = await browser.submit("/register", name="Ali", email="ali@example.com", password=PASSWORD)
    assert page.status_code == 200
    await world.work()
    refused = await browser.log_in("ali@example.com")
    assert refused.status_code == 403
    await world.work()  # the refused login sent a fresh link, which replaces the first
    link = link_in_mail()
    assert (await browser.get(link)).status_code == 200
    # Opening the link is not enough: mail scanners open links, too.
    assert (await world.sql("SELECT email_verified_at FROM identity.users"))[0][0] is None
    token = parse_qs(urlsplit(link).query)["token"][0]
    assert (await browser.submit(link, token=token)).status_code == 303
    assert (await browser.submit(link, token=token)).status_code == 400, "links work once"
    assert (await browser.log_in("ali@example.com")).status_code == 200
    assert "ali@example.com" in (await browser.get("/account")).text


async def test_registration_does_not_reveal_accounts(world: World) -> None:
    person = await world.person()
    new = await world.browser().submit("/register", name="X", email="new@example.com", password=PASSWORD)
    taken = await world.browser().submit("/register", name="X", email=person.email, password=PASSWORD)
    strip = lambda html: re.sub(r'value="[^"]*"', "", html)  # noqa: E731
    assert (new.status_code, strip(new.text)) == (taken.status_code, strip(taken.text))
    await world.work()
    assert {m["to"] for m in console_outbox} == {"new@example.com", person.email}


async def test_password_reset_ends_all_sessions(world: World) -> None:
    person = await world.person()
    browser = world.browser()
    await browser.submit("/forgot-password", email=person.email)
    await world.work()
    link = link_in_mail()
    token = parse_qs(urlsplit(link).query)["token"][0]
    changed = await browser.submit(link, token=token, password="another long secret 77")
    assert changed.status_code == 303, changed.text
    await person.refused(401, "unauthenticated", "GET", "/v1/me")
    assert (await browser.log_in(person.email)).status_code == 401
    assert (await browser.log_in(person.email, "another long secret 77")).status_code == 200


async def test_login_is_throttled(world: World) -> None:
    person = await world.person()
    stranger = world.browser("203.0.113.1")
    statuses = [(await stranger.log_in(person.email, "wrong password 1")).status_code for _ in range(6)]
    assert statuses == [401] * 5 + [429]
    assert (await stranger.log_in(person.email)).status_code == 429, "even with the right password"
    assert (await world.browser().log_in(person.email)).status_code == 200, (
        "a stranger cannot lock the owner out"
    )
    # A distributed attack meets the limit of the account.
    await world.sql("UPDATE identity.login_throttles SET failures = 50")
    assert (await world.browser("203.0.113.2").log_in(person.email)).status_code == 429


async def test_forms_need_their_csrf_token(world: World) -> None:
    person = await world.person()
    refused = await world.browser().post(
        "/login", data={"email": person.email, "password": PASSWORD, "csrf": "x", "next": ""}
    )
    assert refused.status_code == 403
    page = await person.browser.get("/account")
    foreign = await person.browser.post(
        "/account/end-others",
        data={"csrf": field(page.text, "csrf")},
        headers={"Origin": "https://evil.test"},
    )
    assert foreign.status_code == 403


async def test_tokens_verify_offline_and_name_their_product(world: World) -> None:
    person = await world.person()
    duo = await person.in_product("duo")
    keys = (await world.http.get("/.well-known/jwks.json")).json()["keys"]
    assert "d" not in keys[0]
    key = jwt.PyJWK(keys[0]).key
    claims = jwt.decode(duo.token, key, algorithms=["ES256"], audience="product:duo", issuer=ORIGIN)
    assert claims["sub"] == str(person.id)
    with pytest.raises(jwt.InvalidAudienceError):
        jwt.decode(duo.token, key, algorithms=["ES256"], audience="product:academy", issuer=ORIGIN)
    id_claims = jwt.decode(duo.tokens["id_token"], key, algorithms=["ES256"], options={"verify_aud": False})
    assert id_claims["aud"] == await world.product_client("duo")
    # An ID token is not an access token.
    response = await world.http.get("/v1/me", headers={"Authorization": f"Bearer {duo.tokens['id_token']}"})
    assert response.status_code == 401


async def _code(world: World, verifier: str) -> tuple[dict[str, str], object]:
    person = await world.person()
    response = await person.browser.get(
        "/oauth/authorize",
        params={
            "client_id": DASHBOARD_CLIENT,
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid account offline_access",
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
        },
    )
    code = parse_qs(urlsplit(response.headers["location"]).query)["code"][0]
    return {
        "grant_type": "authorization_code",
        "client_id": DASHBOARD_CLIENT,
        "redirect_uri": CALLBACK,
        "code": code,
    }, person


async def test_code_needs_verifier_and_works_once(world: World) -> None:
    verifier = new_token()
    form, _ = await _code(world, verifier)
    wrong = await world.http.post("/oauth/token", data={**form, "code_verifier": new_token()})
    assert wrong.json()["error"] == "invalid_grant"

    form, _ = await _code(world, verifier)
    first = await world.http.post("/oauth/token", data={**form, "code_verifier": verifier})
    assert first.status_code == 200
    again = await world.http.post("/oauth/token", data={**form, "code_verifier": verifier})
    assert again.status_code == 400
    # A replayed code means it leaked: what it produced is revoked.
    refresh = {"grant_type": "refresh_token", "client_id": DASHBOARD_CLIENT}
    dead = await world.http.post(
        "/oauth/token", data={**refresh, "refresh_token": first.json()["refresh_token"]}
    )
    assert dead.json()["error"] == "invalid_grant"


async def test_concurrent_code_exchange_has_one_winner(world: World) -> None:
    verifier = new_token()
    form, _ = await _code(world, verifier)
    answers = await asyncio.gather(
        *(world.http.post("/oauth/token", data={**form, "code_verifier": verifier}) for _ in range(5))
    )
    assert sorted(a.status_code for a in answers) == [200, 400, 400, 400, 400]


async def test_refresh_rotation_and_reuse_detection(world: World) -> None:
    person = await world.person()

    async def refresh(token: str) -> object:
        return await world.http.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "client_id": DASHBOARD_CLIENT, "refresh_token": token},
        )

    first = person.tokens["refresh_token"]
    second = (await refresh(first)).json()
    assert second["refresh_token"] != first
    await world.sql("UPDATE identity.refresh_tokens SET used_at = used_at - interval '5 minutes'")
    stolen = await refresh(first)
    assert stolen.json()["error"] == "invalid_grant"
    assert (await refresh(second["refresh_token"])).json()["error"] == "invalid_grant", (
        "the family is revoked"
    )


@pytest.mark.parametrize(
    ("change", "where"),
    [
        ({"redirect_uri": "https://evil.test/callback"}, "page"),
        ({"client_id": "unknown"}, "page"),
        ({"code_challenge_method": "plain"}, "client"),
        ({"code_challenge": ""}, "client"),
        ({"response_type": "token"}, "client"),
        ({"scope": "openid everything"}, "client"),
    ],
)
async def test_authorize_refuses(world: World, change: dict[str, str], where: str) -> None:
    person = await world.person()
    params = {
        "client_id": DASHBOARD_CLIENT,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid",
        "code_challenge": pkce_challenge("x" * 43),
        "code_challenge_method": "S256",
    }
    response = await person.browser.get("/oauth/authorize", params={**params, **change})
    if where == "page":
        assert response.status_code == 400 and "location" not in response.headers
    else:
        assert response.headers["location"].startswith(CALLBACK + "?error=")


async def test_no_open_redirect_after_login(world: World) -> None:
    person = await world.person()
    response = await world.browser().submit(
        "/login", email=person.email, password=PASSWORD, next="https://evil.test/"
    )
    assert "evil.test" not in response.text


async def test_suspension_and_session_end_work_at_once(world: World) -> None:
    owner, person = await world.owner(), await world.person()
    body = {"status": "suspended", "reason": "abuse report"}
    await owner("PUT", f"/v1/admin/users/{person.id}/status", 204, json=body)
    await person.refused(401, "unauthenticated", "GET", "/v1/me")
    assert (await world.browser().log_in(person.email)).status_code == 403

    other = await world.person()
    sessions = await other("GET", "/v1/me/sessions")
    await other("DELETE", f"/v1/me/sessions/{sessions[0]['id']}", 204)
    await other.refused(401, "unauthenticated", "GET", "/v1/me")


async def test_product_isolation(world: World) -> None:
    person = await world.member("academy")
    academy, duo = await world.service("academy"), await world.service("duo")
    assert (await academy("GET", f"/v1/users/{person.id}"))["id"] == str(person.id)
    await duo.refused(404, "not_found", "GET", f"/v1/users/{person.id}")
    owner = await world.owner()
    block = {"blocked": True, "reason": "terms of use"}
    await owner("PUT", f"/v1/admin/users/{person.id}/products/academy", 204, json=block)
    await academy.refused(404, "not_found", "GET", f"/v1/users/{person.id}")


async def test_telegram_sync_is_stable_under_concurrency(world: World) -> None:
    bots = await world.service("bots")
    body = {"telegram_user_id": 42, "display_name": "Reza", "locale": "fa"}
    answers = await asyncio.gather(*(bots("POST", "/v1/users/telegram", json=body) for _ in range(6)))
    assert len({a["id"] for a in answers}) == 1
    assert (await world.sql("SELECT count(*) FROM identity.users"))[0][0] == 1


async def test_linking_telegram_merges_the_profile(world: World) -> None:
    owner, person = await world.owner(), await world.person()
    bots = await world.service("bots")
    guest = await bots("POST", "/v1/users/telegram", json={"telegram_user_id": 7})
    grant = {"amount": 50, "reason": "gift", "idempotency_key": "gift-0001"}
    await owner("POST", f"/v1/admin/users/{guest['id']}/credits", json=grant)
    code = (await person("POST", "/v1/me/telegram-link-code"))["code"]
    linked = await bots("POST", "/v1/users/telegram/link", json={"telegram_user_id": 7, "code": code})
    assert linked["id"] == str(person.id)
    assert (await person("GET", "/v1/me/billing"))["credits"] == 50
    assert (await bots("POST", "/v1/users/telegram", json={"telegram_user_id": 7}))["id"] == str(person.id)
    await bots.refused(404, "not_found", "GET", f"/v1/users/{guest['id']}")
    await bots.refused(
        400, "invalid_code", "POST", "/v1/users/telegram/link", json={"telegram_user_id": 8, "code": code}
    )


async def test_roles(world: World) -> None:
    owner, person = await world.owner(), await world.person()
    await person.refused(403, "missing_role", "GET", "/v1/admin/users")
    support = await world.staff("support", "duo")
    await support.refused(403, "missing_role", "GET", "/v1/admin/users")
    admin = await world.staff("admin")
    await admin("GET", "/v1/admin/users")
    await admin("POST", f"/v1/admin/users/{person.id}/roles", 403, json={"role": "owner"})
    await admin.refused(403, "missing_role", "GET", "/v1/admin/audit")
    await owner("POST", f"/v1/admin/users/{person.id}/roles", 204, json={"role": "support", "product": "duo"})
    assert (await person("GET", "/v1/admin/me"))["roles"] == [{"role": "support", "product": "duo"}]
    actions = [e["action"] for e in (await owner("GET", "/v1/admin/audit"))["items"]]
    assert any("role" in a for a in actions), actions
    await owner.refused(409, "last_owner", "DELETE", f"/v1/admin/users/{owner.id}/roles/owner")


async def test_only_strong_logins_reach_administration_when_deployed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wanger_platform.core.config import get_settings

    owner = await world.owner()
    monkeypatch.setattr(get_settings(), "environment", "production")
    await owner.refused(403, "stronger_login_required", "GET", "/v1/admin/users")


async def test_a_product_token_has_no_admin_rights(world: World) -> None:
    owner = await world.owner()
    duo = await owner.in_product("duo")
    await duo.refused(403, "missing_scope", "GET", "/v1/admin/users")


async def test_export_and_deletion_cover_every_module(world: World) -> None:
    person = await world.member("duo")
    await person("POST", "/v1/me/tickets", 201, json={"product": "duo", "subject": "Help me", "body": "Hi"})
    export = await person("GET", "/v1/me/export")
    assert {"identity", "billing", "notifications", "support", "analytics", "developer"} <= set(export)
    assert export["support"][0]["subject"] == "Help me"
    page = await person.browser.get("/account")
    wrong = await person.browser.post(
        "/account/delete", data={"csrf": field(page.text, "csrf"), "confirm": "x@example.com"}
    )
    assert wrong.status_code == 400
    page = await person.browser.get("/account")
    done = await person.browser.post(
        "/account/delete", data={"csrf": field(page.text, "csrf"), "confirm": person.email}
    )
    assert done.status_code == 200, done.text
    await person.refused(401, "unauthenticated", "GET", "/v1/me")
    for table in (
        User.__table__,
        "support.tickets",
        "billing.credit_accounts",
        "notifications.notifications",
    ):
        column = "id" if table is User.__table__ else "user_id"
        rows = await world.sql(f"SELECT count(*) FROM {table} WHERE {column} = :u", u=person.id)
        assert rows[0][0] == 0, table
    await world.work()
    events = await world.sql("SELECT product_slug, type FROM connect.events WHERE type = 'user.deleted'")
    assert ("duo", "user.deleted") in [tuple(e) for e in events]
    assert console_outbox[-1]["to"] == person.email


async def test_cleanup_removes_stale_registrations(world: World) -> None:
    await world.browser().submit("/register", name="", email="ghost@example.com", password=PASSWORD)
    await world.sql("UPDATE identity.users SET created_at = now() - interval '8 days'")
    await world.sql("DELETE FROM core.jobs")
    await world.work()
    assert (await world.sql("SELECT count(*) FROM identity.users"))[0][0] == 0


async def test_logout_revokes_the_tokens(world: World) -> None:
    person = await world.person()
    page = await person.browser.get("/account")
    await person.browser.post("/logout", data={"csrf": field(page.text, "csrf")})
    await person.refused(401, "unauthenticated", "GET", "/v1/me")


async def test_expired_token_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    person = await world.person()
    real = time.time
    claims = jwt.decode(person.token, options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 600
    from wanger_platform.core.tokens import keyring  # noqa: F401  # same key ring as the application

    monkeypatch.setattr("jwt.api_jwt.datetime", _Later(real() + 700))
    response = await world.http.get("/v1/me", headers={"Authorization": f"Bearer {person.token}"})
    assert response.status_code == 401 and code_of(response) == "unauthenticated"


class _Later:
    def __init__(self, at: float) -> None:
        self.at = at

    def now(self, tz: object = None) -> object:
        from datetime import datetime

        return datetime.fromtimestamp(self.at, tz)  # type: ignore[arg-type]
