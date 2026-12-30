"""Client for the Wanger Platform.

from wanger_sdk import WangerPlatform            # or AsyncWangerPlatform, with the same methods

wanger = WangerPlatform("https://id.example.com", api_key)
wanger.consume_credits(user_id, 2, "ai")
"""

from wanger_sdk.client import AsyncWangerPlatform, WangerError, WangerPlatform
from wanger_sdk.verify import TokenVerifier, WebhookEvent, verify_webhook

__all__ = [
    "AsyncWangerPlatform",
    "TokenVerifier",
    "WangerError",
    "WangerPlatform",
    "WebhookEvent",
    "verify_webhook",
]
