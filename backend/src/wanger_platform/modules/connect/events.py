"""What webhooks contain. Part of the contract: fields are added, never removed. Tests hold every event against this."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Header
from pydantic import BaseModel, ConfigDict


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UserDeleted(_Data):
    user_id: uuid.UUID


class SubscriptionUpdated(_Data):
    user_id: uuid.UUID
    plan: str
    status: str


class TicketCreated(_Data):
    ticket_id: uuid.UUID
    number: int
    kind: str


class IncidentUpdated(_Data):
    incident_id: uuid.UUID
    status: Literal["investigating", "identified", "monitoring", "resolved"]
    components: list[str]


class ConfigChanged(_Data):
    """Empty: read `GET /v1/config` again."""


EVENTS: dict[str, type[_Data]] = {
    "user.deleted": UserDeleted,
    "subscription.updated": SubscriptionUpdated,
    "ticket.created": TicketCreated,
    "incident.updated": IncidentUpdated,
    "config.changed": ConfigChanged,
}


class _Envelope(BaseModel):
    id: uuid.UUID
    product: str
    created_at: datetime


Signature = Annotated[
    str, Header(alias="Wanger-Signature", description='t=<time>,v1=<HMAC-SHA-256 of "t.body">')
]


def document(webhooks: APIRouter) -> None:
    """Describe the events in the published API, under `webhooks`."""
    for name, data in EVENTS.items():
        title = f"{data.__name__}Event"
        fields = {"type": Literal[name], "data": data}
        envelope = type(title, (_Envelope,), {"__annotations__": fields, "__module__": __name__})

        def receive(body: envelope, wanger_signature: Signature) -> None:  # type: ignore[valid-type]
            """Answer with any 2xx within the time limit. Deliveries can repeat: remember the `id`."""

        receive.__annotations__ = {
            "body": Annotated[envelope, Body()],
            "wanger_signature": Signature,
            "return": None,
        }
        webhooks.post(name, name=name, tags=["Webhooks"], operation_id=f"webhook_{name.replace('.', '_')}")(
            receive
        )
