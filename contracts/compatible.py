"""Refuses changes that break existing clients.  usage: compatible.py old.json new.json

Within /v1 the API may only grow. Removed operations, answers and answer fields, new required inputs, and changed types
are errors.
"""

from __future__ import annotations

import json
import sys
from typing import Any

Schema = dict[str, Any]


def problems(old: Schema, new: Schema) -> list[str]:
    found: list[str] = []
    seen: set[tuple[str, str, bool]] = set()

    def follow(document: Schema, schema: Schema) -> tuple[str, Schema]:
        name = schema.get("$ref", "").rsplit("/", 1)[-1]
        return name, document["components"]["schemas"][name] if name else schema

    def compare(where: str, before: Schema, after: Schema, is_input: bool) -> None:
        old_name, before = follow(old, before)
        new_name, after = follow(new, after)
        if old_name:
            if (old_name, new_name, is_input) in seen:
                return
            seen.add((old_name, new_name, is_input))
        # `X | null` and other unions: every old input must stay possible, and answers must not get new kinds.
        if "anyOf" in before or "anyOf" in after:
            kinds = [{kind(document, part) for part in side.get("anyOf", [side])} for document, side in ((old, before), (new, after))]
            lost = kinds[0] - kinds[1] if is_input else kinds[1] - kinds[0]
            if lost:
                found.append(f"{where}: {', '.join(sorted(lost))} {'is no longer accepted' if is_input else 'is new'}")
            return
        if before.get("type") != after.get("type"):
            found.append(f"{where}: type {before.get('type')} became {after.get('type')}")
            return
        if "enum" in before and is_input and "enum" in after:
            for value in set(before["enum"]) - set(after["enum"]):
                found.append(f"{where}: {value!r} is no longer accepted")
        if "items" in before and "items" in after:
            compare(f"{where}[]", before["items"], after["items"], is_input)
        old_fields, new_fields = before.get("properties", {}), after.get("properties", {})
        for name in old_fields.keys() - new_fields.keys():
            found.append(f"{where}.{name}: removed")
        if is_input:
            for name in set(after.get("required", [])) - set(before.get("required", [])):
                found.append(f"{where}.{name}: now required")
        for name in old_fields.keys() & new_fields.keys():
            compare(f"{where}.{name}", old_fields[name], new_fields[name], is_input)

    def kind(document: Schema, part: Schema) -> str:
        name, schema = follow(document, part)
        return name or str(schema.get("type", "anything"))

    for path, operations in old["paths"].items():
        for method, before in operations.items():
            where = f"{method.upper()} {path}"
            after = new["paths"].get(path, {}).get(method)
            if after is None:
                found.append(f"{where}: removed")
                continue
            old_parameters = {(p["in"], p["name"]): p for p in before.get("parameters", [])}
            new_parameters = {(p["in"], p["name"]): p for p in after.get("parameters", [])}
            for key in old_parameters.keys() - new_parameters.keys():
                found.append(f"{where}: parameter {key[1]} removed")
            for key, parameter in new_parameters.items():
                if parameter.get("required") and not old_parameters.get(key, {}).get("required"):
                    found.append(f"{where}: parameter {key[1]} now required")
                if key in old_parameters:
                    compare(f"{where}?{key[1]}", old_parameters[key]["schema"], parameter["schema"], True)
            old_body, new_body = before.get("requestBody", {}), after.get("requestBody", {})
            if new_body.get("required") and not old_body.get("required"):
                found.append(f"{where}: a body is now required")
            for media, content in old_body.get("content", {}).items():
                if media not in new_body.get("content", {}):
                    found.append(f"{where}: {media} is no longer accepted")
                else:
                    compare(f"{where} body", content["schema"], new_body["content"][media]["schema"], True)
            for status, answer in before["responses"].items():
                if not status.startswith("2"):
                    continue
                if status not in after["responses"]:
                    found.append(f"{where}: answer {status} removed")
                    continue
                for media, content in answer.get("content", {}).items():
                    now = after["responses"][status].get("content", {}).get(media)
                    if now is None:
                        found.append(f"{where}: answer {media} removed")
                    else:
                        compare(f"{where} {status}", content["schema"], now["schema"], False)
    # Webhooks are answers that the platform sends by itself.
    for name, item in old.get("webhooks", {}).items():
        now = new.get("webhooks", {}).get(name)
        if now is None:
            found.append(f"webhook {name}: removed")
            continue
        sides = [side["post"]["requestBody"]["content"]["application/json"]["schema"] for side in (item, now)]
        compare(f"webhook {name}", sides[0], sides[1], False)
    return found


if __name__ == "__main__":
    documents = []
    for name in sys.argv[1:3]:
        with open(name, encoding="utf-8") as file:
            documents.append(json.load(file))
    breaking = problems(documents[0], documents[1])
    print("\n".join(breaking) or "no breaking change")
    sys.exit(bool(breaking))
