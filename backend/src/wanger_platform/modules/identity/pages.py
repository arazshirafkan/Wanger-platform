"""Hosted sign-in, consent and account pages: plain HTML forms, no JavaScript, strict CSP."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import jwt
from fastapi import APIRouter, Form, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select

from wanger_platform.core import lifecycle, ratelimit
from wanger_platform.core.config import get_settings
from wanger_platform.core.errors import AppError, forbidden, invalid
from wanger_platform.core.principal import SessionDep
from wanger_platform.core.security import decrypt, encrypt, keyed_hash, new_token, pkce_challenge, same
from wanger_platform.core.tokens import keyring
from wanger_platform.modules.identity import factors, google, oauth, service
from wanger_platform.modules.identity.models import (
    CONSENT_PURPOSES,
    ClientGrant,
    Identity,
    OAuthClient,
    SecurityEvent,
    Session,
    User,
)
from wanger_platform.modules.identity.texts import TEXTS

router = APIRouter(include_in_schema=False)
TEMPLATES = Path(__file__).parent / "templates"
templates = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
Field = Annotated[str, Form()]
_email = TypeAdapter(EmailStr)
SECOND_STEP_SECONDS = 600


# --- helpers ----------------------------------------------------------------------------------------------------


def cookie_name(name: str) -> str:
    """`__Host-` stops other subdomains from planting cookies. It needs https."""
    return f"__Host-wanger_{name}" if get_settings().public_url.startswith("https://") else f"wanger_{name}"


def set_cookie(response: Response, name: str, value: str, max_age: int | None) -> None:
    response.set_cookie(
        cookie_name(name),
        value,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=get_settings().public_url.startswith("https://"),
        samesite="lax",
    )


def drop_cookie(response: Response, name: str) -> None:
    set_cookie(response, name, "", 0)


def language(request: Request) -> str:
    asked = request.query_params.get("lang") or request.cookies.get(cookie_name("lang"))
    for known in TEXTS:
        if asked == known:
            return known  # our own text, never the visitor's
    return "en" if request.headers.get("accept-language", "").lower().startswith("en") else "fa"


def device(request: Request) -> service.Device:
    return service.Device(
        request.state.client_ip,
        request.headers.get("user-agent", ""),
        request.cookies.get(cookie_name("device"), ""),
        new_token(),
    )


def safe_next(value: str | None) -> str:
    """Only two places to continue to, both on this origin: no open redirect."""
    return value if value and value.startswith("/oauth/authorize?") and len(value) < 4000 else "/account"


def render(request: Request, template: str, status: int = 200, **values: Any) -> HTMLResponse:
    lang = language(request)
    kept_csrf = request.cookies.get(cookie_name("csrf"))
    fresh_csrf = None if kept_csrf else new_token()

    def lang_link(code: str) -> str:
        query = [(k, v) for k, v in parse_qsl(request.url.query) if k != "lang"]
        path = request.url.path if request.method == "GET" else "/login"
        return f"{path}?{urlencode([*query, ('lang', code)])}"

    html = templates.get_template(template).render(
        lang=lang,
        t=TEXTS[lang],
        lang_link=lang_link,
        csrf=keyed_hash("csrf", fresh_csrf or kept_csrf or ""),
        **values,
    )
    response = HTMLResponse(html, status)
    if fresh_csrf:
        set_cookie(response, "csrf", fresh_csrf, None)
    if request.query_params.get("lang") in TEXTS:
        set_cookie(response, "lang", lang, 365 * 86400)
    return response


def message(request: Request, heading: str, status: int = 200, **values: Any) -> HTMLResponse:
    return render(request, "simple.html", status, **{"heading": heading, "hidden": {}, **values})


def explain(request: Request, error: AppError) -> str:
    return TEXTS[language(request)].get(f"e_{error.code}", error.message)


def failure(request: Request, error: AppError, back: str = "/login") -> HTMLResponse:
    t = TEXTS[language(request)]
    return message(
        request, t["error"], error.status, error=explain(request, error), link=back, link_text=t["back"]
    )


def check_form(request: Request, csrf: str) -> None:
    cookie = request.cookies.get(cookie_name("csrf"), "")
    origin = request.headers.get("origin")
    if (
        not cookie
        or not same(csrf, keyed_hash("csrf", cookie))
        or (origin is not None and origin != get_settings().public_url)
    ):
        raise forbidden("The form expired, try again", "form_expired")


def limit(request: Request, name: str, per_minute: int = 20) -> None:
    ratelimit.enforce(f"page:{name}:{request.state.client_ip}", per_minute)


async def signed_in(request: Request, session: SessionDep) -> tuple[Session, User] | None:
    raw = request.cookies.get(cookie_name("session"))
    return await service.session_by_token(session, raw) if raw else None


async def enter(
    request: Request, session: SessionDep, user: User, method: str, target: str, device: service.Device
) -> Response:
    """The first factor is proven: ask for the second one, or open the session."""
    if method.partition("+")[2] == "" and await factors.active(session, user.id):
        await session.commit()
        kept = {"user": str(user.id), "method": method, "next": target, "t": int(time.time())}
        response: Response = RedirectResponse("/login/code", 303)
        set_cookie(response, "second", encrypt(json.dumps(kept)), SECOND_STEP_SECONDS)
        return response
    previous = await signed_in(request, session)
    raw = await service.open_session(session, user, method, device)
    if previous is not None and previous[1].id == user.id:
        await service.revoke_sessions(session, user.id, only=previous[0].id)
    await session.commit()
    response = after_login(request, raw, target)
    set_cookie(response, "device", device.next_cookie, 400 * 86400)
    return response


def after_login(request: Request, raw: str, target: str) -> HTMLResponse:
    # A page that moves on by itself, not a redirect: with `form-action 'self'` browsers would block a form
    # submission whose redirects end at another origin.
    response = message(request, TEXTS[language(request)]["redirecting"], location=target)
    set_cookie(response, "session", raw, get_settings().session_days * 86400)
    set_cookie(response, "csrf", new_token(), None)
    return response


@router.get("/static/style.css")
async def style() -> FileResponse:
    return FileResponse(
        TEMPLATES / "style.css", media_type="text/css", headers={"Cache-Control": "public, max-age=3600"}
    )


# --- sign in ----------------------------------------------------------------------------------------------------


@router.get("/login")
async def login_page(request: Request, next: str | None = None, notice: str | None = None) -> Response:
    t = TEXTS[language(request)]
    texts = {"verified": t["verified"], "reset": t["reset_done"]}
    return render(
        request,
        "login.html",
        next=safe_next(next),
        google=google.enabled(),
        notice=texts.get(notice or ""),
        email="",
    )


@router.post("/login")
async def login(
    request: Request,
    session: SessionDep,
    email: Field,
    password: Field,
    csrf: Field,
    next: Field = "",
) -> Response:
    target = safe_next(next)
    try:
        check_form(request, csrf)
        limit(request, "login")
        browser = device(request)
        user = await service.password_login(session, email.strip()[:320], password[:200], browser)
        return await enter(request, session, user, "password", target, browser)
    except AppError as error:
        return render(
            request,
            "login.html",
            error.status,
            next=target,
            google=google.enabled(),
            error=explain(request, error),
            email=email[:320],
        )


def _first_step(request: Request) -> dict[str, Any]:
    cookie = request.cookies.get(cookie_name("second"))
    try:
        kept: dict[str, Any] = json.loads(decrypt(cookie)) if cookie else {}
    except RuntimeError:
        kept = {}
    if not kept or time.time() - kept["t"] > SECOND_STEP_SECONDS:
        raise forbidden("The form expired, try again", "form_expired")
    return kept


@router.get("/login/code")
async def code_page(request: Request) -> Response:
    try:
        _first_step(request)
    except AppError:
        return RedirectResponse("/login", 303)
    return _ask_code(request)


def _ask_code(request: Request, status: int = 200, error: str | None = None) -> HTMLResponse:
    t = TEXTS[language(request)]
    return message(
        request,
        t["code_title"],
        status,
        text=t["code_text"],
        form_action="/login/code",
        ask="code",
        button=t["continue"],
        error=error,
    )


@router.post("/login/code")
async def second_step(request: Request, session: SessionDep, code: Field, csrf: Field) -> Response:
    try:
        check_form(request, csrf)
        limit(request, "code")
        kept = _first_step(request)
        browser = device(request)
        kind = await factors.check(session, uuid.UUID(kept["user"]), code[:40], browser.ip)
        user = await session.get_one(User, uuid.UUID(kept["user"]))
        if kind == "recovery":
            service.record(session, user.id, "recovery_code_used", browser)
        method = f"{kept['method']}+{factors.METHOD}"
        response = await enter(request, session, user, method, safe_next(kept["next"]), browser)
    except AppError as error:
        if error.code == "wrong_code":
            return _ask_code(request, error.status, explain(request, error))
        return failure(request, error)
    drop_cookie(response, "second")
    return response


@router.get("/login/google")
async def google_start(request: Request, next: str | None = None) -> Response:
    if not google.enabled():
        return failure(request, AppError(404, "not_found", "Google sign-in is not configured"))
    state, nonce, verifier = new_token(), new_token(), new_token(size=48)
    kept = {"s": state, "n": nonce, "v": verifier, "next": safe_next(next), "t": int(time.time())}
    response = RedirectResponse(google.authorize_url(state, nonce, pkce_challenge(verifier)), 303)
    set_cookie(response, "google", encrypt(json.dumps(kept)), 600)
    return response


@router.get("/login/google/callback")
async def google_callback(
    request: Request, session: SessionDep, state: str = "", code: str = "", error: str = ""
) -> Response:
    try:
        limit(request, "google")
        cookie = request.cookies.get(cookie_name("google"))
        try:
            kept = json.loads(decrypt(cookie)) if cookie else {}
        except RuntimeError:
            kept = {}
        if not kept or not same(state, kept["s"]) or time.time() - kept["t"] > 600:
            raise forbidden("The form expired, try again", "form_expired")
        if error or not code:
            raise AppError(400, "google_sign_in_failed", "Google sign-in was cancelled")
        profile = await google.exchange(code, kept["v"], kept["n"])
        browser = device(request)
        user = await service.google_login(session, profile, language(request), browser)
        response = await enter(request, session, user, "google", safe_next(kept["next"]), browser)
    except AppError as exc:
        response = failure(request, exc)
    drop_cookie(response, "google")
    return response


@router.get("/register")
async def register_page(request: Request, next: str | None = None) -> Response:
    return render(request, "register.html", next=safe_next(next), email="", name="")


@router.post("/register")
async def register(
    request: Request, session: SessionDep, email: Field, password: Field, csrf: Field, name: Field = ""
) -> Response:
    t = TEXTS[language(request)]
    try:
        check_form(request, csrf)
        limit(request, "register", 10)
        address = checked_email(email)
        ratelimit.enforce(f"mail:{address}", 5, 3600)
        await service.register(session, address, password, name, language(request))
        await session.commit()
    except AppError as error:
        return render(
            request,
            "register.html",
            error.status,
            next="/account",
            error=explain(request, error),
            email=email[:320],
            name=name[:120],
        )
    return message(request, t["check_mail"], text=t["check_mail_text"], link="/login", link_text=t["login"])


def checked_email(value: str) -> str:
    try:
        return _email.validate_python(value.strip()).lower()
    except ValidationError as exc:
        raise invalid("invalid_email", "This e-mail address is not valid") from exc


@router.get("/verify-email")
async def verify_page(request: Request, token: str = "") -> Response:
    # Mail scanners open links, so opening one changes nothing; the button does.
    t = TEXTS[language(request)]
    return message(
        request,
        t["verify_title"],
        form_action="/verify-email",
        hidden={"token": token},
        button=t["verify_button"],
    )


@router.post("/verify-email")
async def verify(request: Request, session: SessionDep, token: Field, csrf: Field) -> Response:
    try:
        check_form(request, csrf)
        limit(request, "verify")
        await service.verify_email(session, token)
        await session.commit()
    except AppError as error:
        return failure(request, error)
    return RedirectResponse("/login?notice=verified", 303)


@router.get("/forgot-password")
async def forgot_page(request: Request) -> Response:
    t = TEXTS[language(request)]
    return message(request, t["forgot_title"], form_action="/forgot-password", ask="email", button=t["send"])


@router.post("/forgot-password")
async def forgot(request: Request, session: SessionDep, email: Field, csrf: Field) -> Response:
    t = TEXTS[language(request)]
    try:
        check_form(request, csrf)
        limit(request, "forgot", 10)
        address = checked_email(email)
        ratelimit.enforce(f"mail:{address}", 5, 3600)
        await service.request_reset(session, address)
        await session.commit()
    except AppError as error:
        return failure(request, error, "/forgot-password")
    return message(request, t["check_mail"], text=t["check_mail_text"])


@router.get("/reset-password")
async def reset_page(request: Request, token: str = "") -> Response:
    t = TEXTS[language(request)]
    return message(
        request,
        t["reset_title"],
        form_action="/reset-password",
        hidden={"token": token},
        ask="password",
        button=t["reset_button"],
    )


@router.post("/reset-password")
async def reset(
    request: Request, session: SessionDep, token: Field, password: Field, csrf: Field
) -> Response:
    try:
        check_form(request, csrf)
        limit(request, "reset")
        await service.reset_password(session, token, password, device(request))
        await session.commit()
    except AppError as error:
        await session.rollback()  # a weak password must not use up the link
        return failure(request, error, f"/reset-password?{urlencode({'token': token})}")
    return RedirectResponse("/login?notice=reset", 303)


# --- OpenID Connect front channel -------------------------------------------------------------------------------


class _Refused(Exception):
    """An error that is safe to send back to the verified redirect URI."""

    def __init__(self, location: str) -> None:
        self.location = location


async def _authorize(request: Request, session: SessionDep, query: str, decision: str | None) -> Response:
    values = {k: v[0] for k, v in parse_qs(query).items()}
    client = await oauth.active_client(session, values.get("client_id", ""))
    redirect_uri = values.get("redirect_uri", "")
    if client is None or redirect_uri not in client.redirect_uris:
        # Never redirect to an address that is not registered.
        raise invalid("invalid_client", "The application or its redirect address is not registered")

    def refuse(code: str, description: str | None = None) -> _Refused:
        return _Refused(
            oauth.with_query(
                redirect_uri,
                error=code,
                error_description=description,
                state=values.get("state"),
                iss=get_settings().public_url,
            )
        )

    if values.get("response_type") != "code":
        raise refuse("unsupported_response_type")
    try:
        scopes = oauth.parse_scopes(client, values.get("scope", ""))
        challenge = oauth.check_challenge(values.get("code_challenge"), values.get("code_challenge_method"))
    except oauth.OAuthError as exc:
        raise refuse(exc.code, exc.description) from exc

    prompt = values.get("prompt", "")
    current = await signed_in(request, session)
    max_age = values.get("max_age", "")
    too_old = (
        current is not None
        and max_age.isdigit()
        and time.time() - current[0].auth_time.timestamp() > int(max_age)
    )
    if current is None or prompt == "login" or too_old:
        if prompt == "none":
            raise refuse("login_required")
        kept = [(k, v) for k, v in parse_qsl(query) if k not in ("prompt", "max_age")]
        return RedirectResponse(f"/login?{urlencode({'next': f'/oauth/authorize?{urlencode(kept)}'})}", 303)
    login, user = current
    if client.restricted_to is not None and client.restricted_to != user.id:
        raise refuse("access_denied", "this sandbox application only accepts its developer")

    if decision == "deny":
        raise refuse("access_denied")
    if decision == "allow":
        await oauth.remember_consent(session, client, user, scopes)
    elif prompt == "consent" or await oauth.needs_consent(session, client, user, scopes):
        if prompt == "none":
            raise refuse("consent_required")
        return render(
            request,
            "consent.html",
            client_name=client.name,
            scopes=scopes,
            user_email=user.email,
            redirect_host=urlsplit(redirect_uri).hostname or redirect_uri,
            request_query=query,
        )
    try:
        await service.join_product(session, user.id, client.product_slug)
    except AppError as exc:
        raise refuse("access_denied", exc.message) from exc
    code = await oauth.issue_code(
        session, client, login, redirect_uri, scopes, values.get("nonce", "")[:255] or None, challenge
    )
    await session.commit()
    target = oauth.with_query(
        redirect_uri, code=code, state=values.get("state"), iss=get_settings().public_url
    )
    if decision is None:
        return RedirectResponse(target, 303)
    return message(request, TEXTS[language(request)]["redirecting"], location=target)


@router.get("/oauth/authorize")
async def authorize(request: Request, session: SessionDep) -> Response:
    try:
        limit(request, "authorize", 60)
        return await _authorize(request, session, request.url.query, None)
    except _Refused as refused:
        return RedirectResponse(refused.location, 303)
    except AppError as error:
        return failure(request, error, "/account")


@router.post("/oauth/authorize")
async def decide(
    request: Request, session: SessionDep, request_query: Annotated[str, Form(alias="request")],
    decision: Field, csrf: Field,
) -> Response:  # fmt: skip
    try:
        check_form(request, csrf)
        return await _authorize(request, session, request_query, "allow" if decision == "allow" else "deny")
    except _Refused as refused:
        t = TEXTS[language(request)]
        return message(request, t["redirecting"], location=refused.location)
    except AppError as error:
        return failure(request, error, "/account")


@router.get("/oauth/logout")
async def end_session(
    request: Request,
    session: SessionDep,
    id_token_hint: str | None = None,
    post_logout_redirect_uri: str | None = None,
    state: str | None = None,
) -> Response:
    """RP-initiated logout. Without a valid hint the user is asked first, so nobody can be signed out by a link."""
    t = TEXTS[language(request)]
    claims: dict[str, Any] = {}
    if id_token_hint:
        try:
            header = jwt.get_unverified_header(id_token_hint)
            key = keyring().public[str(header.get("kid"))]
            claims = jwt.decode(
                id_token_hint,
                key,
                algorithms=["ES256"],
                issuer=get_settings().public_url,
                options={"verify_exp": False, "verify_aud": False},
            )
        except (jwt.PyJWTError, KeyError):
            claims = {}
    client = await oauth.active_client(session, str(claims.get("aud"))) if claims else None
    current = await signed_in(request, session)
    if client is None or "sid" not in claims or (current and str(current[0].id) != claims["sid"]):
        return message(request, t["logout_question"], form_action="/logout", button=t["logout"])
    await service.revoke_sessions(session, uuid.UUID(claims["sub"]), only=uuid.UUID(claims["sid"]))
    await session.commit()
    registered = next((u for u in client.post_logout_redirect_uris if u == post_logout_redirect_uri), None)
    if registered:
        response: Response = RedirectResponse(oauth.with_query(registered, state=state), 303)
    else:
        response = message(request, t["logged_out"], link="/login", link_text=t["login"])
    drop_cookie(response, "session")
    return response


@router.post("/logout")
async def logout(request: Request, session: SessionDep, csrf: Field) -> Response:
    try:
        check_form(request, csrf)
    except AppError as error:
        return failure(request, error, "/account")
    current = await signed_in(request, session)
    if current is not None:
        await service.revoke_sessions(session, current[1].id, only=current[0].id)
        await session.commit()
    t = TEXTS[language(request)]
    response = message(request, t["logged_out"], link="/login", link_text=t["login"])
    drop_cookie(response, "session")
    return response


# --- account ----------------------------------------------------------------------------------------------------


async def _account(
    request: Request, session: SessionDep, login: Session, user: User, status: int = 200, **values: Any
) -> Response:
    telegram = await session.scalar(
        select(Identity.id).where(Identity.user_id == user.id, Identity.provider == "telegram")
    )
    apps = (
        await session.execute(
            select(OAuthClient.id, OAuthClient.name)
            .join(ClientGrant, ClientGrant.client_id == OAuthClient.id)
            .where(ClientGrant.user_id == user.id)
        )
    ).all()
    events = (
        await session.scalars(
            select(SecurityEvent)
            .where(SecurityEvent.user_id == user.id)
            .order_by(SecurityEvent.id.desc())
            .limit(10)
        )
    ).all()
    return render(
        request,
        "account.html",
        status,
        wide=True,
        user=user,
        current=login.id,
        sessions=await service.active_sessions(session, user.id),
        consents=await service.consents(session, user.id),
        telegram=telegram,
        factor=await factors.active(session, user.id),
        recovery_left=await factors.recovery_left(session, user.id),
        apps=apps,
        events=events,
        **values,
    )


@router.get("/")
async def home() -> Response:
    return RedirectResponse("/account", 303)


@router.get("/account")
async def account(request: Request, session: SessionDep) -> Response:
    current = await signed_in(request, session)
    return await _account(request, session, *current) if current else RedirectResponse("/login", 303)


@router.get("/account/export")
async def export(request: Request, session: SessionDep) -> Response:
    current = await signed_in(request, session)
    if current is None:
        return RedirectResponse("/login", 303)
    limit(request, "export", 5)
    data = jsonable_encoder(await lifecycle.export_user(session, current[1].id))
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="wanger-data.json"'})


@router.post("/account/{action}")
async def account_action(request: Request, session: SessionDep, action: str) -> Response:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    current = await signed_in(request, session)
    if current is None:
        return RedirectResponse("/login", 303)
    login, user = current
    try:
        check_form(request, form.get("csrf", ""))
        limit(request, "account", 30)
        if action == "profile":
            user.display_name = form.get("display_name", "").strip()[:120]
            if form.get("locale") in TEXTS:
                user.locale = form["locale"]
        elif action == "end-session":
            await service.revoke_sessions(session, user.id, only=uuid.UUID(form.get("session_id", "")))
            service.record(session, user.id, "session_revoked", device(request))
        elif action == "end-others":
            await service.revoke_sessions(session, user.id, keep=login.id)
            service.record(session, user.id, "other_sessions_revoked", device(request))
        elif action == "consent" and form.get("purpose") in CONSENT_PURPOSES:
            await service.set_consent(session, user.id, form["purpose"], form.get("granted") == "1")
        elif action == "remove-app":
            await oauth.revoke_grant(session, user.id, form.get("client_id", ""))
        elif action == "telegram-code":
            code = await service.issue_token(session, user.id, "link_telegram")
            await session.commit()
            return await _account(request, session, login, user, code=code)
        elif action in ("factor-start", "factor-confirm"):
            # Somebody at an unlocked computer must not be able to lock the owner out.
            try:
                service.require_recent_login(login.auth_time)
            except AppError:
                return RedirectResponse("/login", 303)
            if action == "factor-start":
                secret, picture = await factors.start(session, user)
                await session.commit()
                return await _account(
                    request, session, login, user, factor_secret=secret, factor_picture=picture
                )
            codes = await factors.confirm(session, user, form.get("code", ""))
            # This session has just proven both factors.
            login.auth_method = f"{login.auth_method.split('+')[0]}+{factors.METHOD}"
            service.record(session, user.id, "second_factor_on", device(request))
            await service.system_mail(
                session, user, "second_factor_on", link=f"{get_settings().public_url}/account"
            )
            await session.commit()
            return await _account(request, session, login, user, recovery_codes=codes)
        elif action == "factor-remove":
            await factors.check(session, user.id, form.get("code", ""), request.state.client_ip)
            await factors.remove(session, user.id)
            login.auth_method = login.auth_method.split("+")[0]
            service.record(session, user.id, "second_factor_off", device(request))
            await service.system_mail(
                session, user, "second_factor_off", link=f"{get_settings().public_url}/account"
            )
        elif action == "delete":
            if not user.email or not same(form.get("confirm", "").strip().lower(), user.email):
                raise invalid("wrong_confirmation", "The e-mail does not match your account")
            try:
                service.require_recent_login(login.auth_time)
            except AppError:
                return RedirectResponse("/login", 303)
            await service.delete_account(session, user.id)
            await session.commit()
            response = message(request, TEXTS[language(request)]["deleted"])
            drop_cookie(response, "session")
            return response
        else:
            raise invalid("unknown_action", "Unknown action")
        await session.commit()
    except AppError as error:
        await session.rollback()
        return failure(request, error, "/account")
    except ValueError:
        return failure(request, invalid("invalid_request", "The request is not valid"), "/account")
    return RedirectResponse("/account", 303)
