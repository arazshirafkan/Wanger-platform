"""The permission catalogue. It lives in code because only code can enforce a scope; a table could drift from it."""

from __future__ import annotations

USER_SCOPES: dict[str, str] = {
    "openid": "Sign you in",
    "profile": "See your name and language",
    "email": "See your e-mail address",
    "offline_access": "Stay signed in",
    "account": "Manage your profile, devices and privacy choices",
    "billing:read": "See your plan and credits",
    "billing:manage": "Cancel your plan and redeem promotions",
    "notifications:read": "Read your notifications and change their settings",
    "support": "Open and read your support tickets",
    "developer": "Manage your developer account and applications",
    "admin": "Use the administration area",
}

SERVICE_SCOPES: dict[str, str] = {
    "users:read": "Read the basic profile of the product's own users",
    "users:link": "Register the product's Telegram users and link them to accounts",
    "entitlements:read": "Check plans and limits",
    "usage:write": "Record usage and consume quotas",
    "credits:consume": "Spend and refund AI credits for the product's own users",
    "notifications:send": "Send registered notification events",
    "notifications:manage": "Register notification events and templates",
    "webhooks:manage": "Manage the product's webhook endpoints",
    "events:publish": "Publish product events to webhooks",
    "config:read": "Read the product's feature flags and settings",
    "status:write": "Send heartbeats",
    "analytics:write": "Send analytics events",
    "analytics:read": "Read the product's own metrics",
}

# What third-party applications may ask for. Everything else is reserved for Wanger products.
THIRD_PARTY_USER_SCOPES = frozenset({"openid", "profile", "email", "offline_access"})
THIRD_PARTY_SERVICE_SCOPES = frozenset({"users:read", "webhooks:manage", "events:publish", "analytics:write"})

# The platform itself as a product: owner of the dashboard's client.
PLATFORM_PRODUCT = "wanger-id"
