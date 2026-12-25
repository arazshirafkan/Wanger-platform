"""Interface for AI-assisted support. Nothing implements it yet, by decision.

An implementation may only draft: a person approves every answer. It receives the visible conversation of one
ticket and never internal notes, contact data or other tickets. Its cost is reported like any product's AI cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Turn:
    from_user: bool
    text: str


@dataclass(frozen=True)
class Draft:
    text: str
    confidence: float
    sources: tuple[str, ...]


class SupportAssistant(Protocol):
    async def draft_reply(self, product: str, locale: str, conversation: list[Turn]) -> Draft | None: ...

    async def suggest_category(self, subject: str, text: str, categories: list[str]) -> str | None: ...
