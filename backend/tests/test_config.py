"""Feature flags and product settings."""

from __future__ import annotations

import uuid

from tests.helpers import World
from wanger_platform.modules.config.service import in_share


async def test_flags_reach_the_product(world: World) -> None:
    owner, service, person = await world.owner(), await world.service("bots"), await world.member("bots")
    path = "/v1/admin/config/bots/flags/new_menu"
    await owner("PUT", path, json={"enabled": True, "percentage": 0})
    mine = f"/v1/config?user_id={person.id}"
    assert (await service("GET", mine))["flags"] == {"new_menu": False}
    # A tester gets it although nobody else does.
    await owner("PUT", f"{path}/users/{person.id}", 204, json={"enabled": True})
    assert (await service("GET", mine))["flags"] == {"new_menu": True}
    assert (await service("GET", "/v1/config"))["flags"] == {"new_menu": False}
    assert [u["user_id"] for u in await owner("GET", f"{path}/users")] == [str(person.id)]
    # The emergency switch beats everything.
    await owner("PUT", path, json={"enabled": False, "percentage": 100})
    assert (await service("GET", mine))["flags"] == {"new_menu": False}
    await owner("DELETE", f"{path}/users/{person.id}", 204)
    await owner("DELETE", path, 204)
    assert (await service("GET", mine))["flags"] == {}
    actions = [e["action"] for e in (await owner("GET", "/v1/admin/audit?action=flag."))["items"]]
    assert actions == ["flag.deleted", "flag.user_removed", "flag.saved", "flag.user_set", "flag.saved"]


def test_shares_are_stable_and_fair() -> None:
    people = [uuid.uuid5(uuid.NAMESPACE_DNS, str(n)) for n in range(4000)]
    chosen = {p for p in people if in_share("new_menu", p, 25)}
    assert 850 < len(chosen) < 1150
    assert chosen <= {p for p in people if in_share("new_menu", p, 50)}, "raising the share takes nobody out"
    assert chosen != {p for p in people if in_share("other", p, 25)}


async def test_the_products_own_value_wins(world: World) -> None:
    owner, service = await world.owner(), await world.service("bots")
    for product, value in (("*", 10), ("bots", {"max": 3})):
        await owner("PUT", f"/v1/admin/config/{product}/settings/limits", json={"value": value})
        await owner("PUT", f"/v1/admin/config/{product}/flags/f1", json={"enabled": product == "*"})
    assert await service("GET", "/v1/config") == {"flags": {"f1": False}, "settings": {"limits": {"max": 3}}}
    other = await world.service("duo")
    assert await other("GET", "/v1/config") == {"flags": {"f1": True}, "settings": {"limits": 10}}
    assert [s["value"] for s in await owner("GET", "/v1/admin/config/bots/settings")] == [{"max": 3}]
    await owner("DELETE", "/v1/admin/config/bots/settings/limits", 204)
    assert (await service("GET", "/v1/config"))["settings"] == {"limits": 10}


async def test_apps_only_see_public_values(world: World) -> None:
    owner = await world.owner()
    for name, public in (("shown", True), ("hidden", False)):
        await owner("PUT", f"/v1/admin/config/duo/settings/{name}", json={"value": 1, "public": public})
        await owner("PUT", f"/v1/admin/config/duo/flags/{name}", json={"enabled": True, "public": public})
    player = await (await world.member("duo")).in_product("duo")
    assert await player("GET", "/v1/me/config") == {"flags": {"shown": True}, "settings": {"shown": 1}}


async def test_config_refusals(world: World) -> None:
    owner, admin, stranger = (
        await world.owner(),
        await world.staff("admin", "bots"),
        await world.member("duo"),
    )
    body = {"value": 1}
    await owner.refused(400, "secret_setting", "PUT", "/v1/admin/config/bots/settings/api_key", json=body)
    await owner.refused(422, "validation_error", "PUT", "/v1/admin/config/bots/settings/Big", json=body)
    huge = {"value": "x" * 11_000}
    await owner.refused(422, "validation_error", "PUT", "/v1/admin/config/bots/settings/text", json=huge)
    await admin("PUT", "/v1/admin/config/bots/settings/text", json=body)
    for product in ("duo", "*"):
        await admin.refused(404, "not_found", "PUT", f"/v1/admin/config/{product}/settings/text", json=body)
        await admin.refused(404, "not_found", "GET", f"/v1/admin/config/{product}/flags")
    service = await world.service("bots")
    await service.refused(404, "not_found", "GET", f"/v1/config?user_id={stranger.id}")
    weak = await world.service("bots", "users:read")
    await weak.refused(403, "missing_scope", "GET", "/v1/config")


async def test_changes_are_announced(world: World) -> None:
    owner = await world.owner()
    await owner("PUT", "/v1/admin/config/bots/settings/text", json={"value": "a"})
    assert [r[0] for r in await world.sql("SELECT type FROM connect.events")] == ["config.changed"]
