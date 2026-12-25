"""The starting data every installation needs. Safe to run again: existing rows keep what people changed."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from wanger_platform.core.config import get_settings
from wanger_platform.core.scopes import PLATFORM_PRODUCT, USER_SCOPES
from wanger_platform.modules.billing.models import Plan
from wanger_platform.modules.connect.models import Product
from wanger_platform.modules.identity.models import OAuthClient
from wanger_platform.modules.status.models import Component
from wanger_platform.modules.support.models import Category

# slug, Persian name, English name, status, sensitive. `planned`: registered, not connected to the platform yet.
PRODUCTS = [
    (PLATFORM_PRODUCT, "حساب Wanger", "Wanger ID", "active", False),
    ("architect", "Wanger Architect", "Wanger Architect", "planned", False),
    ("academy", "Wanger Academy", "Wanger Academy", "planned", False),
    ("couples", "Wanger Couples", "Wanger Couples", "planned", True),
    ("medtrack", "Wanger MedTrack", "Wanger MedTrack", "planned", True),
    ("duo", "ARAZ DUO", "ARAZ DUO", "planned", False),
    ("bots", "ربات‌های Wanger", "Wanger Bots", "planned", False),
    ("news", "ربات‌های خبری Wanger", "Wanger News Bots", "planned", False),
    ("sec", "Wanger GroupGuard", "Wanger GroupGuard", "planned", False),
    ("overthinkers", "Wanger Overthinkers", "Wanger Overthinkers", "planned", False),
]

# Monthly credits and limits start at zero on purpose: they are a business decision, made in the dashboard.
PLANS = [
    ("free", "رایگان", "Free", 0),
    ("student", "دانشجویی", "Student", 10),
    ("professional", "حرفه‌ای", "Professional", 20),
    ("studio", "استودیو", "Studio", 30),
    ("enterprise", "سازمانی", "Enterprise", 40),
]

CATEGORIES = [
    ("account", "حساب و ورود", "Account and sign-in"),
    ("billing", "پلن و اعتبار", "Plan and credits"),
    ("technical", "مشکل فنی", "Technical problem"),
    ("privacy", "حریم خصوصی", "Privacy"),
    ("other", "موضوع دیگر", "Something else"),
]

DASHBOARD_CLIENT = "wanger-dashboard"


async def seed(session: AsyncSession) -> None:
    settings = get_settings()
    products = [
        {"slug": slug, "name_fa": fa, "name_en": en, "status": status, "sensitive": sensitive}
        for slug, fa, en, status, sensitive in PRODUCTS
    ]
    await session.execute(insert(Product).values(products).on_conflict_do_nothing())
    plans = [{"code": c, "name_fa": fa, "name_en": en, "rank": rank} for c, fa, en, rank in PLANS]
    await session.execute(insert(Plan).values(plans).on_conflict_do_nothing())
    categories = [{"slug": s, "name_fa": fa, "name_en": en} for s, fa, en in CATEGORIES]
    await session.execute(insert(Category).values(categories).on_conflict_do_nothing())
    uris = {
        "redirect_uris": [f"{settings.dashboard_url}/callback"],
        "post_logout_redirect_uris": [f"{settings.dashboard_url}/"],
        "scopes": sorted(USER_SCOPES),
    }
    await session.execute(
        insert(OAuthClient)
        .values(
            id=DASHBOARD_CLIENT,
            product_slug=PLATFORM_PRODUCT,
            name="Wanger Dashboard",
            kind="public",
            first_party=True,
            status="active",
            **uris,
        )
        .on_conflict_do_update(index_elements=["id"], set_=uris)
    )
    await session.execute(
        insert(Component)
        .values(
            slug="platform-api",
            product_slug=PLATFORM_PRODUCT,
            name_fa="ورود و API مرکزی",
            name_en="Sign-in and central API",
            probe_url=f"{settings.public_url}/readyz" if settings.is_deployed else None,
        )
        .on_conflict_do_nothing()
    )
    await session.commit()
