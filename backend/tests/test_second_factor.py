"""Two-step verification and mail about new devices."""

from __future__ import annotations

import base64
import re
import time

import httpx
import pytest

from tests.helpers import PASSWORD, Browser, Person, World, field
from wanger_platform.core.config import get_settings
from wanger_platform.modules.identity import factors
from wanger_platform.modules.notifications import channels
from wanger_platform.seed import DASHBOARD_CLIENT


def _code(secret: str, ahead: int = 0) -> str:
    return factors.totp(secret, int(time.time()) // factors.STEP + ahead)


async def _post(browser: Browser, action: str, **data: str) -> httpx.Response:
    page = await browser.get("/account")
    return await browser.post(f"/account/{action}", data={"csrf": field(page.text, "csrf"), **data})


async def _switch_on(person: Person) -> tuple[str, list[str]]:
    page = await _post(person.browser, "factor-start")
    found = re.search(r'class="secret" dir="ltr">([A-Z2-7]{32})<', page.text)
    assert found and "data:image/svg+xml" in page.text, page.text
    # The step before the current one, so that the test can use the current one to sign in.
    done = await _post(person.browser, "factor-confirm", code=_code(found[1], -1))
    codes = re.findall(r"[0-9a-f]{5}-[0-9a-f]{5}", done.text)
    assert len(codes) == 10, done.text
    return found[1], codes


def test_codes_match_the_standard() -> None:
    """The SHA-1 examples of RFC 6238, appendix B (last six digits)."""
    secret = base64.b32encode(b"12345678901234567890").decode()
    examples = {59: "287082", 1111111109: "081804", 1234567890: "005924", 20000000000: "353130"}
    assert {t: factors.totp(secret, t // 30) for t in examples} == examples


async def test_signing_in_needs_both_factors(world: World) -> None:
    person = await world.person()
    secret, codes = await _switch_on(person)
    stored = str(await world.sql("SELECT * FROM identity.second_factors, identity.recovery_codes"))
    assert secret not in stored and codes[0] not in stored

    thief = world.browser("203.0.113.5")
    first = await thief.log_in(person.email)
    assert (first.status_code, first.headers["location"]) == (303, "/login/code")
    assert (await thief.get("/account")).headers["location"].startswith("/login")
    wrong = await thief.submit("/login/code", code="000000")
    assert wrong.status_code == 401

    browser = world.browser()
    await browser.log_in(person.email)
    persian = _code(secret).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    assert (await browser.submit("/login/code", code=f"{persian[:3]} {persian[3:]}")).status_code == 200
    assert (await browser.get("/account")).status_code == 200

    # The same code does not work twice, not even inside its half minute.
    again = world.browser()
    await again.log_in(person.email)
    assert (await again.submit("/login/code", code=_code(secret))).status_code == 401
    # A recovery code does, once.
    assert (await again.submit("/login/code", code=codes[3].upper())).status_code == 200
    last = world.browser()
    await last.log_in(person.email)
    assert (await last.submit("/login/code", code=codes[3])).status_code == 401


async def test_guessing_codes_is_throttled(world: World) -> None:
    person = await world.person()
    _, codes = await _switch_on(person)
    browser = world.browser("203.0.113.5")
    await browser.log_in(person.email)
    answers = [(await browser.submit("/login/code", code=f"{n:06d}")).status_code for n in range(6)]
    assert answers == [401] * 5 + [429]
    assert (await browser.submit("/login/code", code=codes[0])).status_code == 429
    # Signing in with the right password does not reset the counter.
    await browser.log_in(person.email)
    assert (await browser.submit("/login/code", code=codes[0])).status_code == 429


async def test_the_second_step_needs_the_first(world: World) -> None:
    browser = world.browser()
    assert (await browser.get("/login/code")).headers["location"] == "/login"
    login = await browser.get("/login")
    answer = await browser.post("/login/code", data={"csrf": field(login.text, "csrf"), "code": "123456"})
    assert answer.status_code == 403


async def test_suspension_between_the_steps(world: World) -> None:
    person = await world.person()
    secret, _ = await _switch_on(person)
    browser = world.browser()
    await browser.log_in(person.email)
    await world.sql("UPDATE identity.users SET status = 'suspended' WHERE id = :u", u=person.id)
    assert (await browser.submit("/login/code", code=_code(secret))).status_code == 403


async def test_switching_it_off_needs_a_code(world: World) -> None:
    person = await world.person()
    _, codes = await _switch_on(person)
    assert (await _post(person.browser, "factor-start")).status_code == 409
    assert (await _post(person.browser, "factor-remove", code="000000")).status_code == 401
    assert (await _post(person.browser, "factor-remove", code=codes[0])).status_code in (200, 303)
    assert (await world.browser().log_in(person.email)).status_code == 200
    await world.work()
    links = [m for m in channels.console_outbox if "مرحله" in m["subject"]]
    assert len(links) == 2, "on and off are both announced"


async def test_an_old_session_cannot_switch_it_on(world: World) -> None:
    person = await world.person()
    await world.sql("UPDATE identity.sessions SET auth_time = auth_time - interval '1 day'")
    answer = await _post(person.browser, "factor-start")
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")


async def test_administration_opens_with_the_second_factor(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await world.owner()
    monkeypatch.setattr(get_settings(), "environment", "production")
    await owner.refused(403, "stronger_login_required", "GET", "/v1/admin/users")
    monkeypatch.setattr(get_settings(), "environment", "test")
    _, codes = await _switch_on(owner)
    monkeypatch.setattr(get_settings(), "environment", "production")
    await owner("GET", "/v1/admin/users")  # at once: this session has proven both

    monkeypatch.setattr(get_settings(), "environment", "test")
    await _post(owner.browser, "factor-remove", code=codes[0])
    monkeypatch.setattr(get_settings(), "environment", "production")
    await owner.refused(403, "stronger_login_required", "GET", "/v1/admin/users")


async def test_an_owner_can_reset_a_lost_factor(world: World) -> None:
    owner, admin, person = await world.owner(), await world.staff("admin"), await world.person()
    path, body = f"/v1/admin/users/{person.id}/second-factor/reset", {"reason": "Lost phone, called back"}
    await owner.refused(404, "not_found", "POST", path, json=body)
    await _switch_on(person)
    await admin.refused(403, "missing_role", "POST", path, json=body)
    await owner("POST", path, 204, json=body)
    await person.refused(401, "unauthenticated", "GET", "/v1/me")
    assert (await world.browser().log_in(person.email)).status_code == 200
    entry = (await owner("GET", f"/v1/admin/audit?target_id={person.id}"))["items"][0]
    assert (entry["action"], entry["note"]) == ("second_factor.reset", "Lost phone, called back")
    # The note is about a person and leaves with them; the entry stays.
    page = await (browser := world.browser()).log_in(person.email)
    assert page.status_code == 200
    gone = await _post(browser, "delete", confirm=person.email)
    assert gone.status_code == 200, gone.text
    entry = (await owner("GET", "/v1/admin/audit?action=second_factor."))["items"][0]
    assert entry["note"] is None


async def test_tokens_say_how_the_person_signed_in(world: World) -> None:
    import jwt

    person = await world.person()
    secret, _ = await _switch_on(person)
    browser = world.browser()
    await browser.log_in(person.email)
    await browser.submit("/login/code", code=_code(secret))
    tokens = await world.authorize(browser, DASHBOARD_CLIENT, "http://dashboard.test/callback", "openid")
    claims = jwt.decode(tokens["id_token"], options={"verify_signature": False})
    assert claims["amr"] == ["password", "totp"]


async def test_a_new_device_is_announced(world: World) -> None:
    person = await world.person()
    await world.work()
    assert channels.console_outbox == [], "the first device is no news"
    await person.browser.log_in(person.email)
    await world.work()
    assert channels.console_outbox == [], "a known browser is no news"
    stranger = world.browser("203.0.113.77")
    stranger.headers["user-agent"] = "Mozilla/5.0 (Windows NT 10.0) Firefox/140.0 <a href=//evil.test>"
    await stranger.submit("/login", email=person.email, password=PASSWORD, next="")
    await world.work()
    (mail,) = channels.console_outbox
    assert mail["to"] == person.email and "Firefox · Windows" in mail["text"]
    assert "evil" not in str(mail) and "203.0.113.77" not in str(mail)


async def test_only_owners_suspend_administrators(world: World) -> None:
    owner, admin, other = await world.owner(), await world.staff("admin"), await world.staff("admin")
    path, body = f"/v1/admin/users/{other.id}/status", {"status": "suspended", "reason": "testing"}
    await admin.refused(403, "missing_role", "PUT", path, json=body)
    await owner("PUT", path, 204, json=body)
