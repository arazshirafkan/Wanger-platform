"""Texts the platform itself sends."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PLACEHOLDER = re.compile(r"\{([a-z_]{1,40})\}")


def render(template: str, values: dict[str, object]) -> str:
    """Plain replacement. `str.format` would let a template reach attributes of the values."""
    return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")), template)


def placeholders(template: str) -> set[str]:
    return set(_PLACEHOLDER.findall(template))


@dataclass(frozen=True)
class PlatformEvent:
    category: str
    channels: tuple[str, ...]
    texts: dict[str, tuple[str, str]]


PLATFORM_EVENTS = {
    "billing.credits_low": PlatformEvent(
        "transactional",
        ("web_push",),
        {
            "fa": ("اعتبار شما رو به پایان است", "{balance} اعتبار باقی مانده است."),
            "en": ("Your credits are running low", "{balance} credits are left."),
        },
    ),
    "billing.subscription_changed": PlatformEvent(
        "transactional",
        ("email",),
        {
            "fa": ("پلن شما تغییر کرد", "پلن فعال شما اکنون «{plan}» است."),
            "en": ("Your plan changed", "Your current plan is “{plan}”."),
        },
    ),
    "support.reply": PlatformEvent(
        "transactional",
        ("email", "telegram", "web_push"),
        {
            "fa": ("پاسخ تازه به تیکت شما", "به تیکت {number} پاسخ داده شد."),
            "en": ("New reply to your ticket", "There is a reply to ticket {number}."),
        },
    ),
}

# Account mail: (subject, text). `{link}` stands on its own line.
MAILS: dict[str, dict[str, tuple[str, str]]] = {
    "verify_email": {
        "fa": (
            "تأیید ایمیل حساب Wanger",
            "برای تأیید ایمیل خود این لینک را باز کنید:\n\n{link}\n\n"
            "لینک ۲۴ ساعت معتبر است. اگر شما حساب نساخته‌اید، این پیام را نادیده بگیرید.",
        ),
        "en": (
            "Confirm your Wanger account",
            "Open this link to confirm your e-mail address:\n\n{link}\n\n"
            "The link works for 24 hours. If you did not create an account, ignore this message.",
        ),
    },
    "already_registered": {
        "fa": (
            "شما از قبل حساب Wanger دارید",
            "کسی خواست با این ایمیل حساب بسازد، اما حساب شما از قبل وجود دارد. ورود یا بازیابی رمز:\n\n{link}\n\n"
            "اگر شما نبودید، لازم نیست کاری بکنید.",
        ),
        "en": (
            "You already have a Wanger account",
            "Someone tried to register with this address, but you already have an account. Sign in or reset your "
            "password here:\n\n{link}\n\nIf this was not you, there is nothing to do.",
        ),
    },
    "reset_password": {
        "fa": (
            "بازیابی رمز Wanger",
            "برای انتخاب رمز تازه این لینک را باز کنید:\n\n{link}\n\n"
            "لینک فقط یک بار و برای مدت کوتاهی کار می‌کند. اگر شما نخواسته‌اید، این پیام را نادیده بگیرید.",
        ),
        "en": (
            "Reset your Wanger password",
            "Open this link to choose a new password:\n\n{link}\n\n"
            "The link works once and only for a short time. If you did not ask for it, ignore this message.",
        ),
    },
    "password_changed": {
        "fa": (
            "رمز حساب Wanger عوض شد",
            "رمز حساب شما عوض شد و همه‌ی دستگاه‌ها خارج شدند. اگر کار شما نبود، همین حالا رمز را بازیابی کنید:\n\n{link}",
        ),
        "en": (
            "Your Wanger password changed",
            "Your password was changed and all devices were signed out. If this was not you, reset it now:\n\n{link}",
        ),
    },
    "new_device": {
        "fa": (
            "ورود به حساب Wanger از دستگاهی تازه",
            "با دستگاهی که پیش‌تر ندیده بودیم به حساب شما وارد شدند:\n\n{device}\nشبکه: {network}\nزمان: {time}\n\n"
            "اگر خودتان بودید، کاری لازم نیست. اگر نه، در این صفحه از همه‌ی دستگاه‌ها خارج شوید و رمز را عوض کنید:\n\n{link}",
        ),
        "en": (
            "New device on your Wanger account",
            "A device we had not seen before signed in to your account:\n\n{device}\nNetwork: {network}\nTime: {time}\n\n"
            "If it was you, there is nothing to do. If not, sign out all devices here and change your password:\n\n{link}",
        ),
    },
    "second_factor_on": {
        "fa": (
            "ورود دومرحله‌ای روشن شد",
            "از این پس ورود به حساب Wanger شما کد هم می‌خواهد. اگر کار شما نبود، همین حالا حساب را بررسی کنید:\n\n{link}",
        ),
        "en": (
            "Two-step verification is on",
            "Signing in to your Wanger account now needs a code too. If this was not you, check your account now:\n\n{link}",
        ),
    },
    "second_factor_off": {
        "fa": (
            "ورود دومرحله‌ای خاموش شد",
            "ورود به حساب Wanger شما دیگر کد نمی‌خواهد. اگر کار شما نبود، رمز را عوض کنید و دوباره روشنش کنید:\n\n{link}",
        ),
        "en": (
            "Two-step verification is off",
            "Signing in to your Wanger account no longer needs a code. If this was not you, change your password and "
            "switch it on again:\n\n{link}",
        ),
    },
    # To the staff. The operations module writes the words.
    "alert": {"fa": ("[Wanger] {title}", "{body}\n\n{link}"), "en": ("[Wanger] {title}", "{body}\n\n{link}")},
    "account_deleted": {
        "fa": ("حساب Wanger شما حذف شد", "حساب شما و داده‌های آن حذف شد. از همراهی شما ممنونیم."),
        "en": ("Your Wanger account was deleted", "Your account and its data were deleted. Thank you."),
    },
}

GENERIC = {
    "fa": ("پیام تازه در {product}", "برای دیدن آن وارد {product} شوید."),
    "en": ("New message in {product}", "Open {product} to read it."),
}
