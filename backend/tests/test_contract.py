"""The check that keeps /v1 compatible (contracts/compatible.py) must itself notice breaks."""

from __future__ import annotations

import copy
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

CONTRACTS = Path(__file__).parents[2] / "contracts"
_spec = importlib.util.spec_from_file_location("compatible", CONTRACTS / "compatible.py")
assert _spec and _spec.loader
compatible = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compatible)
CONTRACT = json.loads((CONTRACTS / "openapi.json").read_text())


def _field(schema: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda contract: contract["components"]["schemas"][schema]


BREAKS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "operation removed": lambda c: c["paths"].pop("/v1/plans"),
    "answer field removed": lambda c: _field("ConfigOut")(c)["properties"].pop("flags"),
    "new required input": lambda c: _field("FlagIn")(c)["required"].append("description"),
    "type changed": lambda c: _field("FlagIn")(c)["properties"]["percentage"].update(type="string"),
    "webhook removed": lambda c: c["webhooks"].pop("user.deleted"),
    "webhook field removed": lambda c: _field("TicketCreated")(c)["properties"].pop("number"),
    "answer may be null": lambda c: _field("JobOverview")(c)["properties"].update(
        waiting_seconds={"anyOf": [{"type": "integer"}, {"type": "null"}]}
    ),
}


@pytest.mark.parametrize("name", BREAKS)
def test_breaks_are_found(name: str) -> None:
    changed = copy.deepcopy(CONTRACT)
    BREAKS[name](changed)
    assert compatible.problems(CONTRACT, changed)


def test_growing_is_fine() -> None:
    before = copy.deepcopy(CONTRACT)
    before["paths"].pop("/v1/config")
    _field("ConfigOut")(before)["properties"].pop("settings")
    assert compatible.problems(before, CONTRACT) == []
    assert compatible.problems(CONTRACT, CONTRACT) == []
