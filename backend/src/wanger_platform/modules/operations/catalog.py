"""What the staff is told about, whom it concerns, and the words."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    severity: (
        str  # info: a message without a state; warning and critical stay open until they end or are closed
    )
    roles: tuple[str, ...]
    page: str  # of the dashboard
    texts: dict[str, tuple[str, str]]
    ended: dict[str, tuple[str, str]] | None = None
    # About one day: when somebody has closed it, the same day does not open it again.
    once: bool = False


KINDS = {
    "component_down": Kind(
        "critical",
        ("owner", "admin"),
        "/admin/status",
        {
            "fa": ("{component} در دسترس نیست", "بررسی خودکار چند بار پشت سر هم از {component} پاسخ نگرفت."),
            "en": ("{component} is down", "The automatic check got no answer from {component} several times in a row."),
        },
        {
            "fa": ("{component} دوباره کار می‌کند", "{component} دوباره پاسخ می‌دهد."),
            "en": ("{component} is back", "{component} is answering again."),
        },
    ),
    "job_failed": Kind(
        "warning",
        ("owner",),
        "/admin/operations",
        {
            "fa": ("یک کار پس‌زمینه شکست خورد", "کار «{job}» بعد از همه‌ی تلاش‌ها انجام نشد. از داشبورد دوباره اجرایش کنید."),
            "en": ("A background job failed", "“{job}” did not succeed after all attempts. You can run it again in the dashboard."),
        },
    ),
    "cost_high": Kind(
        "warning",
        ("owner", "admin"),
        "/admin",
        {
            "fa": ("هزینه‌ی امروز {product} بالا رفت", "هزینه‌ی سرویس‌های بیرونی {product} در {day} به {amount} دلار رسید."),
            "en": ("High cost today in {product}", "Outside services of {product} cost {amount} US dollars on {day}."),
        },
        once=True,
    ),
    "usage_unusual": Kind(
        "warning",
        ("owner", "admin"),
        "/admin",
        {
            "fa": ("مصرف غیرعادی در {product}", "{product} در {day} به {amount} {what} رسید؛ روز معمولش حدود {usual} است."),
            "en": ("Unusual use in {product}", "{product} reached {amount} {what} on {day}; a usual day has about {usual}."),
        },
        once=True,
    ),
    "messages_failing": Kind(
        "warning",
        ("owner",),
        "/admin",
        {
            "fa": ("اعلان‌ها به کاربران نمی‌رسند", "در دو ساعت گذشته {failed} از {total} پیام «{channel}» فرستاده نشد. آخرین خطا: {error}"),
            "en": ("Notifications are not arriving", "In the last two hours {failed} of {total} “{channel}” messages failed. Last error: {error}"),
        },
        {
            "fa": ("اعلان‌ها دوباره می‌رسند", "پیام‌های «{channel}» دوباره فرستاده می‌شوند."),
            "en": ("Notifications arrive again", "“{channel}” messages are being sent again."),
        },
    ),
    "webhook_disabled": Kind(
        "info",
        ("owner", "admin"),
        "/admin/products",
        {
            "fa": ("یک وب‌هوک {product} خاموش شد", "گیرنده بارها پاسخ نداد، پس ارسال به {host} متوقف شد. بعد از تعمیر دوباره روشنش کنید."),
            "en": ("A webhook of {product} was switched off", "{host} failed too many times in a row. Switch it on again after the repair."),
        },
    ),
    "database_full": Kind(
        "critical",
        ("owner",),
        "/admin/operations",
        {
            "fa": ("پایگاه داده رو به پر شدن است", "{used} از {limit} مگابایت پر شده است. در سقف، نوشتن متوقف می‌شود."),
            "en": ("The database is filling up", "{used} of {limit} MB are used. Writing stops at the limit."),
        },
    ),
    "new_ticket": Kind(
        "info",
        ("owner", "admin", "support"),
        "/admin/tickets",
        {
            "fa": ("تیکت تازه برای {product}", "دست‌کم یک تیکت تازه منتظر پاسخ است."),
            "en": ("New ticket for {product}", "At least one new ticket is waiting for an answer."),
        },
    ),
}  # fmt: skip


def words(kind: Kind, locale: str, values: dict[str, str], *, ended: bool = False) -> tuple[str, str]:
    title, body = ((kind.ended or kind.texts) if ended else kind.texts)[locale]
    return title.format_map(values), body.format_map(values)  # our own templates, plain string values
