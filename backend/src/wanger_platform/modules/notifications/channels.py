"""How a message leaves the platform. Each function raises `Temporary` (try again) or `Permanent` (do not)."""

from __future__ import annotations

import html
import json
import logging

import httpx

from wanger_platform.core import outbound
from wanger_platform.core.config import get_settings
from wanger_platform.modules.notifications import webpush

log = logging.getLogger("wanger.notifications")

# Where the console provider puts mail in development and tests.
console_outbox: list[dict[str, str]] = []


class Temporary(Exception):
    pass


class Permanent(Exception):
    pass


async def _post(name: str, url: str, headers: dict[str, str], body: dict[str, object]) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        # The exception text can contain the URL, and Telegram's URL contains the bot token.
        raise Temporary(f"{name}: {type(exc).__name__}") from None
    if response.status_code == 429 or response.status_code >= 500:
        raise Temporary(f"{name}: HTTP {response.status_code}")
    if response.status_code >= 400:
        raise Permanent(f"{name}: HTTP {response.status_code}")
    return response


def _html(text: str, link: str | None, locale: str) -> str:
    direction = "rtl" if locale == "fa" else "ltr"
    parts = "".join(
        f'<p><a href="{html.escape(p, quote=True)}">{html.escape(p)}</a></p>'
        if p.startswith(("https://", "http://"))
        else f"<p>{html.escape(p)}</p>"
        for p in [*text.split("\n\n"), *([link] if link else [])]
    )
    return f'<div dir="{direction}" style="font-family:sans-serif;font-size:16px">{parts}</div>'


async def send_email(to: str, subject: str, text: str, link: str | None, locale: str) -> None:
    settings = get_settings()
    subject = " ".join(subject.split())
    markup = _html(text, link, locale)
    plain = f"{text}\n\n{link}" if link else text
    key = settings.email_api_key.get_secret_value()
    if settings.email_provider == "console":
        console_outbox.append({"to": to, "subject": subject, "text": plain})
        del console_outbox[:-200]
        if settings.environment == "development":
            print(f"\n--- mail to {to}: {subject}\n{plain}\n---", flush=True)
        else:
            log.warning("no mail provider is configured; a message was not sent")
        if settings.is_deployed:
            raise Permanent("no mail provider is configured")
    elif settings.email_provider == "resend":
        await _post(
            "resend",
            "https://api.resend.com/emails",
            {"Authorization": f"Bearer {key}"},
            {"from": settings.email_from, "to": [to], "subject": subject, "text": plain, "html": markup},
        )
    else:
        name, _, address = settings.email_from.rpartition("<")
        await _post(
            "brevo",
            "https://api.brevo.com/v3/smtp/email",
            {"api-key": key},
            {
                "sender": {"name": name.strip() or "Wanger", "email": address.rstrip("> ")},
                "to": [{"email": to}],
                "subject": subject,
                "textContent": plain,
                "htmlContent": markup,
            },
        )


async def send_telegram(chat_id: str, title: str, body: str, link: str | None) -> None:
    token = get_settings().telegram_bot_token.get_secret_value()
    if not token:
        raise Permanent("telegram is not configured")
    text = "\n".join(filter(None, (title, body, link)))
    await _post(
        "telegram", f"https://api.telegram.org/bot{token}/sendMessage", {}, {"chat_id": chat_id, "text": text}
    )


async def send_push(endpoint: str, p256dh: str, auth: str, message: dict[str, str | None]) -> bool:
    """False when the browser's subscription is gone and should be deleted."""
    if not get_settings().vapid_private_key.get_secret_value():
        raise Permanent("web push is not configured")
    message = {**message, "body": (message.get("body") or "")[:500]}  # one push record holds under 4 kB
    body = webpush.encrypt(json.dumps(message, ensure_ascii=False).encode(), p256dh, auth)
    try:
        status = await outbound.request(
            "POST", endpoint, content=body, headers=webpush.vapid_headers(endpoint)
        )
    except outbound.UnsafeTarget as exc:
        raise Permanent(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise Temporary(f"push: {type(exc).__name__}") from exc
    if status in (404, 410):
        return False
    if status == 429 or status >= 500:
        raise Temporary(f"push: HTTP {status}")
    if status >= 400:
        raise Permanent(f"push: HTTP {status}")
    return True
