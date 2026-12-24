"""The private admin's list of the browsers that are paired with a robot's board."""
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from core.admin.server import create_app
from core.portal import digest
from tests.test_admin_api import Client, GUARD
from tests.test_board_pairing import STORE, home, paired, robot, server, state  # noqa: F401
from tests.test_board_routes import isolated  # noqa: F401
from tests.test_portal import run


@run
async def test_admin_row_has_no_list_while_off(home):  # noqa: F811
    def rows(registry):
        service = SimpleNamespace(scope=registry.resolve_robot("unit1"), config={}, overview=lambda: {"devices": {"unit1": {}}})
        registry.services_for = lambda scope: service
        return Client(create_app(service, registry)).json("/api/boards")
    assert (await rows(home.registry))[0]["paired"] == []
    home.registry.pairings = None
    assert "paired" not in (await rows(home.registry))[0]


@run
async def test_admin_lists_and_removes(home):  # noqa: F811
    def service(scope):
        return SimpleNamespace(scope=scope, config={}, overview=lambda: {"devices": {scope.device_id: {}}})
    home.registry.services_for = service
    one, two = home.registry.resolve_robot("unit1"), home.registry.resolve_robot("unit2")
    private = Client(create_app(service(one), home.registry))
    async with server(home) as client:
        keys = [await paired(home, client) for _ in range(3)]
        foreign = await paired(home, client, robot(home, "unit2"))
        assert (await client.post("/api/boards/unpair-all", json={"device": "unit1"})).status == 404

        async def change(path, body, status=200, scope=one, **options):
            response = await private.post(f"/api/boards/{path}?scope={scope.key}", json=body, headers=GUARD, **options)
            assert response.status == status
            return json.loads(response.body) if status == 200 else None

        row, = await private.json("/api/boards")
        today = date.today().isoformat()
        assert row["paired"] == [dict(id=home.pairings.rows[digest(k)]["id"], name="Táblagép, Chrome", paired=today, used=today) for k in keys]
        theirs = home.pairings.rows[digest(foreign)]["id"]
        assert (await private.post("/api/boards/unpair-all", json={"device": "unit1"})).status == 403
        await change("unpair", {"device": "unit2", "id": theirs}, 400)
        await change("unpair-all", {"device": "unit2"}, 400)
        await change("unpair", {"device": "unit1", "id": theirs}, 400)
        await change("unpair", {"device": "unit1"}, 400)
        await change("unpair", {"device": "unit1", "id": None}, 400)
        assert len(home.pairings.rows) == 4
        link = row["url"]
        after, = await change("unpair", {"device": "unit1", "id": row["paired"][0]["id"]})
        assert after["paired"] == row["paired"][1:] and after["url"] == link and await state(client, keys[0]) == {"paired": False}
        with patch(STORE, side_effect=OSError):
            response = await private.post(f"/api/boards/unpair-all?scope={one.key}", json={"device": "unit1"}, headers=GUARD)
            assert response.status == 500 and "visszatérhet" in json.loads(response.body)["error"]
            assert await state(client, keys[1]) == {"paired": False}
        assert (await private.json("/api/boards"))[0]["paired"] == [] and (await state(client, foreign))["paired"]
        assert (await change("unpair-all", {"device": "unit2"}, scope=two))[0]["paired"] == []
