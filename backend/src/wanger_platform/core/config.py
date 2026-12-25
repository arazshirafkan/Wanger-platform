"""Settings. Every value comes from the environment; production refuses unsafe defaults at start-up."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEV_SECRET = "development-only-secret-not-for-production"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="WP_", extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "test", "staging", "production"] = "development"
    # The public origin of this service. It is also the OpenID Connect issuer, so it must never change casually.
    public_url: str = "http://localhost:8000"
    dashboard_url: str = "http://localhost:5173"
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:5173"]
    log_level: str = "INFO"

    database_url: SecretStr = SecretStr("postgresql://wanger:wanger@localhost:5432/wanger_platform")
    database_pool_size: int = 5

    # Root secret: field encryption, pseudonyms and keyed hashes are derived from it (see core/security.py).
    secret_key: SecretStr = SecretStr(DEV_SECRET)
    # Older root secrets, comma separated: still able to decrypt, never used to encrypt.
    previous_secret_keys: Annotated[list[str], NoDecode] = []
    # EC P-256 private key (PEM). Generate one with `wanger-platform generate-secrets`.
    jwt_private_key: SecretStr = SecretStr("")
    # Retired public keys (PEM, concatenated) that must stay in the JWKS until their tokens have expired.
    jwt_previous_public_keys: str = ""

    service_requests_per_minute: int = 600
    user_requests_per_minute: int = 240

    access_token_seconds: int = 600
    session_days: int = 30
    refresh_token_days: int = 30
    # Admin rights only count when the session was opened with one of these methods. `totp` is Wanger ID's own second
    # factor, after a password or Google. `google` alone relies on the 2-step verification of the Google account.
    admin_login_methods: Annotated[list[str], NoDecode] = ["totp"]
    # Number of reverse proxies in front of the service whose X-Forwarded-For entries can be trusted.
    trusted_proxy_hops: int = 0
    # A header that the hosting's edge always overwrites with the visitor's address, such as CF-Connecting-IP. It wins
    # over the hops. Only set it when nobody can reach the service around that edge.
    client_ip_header: str = ""
    # Verified e-mail addresses that become platform owners when they sign in.
    owner_emails: Annotated[list[str], NoDecode] = []

    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")

    email_provider: Literal["console", "resend", "brevo"] = "console"
    email_api_key: SecretStr = SecretStr("")
    email_from: str = "Wanger <no-reply@localhost>"
    # Free mail plans are small. Sign-in mail always goes out; notification mail stops at this many a day.
    email_daily_notifications: int = 80
    telegram_bot_token: SecretStr = SecretStr("")
    # Proves that bounce reports come from the mail provider (POST /v1/mail/{provider}/events). Empty: refused.
    email_webhook_secret: SecretStr = SecretStr("")
    vapid_private_key: SecretStr = SecretStr("")
    vapid_public_key: str = ""
    vapid_subject: str = "mailto:admin@localhost"

    # Run the worker loop inside the API process. Free hosting has no background workers.
    embedded_worker: bool = True
    # The longest pause between two looks at the queue. The worker also wakes for the next known job, so a long
    # pause only matters when another process enqueues. Serverless PostgreSQL suspends during long pauses.
    worker_idle_seconds: float = 30.0
    status_check_minutes: int = 5
    # Lets an external scheduler run due jobs while free hosting would otherwise sleep. Empty disables the route.
    tick_secret: SecretStr = SecretStr("")

    # Alerts. 0 switches one off. Costs are what products report for one day, in US dollars.
    alert_daily_cost_usd: float = 5.0
    # Unusual use: a product's credits or requests of one day pass the floor and this many times its usual day.
    alert_usage_factor: float = 5.0
    alert_usage_min_credits: int = 1_000
    alert_usage_min_requests: int = 10_000
    # The database plan's size limit; the staff is told at 80 %. Free plans stop writing at the limit.
    database_limit_mb: int = 0

    # Tests only: lets webhooks and probes reach loopback addresses.
    allow_private_targets: bool = False

    @field_validator(
        "cors_origins", "previous_secret_keys", "admin_login_methods", "owner_emails", mode="before"
    )
    @classmethod
    def split_commas(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("jwt_private_key", "jwt_previous_public_keys", "vapid_private_key", mode="before")
    @classmethod
    def unescape_newlines(cls, value: object) -> object:
        # Hosting dashboards often store a PEM on one line.
        return value.replace("\\n", "\n") if isinstance(value, str) else value

    @field_validator("public_url", "dashboard_url")
    @classmethod
    def strip_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def is_deployed(self) -> bool:
        return self.environment in {"staging", "production"}

    @model_validator(mode="after")
    def refuse_unsafe_deployments(self) -> Settings:
        if not self.is_deployed:
            return self
        problems = []
        if len(self.secret_key.get_secret_value()) < 32 or self.secret_key.get_secret_value() == DEV_SECRET:
            problems.append("WP_SECRET_KEY must be a random value of at least 32 characters")
        if not self.jwt_private_key.get_secret_value():
            problems.append("WP_JWT_PRIVATE_KEY is required")
        if not self.public_url.startswith("https://"):
            problems.append("WP_PUBLIC_URL must use https")
        if "*" in self.cors_origins:
            problems.append("WP_CORS_ORIGINS must list exact origins")
        if self.allow_private_targets:
            problems.append("WP_ALLOW_PRIVATE_TARGETS is for tests only")
        if problems:
            raise ValueError("; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
