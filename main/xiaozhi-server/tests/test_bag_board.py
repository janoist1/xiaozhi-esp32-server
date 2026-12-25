"""The chooser of the LED bags' pictures: its client, its tool and the pictures for the page, against a pretend cloud on this machine."""
import asyncio
import dataclasses
import importlib
import json
import logging
import sys
import time
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core import board
from core.agent_policy import AgentPolicy
from core.board import bag_api, bag_change, bag_show, bag_view, download, kept as _kept, routes  # noqa: F401  Loaded before patch.dict below.
from core.board.links import links
from core.board.validation import Invalid, Scene
from core.utils import spoken_history
from tests.test_board_routes import isolated  # noqa: F401 (fixture)
from tests.test_board_tool import robot as talk, tool  # noqa: F401 (fixtures)
from tools.scenarios.fakes import Bags

OFF = [{}, {"bag_board": None}, {"bag_board": {"url": "", "token": ""}}, {"bag_board": {"url": "https://a.test"}}, {"bag_board": {"url": "http://a.test", "token": "t"}},
       {"bag_board": {"url": "https://u:p@a.test", "token": "t"}}, {"bag_board": {"url": "https://a.test/?k=1", "token": "t"}}, {"bag_board": {"url": "https://[", "token": "t"}}]
HTTPS = {"bag_board": {"url": "https://bags.test", "token": "s3cret"}}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name in ("_answers", "_gifs", "_asking"):
        getattr(bag_api, name).clear()
    monkeypatch.setattr(board.hub, "boards", {})
    monkeypatch.setattr(bag_show, "AGAIN", 0.01)

    class March(date):
        @classmethod
        def today(cls):
            return cls(2027, 3, 9)
    monkeypatch.setattr(bag_view, "date", March)


@asynccontextmanager
async def cloud(bags):
    app = web.Application()
    app.router.add_get("/{path:.*}", bags.answer)
    async with TestServer(app, host="127.0.0.1") as server:
        bags.base = f"http://127.0.0.1:{server.port}"
        yield {"bag_board": {"url": bags.base, "token": Bags.TOKEN}}


class Talk:
    """A conversation at an open board: the words of the child, the calls of the model and what the robot does."""

    def __init__(self, bags, config):
        with patch.dict(sys.modules, {"config.logger": Mock()}):
            self.tool = importlib.import_module("plugins_func.functions.bag_board")
        self.bags, self.messages, self.slow, self.answers = bags, [], None, {}
        self.conn = SimpleNamespace(device_id="a", session_id=None, sentence_id="0", turn_count=0, config=config, client_abort=False, turn_t={},
                                    dialogue=SimpleNamespace(dialogue=self.messages), func_handler=SimpleNamespace(tool_manager=self))
        self.board = board.hub.board("a")
        self.viewer = self.board.subscribe()

    async def execute_tool(self, name, arguments):
        if self.slow:
            await self.slow.wait()
        said = self.bags.robot("self.bag." + name.removeprefix("self_bag_"), arguments)
        said = self.answers.get(name, said)
        return said if isinstance(said, self.tool.ActionResponse) else self.tool.ActionResponse(self.tool.Action.REQLLM, said)

    def say(self, text):
        self.conn.turn_count += 1
        self.conn.previous_sentence_id, self.conn.sentence_id = self.conn.sentence_id, str(int(self.conn.sentence_id) + 1)
        self.messages.append(SimpleNamespace(role="user", content=text))
        self.board.times.clear()
        self.viewer.discard()

    def answer(self, text):
        spoken_history.spoken(self.conn, text)
        spoken_history.finished(self.conn, self.conn.sentence_id)

    async def call(self, action, **wanted):
        return await self.tool.bag_board(self.conn, action=action, **wanted)

    async def ask(self, said, action, **wanted):
        self.say(said)
        return (await self.call(action, **wanted)).result

    @property
    def op(self):
        return self.board.scene.items.get("bags")

    def tiles(self):
        return [f"{item['name']} {item['state']}".strip() for item in self.op["items"]]

    def did(self, tool="show_anim"):
        return [wanted for name, wanted in self.bags.calls if name == "self.bag." + tool]


def play(script, count=1, prepare=None):
    async def run():
        bags = Bags(count)
        if prepare:
            prepare(bags)
        async with cloud(bags) as config:
            await script(Talk(bags, config))
    asyncio.run(run())


# --- the switch ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("config", OFF)
def test_off_unless_it_is_configured(config):
    assert bag_api.api(config) is None
    assert not bag_show.available(SimpleNamespace(config=config))
    app = web.Application()
    routes.register(app, config=config)
    assert not any("/pic/" in str(resource) for resource in app.router.resources())


def test_the_token_is_in_no_text_and_not_in_the_admin():
    from core.admin import diagnostics

    assert "s3cret" not in repr(bag_api.api(HTTPS)) and "s3cret" not in repr(bag_view.Chooser(bag_api.api(HTTPS)))
    assert "s3cret" not in json.dumps(diagnostics.settings({**HTTPS, "Intent": {}}), default=str)
    assert "s3cret" not in json.dumps(diagnostics.mask(HTTPS))


def test_it_has_the_grant_of_the_board():
    for grants in (frozenset(), frozenset({"board_show"})):
        policy = AgentPolicy(grants=grants)
        assert policy.allows("server_plugin", board.BAGS) == bool(grants)
    # The bags belong to one household: a robot of another one never gets the address, and its robot tools are not open to it either.
    from core.device_scope import ScopeRegistry, project_config
    config = {**HTTPS, "_households": {"devices": {"owner": {}, "b": {"household": "other", "grants": ["board_show"]}}, "households": {"other": {}}, "profiles": {}}}
    with patch("core.device_scope.checked_path", side_effect=lambda root, *parts: root.joinpath(*parts)):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            scope = ScopeRegistry(config, Path(folder) / "data", Path(folder) / "tmp").resolve_robot("b")
            assert scope is None or "bag_board" not in project_config(config, scope)


@pytest.mark.parametrize("on, has_robot_tools", [(False, True), (True, False), (True, True)])
def test_tool_and_prompt_only_when_all_is_there(tool, talk, on, has_robot_tools):  # noqa: F811
    from core.providers.tools.base import ToolDefinition, ToolType

    plugin = importlib.import_module("plugins_func.functions.bag_board")
    module, conn, b = talk
    works = [True]
    patch.object(bag_show.links, "works", lambda *_: works[0]).start()
    if on:
        conn.config["bag_board"] = HTTPS["bag_board"]
    robot = Mock()
    robot.get_tools.return_value = {name: ToolDefinition(name, {"type": "function", "function": {"name": name}}, ToolType.DEVICE_MCP)
                                    for name in (bag_show.NEEDS if has_robot_tools else bag_show.NEEDS[:1])}
    conn.func_handler.tool_manager.register_executor(ToolType.DEVICE_MCP, robot)
    conn.llm.response_with_functions.side_effect = lambda *a, **k: iter([("Rendben.", None)])
    for connected in (False, True):
        viewer = b.subscribe() if connected else None
        conn.chat("Szia!")
        request = conn.llm.response_with_functions.call_args
        offered = on and has_robot_tools
        assert request.kwargs["functions"].count(plugin.DESC) == offered  # Open or closed: the lasting layer of the prompt stays as it is.
        said = json.dumps(request.args[1], ensure_ascii=False)
        assert ("while a board is connected use it" in said.lower()) == (offered and connected)
        if viewer:
            b.disconnect(viewer)
    works[0] = False  # Nobody could open a board here.
    conn.chat("Szia!")
    assert plugin.DESC not in conn.llm.response_with_functions.call_args.kwargs["functions"]
    patch.stopall()


# --- the client ----------------------------------------------------------------------------------------------------------

def test_client_reads_and_keeps_answers():
    async def script(talk):
        api, bags = bag_api.api(talk.conn.config), talk.bags
        lili, = await bag_api.bags(api)
        assert (lili.nick, lili.size, lili.round) == ("Lili", "64x64", False)
        for _ in range(2):
            found = await bag_api.catalog(api, size="64x64", pack="karacsony", limit=6, offset=6)
            assert found.total == 7 and [p.title for p in found.pictures] == ["Szánkó"] and dict(found.packs)["lany"] == "Lányos"
            state = await bag_api.state(api, lili)
        assert [s.slot for s in state.slots] == [62, 63] and state.playing == {63} and state.factory and not state.dark
        assert sum("catalog" in asked for asked in bags.asked) == 1 and sum("NR_" in asked for asked in bags.asked) == 2  # The bag is always asked anew.
        assert found.pictures[0].url.startswith(bags.base)
    play(script)


def test_what_the_state_of_a_bag_means():
    async def script(talk):
        api, row = bag_api.api(talk.conn.config), next(iter(talk.bags.bags.values()))
        bag, = await bag_api.bags(api)
        row.update(playlist=None, power=False)
        row["slots"] += [dict(slot=slot, gallery_id=None, library_id=None, label="Szia!") for slot in (84, 85)]
        state = await bag_api.state(api, bag)
        assert state.playing is None and state.dark and state.factory and [s.slot for s in state.slots] == [62, 63]
        row["slots"].append(dict(slot=50, gallery_id="tree", library_id=None, label="Fa"))
        assert not (await bag_api.state(api, bag)).factory
        row["slots"].pop()
        row["factory_deleted"] = True
        assert not (await bag_api.state(api, bag)).factory
    play(script)


@pytest.mark.parametrize("answer", [web.HTTPInternalServerError, web.HTTPFound, "no json", "[1]", "{}", '{"total": "x", "items": 1}', "x" * (bag_api.MAX_JSON + 1)])
def test_bad_answers_are_no_answers_and_nothing_leaks(answer, caplog):
    async def check():
        async def reply(request):
            if isinstance(answer, str):
                return web.Response(text=answer)
            raise answer("/elsewhere") if answer is web.HTTPFound else answer()
        app = web.Application()
        app.router.add_get("/{path:.*}", reply)
        async with TestServer(app, host="127.0.0.1") as server:
            api = bag_api.Api(f"http://127.0.0.1:{server.port}", "s3cret")
            bag = bag_api.Bag("NR_00000009", "Lili", "64x64")
            for work in (lambda: bag_api.bags(api), lambda: bag_api.state(api, bag), lambda: bag_api.catalog(api, size="64x64", q="titok")):
                with pytest.raises(bag_api.Away) as raised:
                    await work()
                assert not str(raised.value) and raised.value.__cause__ is None
    with caplog.at_level(logging.DEBUG, logger="core.board"):
        asyncio.run(check())
    said = " ".join(record.getMessage() for record in caplog.records if record.name.startswith("core.board"))
    assert said and not any(secret in said for secret in ("s3cret", "NR_00000009", "titok", "127.0.0.1"))


def test_a_partial_or_missing_answer_leaves_the_older_one(monkeypatch):
    api, answers = bag_api.Api("https://bags.test", "t"), []
    full = dict(total=1, packs=[], items=[dict(id="bear", title="Maci", source="gallery", size="64x64", url="https://varazstaska.istvan.io/bear.gif?v=1")])
    monkeypatch.setattr(bag_api, "_json", lambda service, path: answers.pop(0)() if answers else 1 / 0)
    monkeypatch.setitem(bag_api.FRESH, "catalog", -1)

    async def total():
        return (await bag_api.catalog(api, size="64x64")).total

    async def check():
        partial = dict(total=0, packs=[], items=[], gallery_error="unavailable")
        answers.extend([lambda: partial, lambda: full, lambda: partial])
        assert [await total() for _ in range(4)] == [0, 1, 1, 1]
    asyncio.run(check())


def test_titles_are_one_plain_line():
    assert bag_api.name(" <b>Maci</b>\n a  www.x.hu ", "Kép") and bag_api.name("", "Kép") == bag_api.name(None, "Kép") == "Kép"
    for title in ("<script>alert(1)</script>", "javascript:x", "[a](b)", "a\x00b\u0085", "http://x.hu/a", "M" * 200, "<", "://"):
        Scene().apply([{"op": "text", "id": "t", "text": bag_api.name(title, "Kép")}])


# --- the operation -------------------------------------------------------------------------------------------------------

TILES = {"op": "tiles", "id": "bags", "view": "gallery", "title": "Karácsony", "bag": "Lili táskája", "page": 1, "pages": 2,
         "items": [{"n": 1, "name": "Mikulás", "pic": "0" * 32, "state": "on"}, {"n": 2, "name": "Hóember", "pic": "", "state": ""}]}


def test_tiles_are_checked_and_stand_alone():
    Scene().apply([TILES])
    Scene().apply([{**TILES, "round": True, "bag": ""}])
    item = TILES["items"][0]
    for bad in ({"view": "all"}, {"title": ""}, {"title": "<b>"}, {"bag": 1}, {"page": 3}, {"page": 0}, {"pages": 1000}, {"page": True}, {"round": 1}, {"more": 1}, {"items": []},
                {"items": [dict(item, n=n) for n in range(1, 11)]}, *({"items": [dict(item, **wrong)]} for wrong in (
                    {"n": 2}, {"n": True}, {"name": ""}, {"name": "http://x.hu"}, {"pic": "../a"}, {"pic": None}, {"pic": "A" * 32}, {"state": "off"}, {"state": None}, {"url": "x"}))):
        with pytest.raises(Invalid):
            Scene().apply([{**TILES, **bad}])
    with pytest.raises(Invalid):
        Scene().apply([TILES, {"op": "text", "id": "t", "text": "a"}])


def test_the_model_cannot_show_tiles_but_can_draw_over_them(tool):  # noqa: F811
    plugin, _ = tool
    b = board.hub.board("a")
    b.subscribe()
    conn = SimpleNamespace(device_id="a", sentence_id="one", turn_count=1)
    assert "unknown operation" in asyncio.run(plugin.board_show(conn, ops=[TILES])).result
    assert b.publish(1, [TILES]) == "queued"
    assert "queued" in asyncio.run(plugin.board_show(conn, ops=[{"op": "text", "id": "t", "text": "a"}])).result
    assert list(b.scene.items) == ["t"]


# --- the tool ------------------------------------------------------------------------------------------------------------

def test_from_the_topics_to_a_picture_on_the_bag():
    async def script(talk):
        told = await talk.ask("Nyisd ki!", "open")
        assert talk.op["view"] == "topics" and talk.op["bag"] == "Lili táskája" and talk.op["pages"] == 2 and all(i["pic"] for i in talk.op["items"])
        assert talk.tiles() == ["Család", "Kicsiknek", "Lányos", "Mókás", "Karácsony", "Utazós"] and '"5": "Karácsony"' in told
        assert "NR_" not in json.dumps(talk.board.replay(0)) and talk.bags.base not in json.dumps(talk.board.replay(0))
        await talk.ask("Következő!", "next")
        assert talk.tiles() == ["Kerek", "Varázslataink"]
        await talk.ask("Vissza!", "back")
        await talk.ask("Az ötöst!", "topic", numbers=[5])
        assert talk.tiles() == ["Mikulás", "Hóember playing", "Karácsonyfa", "Ajándék", "Csengő", "Csillag"] and talk.op["title"] == "Karácsony"
        assert "Hóember (playing on the bag now)" in bag_show.note(talk.conn)
        told = await talk.ask("Kérem a hármast!", "add", numbers=[3])
        assert talk.did() == [{"anim": "Karácsonyfa", "bag": "Lili"}] and not talk.did("list_anims")
        assert "Kész: Lili táskáján most ez megy: Karácsonyfa." in told and talk.tiles()[1:3] == ["Hóember on", "Karácsonyfa playing"]
        frames = [json.loads(talk.viewer.queue.get_nowait())["ops"][1]["items"][2] for _ in range(talk.viewer.queue.qsize())]
        assert [f["state"] for f in frames] == ["busy", "playing"] and len({f["pic"] for f in frames}) == 1
        told = await talk.ask("Még!", "next")
        assert talk.tiles() == ["Szánkó"]
        assert "last page" in await talk.ask("Még!", "next")
    play(script)


def test_topics_in_december_and_for_a_round_bag(monkeypatch):
    async def script(talk):
        monkeypatch.setattr(bag_view, "date", SimpleNamespace(today=lambda: date(2027, 12, 9)))
        await talk.ask("Nyisd ki Bence táskáját!", "open", bag="Bence táskája")
        assert talk.tiles()[:3] == ["Karácsony", "Kerek", "Család"] and talk.op["round"] is True
    play(script, count=2)


@pytest.mark.parametrize("said, title", [("karácsony", "Karácsony"), ("karácsonyi", "Karácsony"), ("lányos", "Lányos"), ("varázslataink", "Varázslataink")])
def test_a_topic_in_words(said, title):
    async def script(talk):
        await talk.ask("Mutasd!", "topic", text=said)
        assert (talk.op["view"], talk.op["title"]) == ("gallery", title)
    play(script)


def test_numbers_mean_what_the_child_saw():
    async def script(talk):
        talk.say("Mutasd a karácsonyiakat, és kérem a hármast!")
        await talk.call("topic", text="karácsony")
        assert (await talk.call("add", numbers=[3])).result.startswith("unknown number")  # It has not seen them yet.
        assert (await talk.ask("A kilencest!", "add", numbers=[9])).startswith("unknown number: the child saw the numbers 1-6")
        talk.say("Lapozz, és kérem a hármast!")
        await talk.call("next")
        assert "Kész" in (await talk.call("add", numbers=[3])).result and talk.did()[-1]["anim"] == "Karácsonyfa"  # Of the page before.
        # The page changed after the child's last word, but before its turn began.
        shown = talk.conn.bag_chooser.shown
        talk.say("Az egyest!")
        talk.conn.turn_t = {"speech_end": shown[-2].at, "llm_start": shown[-1].at + 1}
        assert bag_show.seen(talk.conn, talk.conn.bag_chooser) is shown[-2]
        talk.conn.turn_t = {"speech_end": shown[0].at - 60, "llm_start": time.monotonic()}  # The mark of an older turn says nothing.
        assert bag_show.seen(talk.conn, talk.conn.bag_chooser) is shown[-1]
        talk.board.publish(talk.conn.turn_count, [{"op": "clear"}, {"op": "text", "id": "t", "text": "Rajz"}])
        assert (await talk.ask("Az egyest!", "add", numbers=[1])).startswith("unknown number") and bag_show.note(talk.conn) == ""
        assert len(talk.did()) == 1
        for wrong in ("x", [None], {"n": 1}):
            assert (await talk.ask("Azt!", "add", numbers=wrong)).startswith("invalid")
    play(script)


def test_by_title_and_when_the_title_is_not_enough():
    def twins(bags):
        bags.GALLERY = {**bags.GALLERY, "butterfly2": ("Pillangó", "lany")}

    async def script(talk):
        await talk.ask("Az unikornist!", "add", text="unikornis")
        assert talk.did()[-1]["anim"] == "Unikornis"
        told = await talk.ask("A pillangót!", "add", text="pillangó")
        assert "none was put on" in told and talk.tiles() == ["Pillangó", "Pillangó"] and len(talk.did()) == 1
        await talk.ask("A kettest!", "add", numbers=[2])
        assert talk.did("list_anims") == [{"query": "Pillangó", "pack": ""}] and talk.did()[-1] == {"anim": "butterfly2", "bag": "Lili"}
        talk.answers["self_bag_list_anims"] = "Pillangó (id: butterfly)"  # The robot's list is too short for the second one: "butterfly2" is not in it.
        assert "not put on" in await talk.ask("A kettest!", "add", numbers=[2]) or talk.tiles()[1] == "Pillangó playing"
        assert len(talk.did("list_anims")) == 3 and len(talk.did()) == 2
        assert "nothing in the gallery" in await talk.ask("Egy krokodilt!", "add", text="krokodil")
    play(script, prepare=twins)


def test_questions_and_failures_of_the_robot_are_passed_on():
    async def script(talk):
        for said in ("Nem érem el Lili táskáját. Kapcsold be!", "Két táska van a közelben. Melyikre tegyem?"):
            talk.answers["self_bag_show_anim"] = said
            told = await talk.ask("Az unikornist!", "add", text="unikornis")
            assert said in told and "Claim only what it says" in told
        Response, Action = talk.tool.ActionResponse, talk.tool.Action
        talk.answers["self_bag_show_anim"] = Response(Action.ERROR, response="Ez most nem sikerült.")
        assert (await talk.ask("Az unikornist!", "add", text="unikornis")).startswith("failed")
    play(script)


def test_no_second_job_and_a_cut_turn_ends_on_the_board():
    async def script(talk):
        await talk.ask("Mutasd!", "topic", text="lányos")
        talk.slow = asyncio.Event()
        talk.say("Kérem az egyest!")
        turn = asyncio.create_task(talk.call("add", numbers=[1]))
        while not talk.tiles()[0].endswith("busy"):
            await asyncio.sleep(.01)
        assert (await talk.call("add", numbers=[2])).result.startswith("busy")
        await talk.ask("Vissza!", "back")  # The pages still turn.
        assert talk.op["view"] == "topics"
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        await talk.ask("A lányosat!", "topic", text="lányos")
        assert talk.tiles()[0] == "Unikornis busy"
        talk.slow.set()
        await talk.conn.bag_chooser.work
        assert talk.tiles() == ["Unikornis playing", "Pillangó"] and len(talk.did()) == 1
    play(script)


def test_the_bag_stays_the_one_it_was_begun_for():
    async def script(talk):
        await talk.ask("Mutasd!", "topic", text="lányos", bag="Lili")
        talk.slow = asyncio.Event()
        talk.say("Kérem az egyest!")
        work = asyncio.create_task(talk.call("add", numbers=[1]))
        while not talk.tiles()[0].endswith("busy"):
            await asyncio.sleep(.01)
        await talk.ask("Mi van Bence táskáján?", "on_bag", bag="Bence")
        talk.slow.set()
        await work
        assert talk.did() == [{"anim": "Unikornis", "bag": "Lili"}] and talk.op["bag"] == "Bence táskája"
        assert talk.tiles() == ["Maci on", "Hóember playing", "Gyári animációk on"]
    play(script, count=2)


def test_nothing_comes_off_without_a_heard_question_and_a_yes():
    async def script(talk):
        async def asked(said="Vedd le az egyest!", **wanted):
            talk.say(said)
            result = await talk.call("remove", **(wanted or {"numbers": [1]}))
            assert result.action == talk.tool.Action.RESPONSE and result.response.endswith("Biztosan levegyem Lili táskájáról?"), result.result
            return result.response
        await talk.ask("Mi van rajta?", "on_bag")
        assert talk.tiles() == ["Maci on", "Hóember playing", "Gyári animációk on"]
        question = await asked()
        assert question.startswith("A Maci a galériában megmarad.") and "one thing at a time" in (await talk.call("remove", numbers=[2])).result
        talk.answer(question)
        talk.say("Nem!")
        assert "may be taken off" in bag_show.note(talk.conn)
        assert "said no" in (await talk.call("remove")).result
        await asked()  # Nobody heard the question.
        talk.answer(await asked("Igen!", text="Maci"))
        talk.answer(await asked("Igen, de inkább a másikat?"))  # No clear yes.
        assert not talk.did("remove_anim")
        told = await talk.ask("Igen, a macit!", "remove")
        assert talk.did("remove_anim") == [{"anim": "62", "bag": "Lili"}] and "Levettem" in told and talk.tiles() == ["Hóember playing", "Gyári animációk on"]
        assert "cannot be taken off" in await talk.ask("A kettest!", "remove", numbers=[2])
        assert "Ask which number" in await talk.ask("Igen!", "remove")  # That yes was used up.
        assert "Nothing on the bag" in await talk.ask("A rakétát!", "remove", text="rakéta")
        # An old yes is none, and neither is one to a picture that has changed.
        talk.answer(await asked())
        talk.say("Milyen idő van?")
        await asked("Igen!")
        talk.answer(await asked("Az egyest!"))
        next(iter(talk.bags.bags.values()))["slots"][0].update(gallery_id="tree", label="Fa")
        assert "has changed" in await talk.ask("Igen!", "remove") and len(talk.did("remove_anim")) == 1
    play(script)


@pytest.mark.parametrize("seconds, abort, gone", [(55, False, True), (65, False, False), (1, True, False)])
def test_a_late_yes_and_a_question_that_was_cut_off(monkeypatch, seconds, abort, gone):
    async def script(talk):
        await talk.ask("Mi van rajta?", "on_bag")
        talk.say("Vedd le az egyest!")
        question = (await talk.call("remove", numbers=[1])).response
        spoken_history.spoken(talk.conn, question.rpartition(". ")[2])  # The title may be spoken in another way than it is written.
        spoken_history.finished(talk.conn, talk.conn.sentence_id)
        if abort:
            spoken_history.on_abort(talk.conn)
        now = time.monotonic() + seconds
        monkeypatch.setattr(spoken_history, "time", SimpleNamespace(monotonic=lambda: now))
        talk.say("Igen!")
        result = await talk.call("remove")
        assert (talk.did("remove_anim") == [{"anim": "62", "bag": "Lili"}]) == gone and (result.response == question) != gone
    play(script)


@pytest.mark.parametrize("said, yes", [("Igen!", True), ("Igen, vedd le!", True), ("Jó, leveheted.", True), ("Igen, a pillangót!", True), ("Vedd le!", True), ("Igen, a macit!", False),
                                       ("Igen?", False), ("Nem.", False), ("Inkább ne!", False), ("Le!", False), ("Igen, de a másikat!", False), ("Hol van?", False)])
def test_a_clear_yes(said, yes):
    assert bag_change._agrees(said, "Pillangó") == yes


def test_only_the_bag_has_it():
    ch = bag_view.Chooser(None, bag=bag_api.Bag("NR_1", "", "64x64"))
    assert bag_change._question(ch, "Integető robot", False) == "Az Integető robot képből ez az egy van, a galériában nincs meg. Biztosan levegyem a táskáról?"


def test_play_takes_what_is_on_the_bag():
    async def script(talk):
        await talk.ask("Mi van rajta?", "on_bag")
        for said, wanted, anims in (("Csak az egyes!", {"numbers": [1]}, "62"), ("Az egyes és a kettes!", {"numbers": [1, 2]}, "62,63"), ("A gyáriak!", {"numbers": [3]}, "factory"),
                                    ("Mind!", {"text": "all"}, "all")):
            await talk.ask(said, "play", **wanted)
            assert talk.did("play")[-1] == {"anims": anims, "bag": "Lili"}
        assert "only by themselves" in await talk.ask("Az egyes meg a hármas!", "play", numbers=[1, 3])
        await talk.ask("Karácsony!", "topic", text="karácsony")
        assert "not on the bag yet" in await talk.ask("Csak a hármas!", "play", numbers=[3])
        await talk.ask("Csak a kettes menjen!", "play", numbers=[2])
        assert talk.did("play")[-1]["anims"] == "63" and talk.tiles()[1] == "Hóember playing" and len(talk.did("play")) == 5
    play(script)


def test_which_bag():
    async def script(talk):
        told = await talk.ask("Kérem a macit!", "add", text="maci")
        assert talk.tiles() == ["Lili táskája", "Bence táskája"] and talk.op["view"] == "bags" and "which bag" in told and not talk.did()
        await talk.ask("A kettest!", "open", numbers=[2])
        assert talk.did()[-1] == {"anim": "Maci", "bag": "Bence"}  # The wish was not forgotten.
        assert "No bag has that name" in await talk.ask("Panni táskáját!", "open", bag="Panni")
        await talk.ask("Liliét!", "on_bag", bag="Lilié")
        assert talk.op["bag"] == "Lili táskája" and talk.op["view"] == "bag"
        talk.say("Bence táskájáról az egyest!")
        assert "belong to another bag" in (await talk.call("remove", numbers=[1], bag="Bence")).result
    play(script, count=2)


def test_a_wish_for_what_a_bag_holds_waits_for_the_choice():
    async def script(talk):
        await talk.ask("Mi van a táskán?", "on_bag")
        await talk.ask("Az elsőt!", "topic", numbers=1)
        assert talk.op["view"] == "bag" and talk.op["bag"] == "Lili táskája"
    play(script, count=2)


def test_marks_of_a_dark_bag_and_an_unknown_playlist():
    async def script(talk):
        row = next(iter(talk.bags.bags.values()))
        row["power"] = False
        assert "switched off" in await talk.ask("Mi megy?", "on_bag") and talk.tiles()[1] == "Hóember on"
        row.update(power=None, playlist=None)
        assert "not known" in await talk.ask("Mi megy?", "on_bag") and talk.tiles()[1] == "Hóember on"
        row.update(slots=[], factory_deleted=True)
        assert "empty" in await talk.ask("Mi van rajta?", "on_bag")
    play(script)


def test_the_cloud_is_away_and_a_long_talk(monkeypatch):
    async def script(talk):
        await talk.ask("Nyisd ki!", "open")
        before = talk.op
        monkeypatch.setattr(Bags, "TOKEN", "another")
        assert (await talk.ask("Mi van rajta?", "on_bag")).startswith("failed") and talk.op == before
        monkeypatch.undo()
        monkeypatch.setattr(bag_show, "AGAIN", 0.01)
        for _ in range(70):  # More pictures than one session of the board may have.
            assert "on the board" in await talk.ask("Következő!", "next") + await talk.ask("Vissza!", "back")
        assert talk.board.seq <= board.RENEW + 1 and len(talk.board.pictures) <= bag_show.PICTURES
        talk.board.disconnect(talk.viewer)
        assert (await talk.ask("Következő!", "next")).startswith("no_viewer") and bag_show.note(talk.conn) == ""
    play(script)


def test_a_new_session_of_the_board_waits_for_its_second():
    async def script(talk):
        await talk.ask("Nyisd ki!", "open")
        session, talk.board.seq = talk.board.session, 60
        talk.say("Következő!")
        talk.board.times.extend([time.monotonic()] * 4)
        assert (await talk.call("next")).result.startswith("busy") and talk.board.session == session and talk.op["page"] == 1
        await talk.ask("Következő!", "next")
        assert talk.board.session != session and talk.board.seq == 1 and talk.op["page"] == 2
        assert {item["pic"] for item in talk.op["items"]} == set(talk.board.pictures)  # Their keys are of the new session.
    play(script)


@pytest.mark.parametrize("count, action, wanted, view", [(1, "open", {}, "topics"), (1, "topic", {"text": "karácsony"}, "gallery"), (1, "on_bag", {}, "bag"), (2, "open", {}, "bags")])
def test_a_closed_board_is_asked_for_and_the_page_opens_with_it(monkeypatch, count, action, wanted, view):
    from core.kids import board_offer

    async def script(talk):
        monkeypatch.setattr(board_offer, "linked", lambda conn: True)
        conn, talk.conn.loop = talk.conn, asyncio.get_running_loop()
        talk.board.disconnect(talk.viewer)
        for action_, numbers in (("add", None), ("remove", None), ("play", None), ("open", [1])):  # These need no board, or have none to mean.
            assert (await talk.ask("Kérem!", action_, text="Maci", numbers=numbers)).startswith("no_viewer")
        assert not board_offer.waiting(conn) and not talk.did()
        talk.say("Mutasd a táblán!")
        asked = await talk.call(action, **wanted)
        assert asked.action == talk.tool.Action.RESPONSE and any(line in asked.response for line in board_offer.lines.catalog()["board.need.bag"])
        assert "bags" not in talk.board.scene.items
        talk.say("Nyisd már ki!")
        assert (await talk.call(action, **wanted)).response in board_offer.lines.catalog()["board.need.again"]
        waits = board_offer.waiting(conn).what
        next(iter(talk.bags.bags.values()))["playlist"]["slots"] = [62]  # Changed while they were looking for the tablet.
        talk.viewer = talk.board.subscribe()
        text, heard, picture = waits.begin(conn)
        assert text in board_offer.lines.catalog()["bag.which" if view == "bags" else "bag.pick"] and picture is None
        await asyncio.to_thread(heard)
        for _ in range(100):
            await asyncio.to_thread(time.sleep, .01)  # The tests' asyncio.sleep() does not wait.
            if talk.board.scene.items.get("bags") and (view != "bag" or talk.tiles()[0] == "Maci playing"):
                break
        assert talk.op["view"] == view
        if view == "bag":
            assert talk.tiles()[:2] == ["Maci playing", "Hóember on"]
        assert "unknown number" not in await talk.ask("Az egyest!", "open", numbers=[1])
        await talk.ask("Nyisd ki!", "open")
        assert board_offer.waiting(conn) is None  # Shown by other means, so nothing opens a second time.
    play(script, count=count)


def test_a_new_conversation_begins_empty():
    async def script(talk):
        await talk.ask("Nyisd ki!", "open")
        keys = [item["pic"] for item in talk.op["items"]]
        other = Talk(talk.bags, talk.conn.config)
        talk.board.reset("next")  # The robot is back, with a new session.
        other.conn.session_id = "next"
        assert not talk.board.pictures and keys and bag_show.note(other.conn) == bag_show.note(talk.conn) == ""
        assert (await other.ask("Az egyest!", "add", numbers=[1])).startswith("unknown number")
        assert (await talk.ask("Nyisd ki!", "open")).startswith("stale")  # The old connection cannot write on it any more.
    play(script)


# --- the pictures --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, fine", [
    ("https://bags.test/f/a.gif?exp=1&sig=x", True), ("https://varazstaska.istvan.io/gallery/a.gif?v=1", True), ("http://varazstaska.istvan.io/a.gif", False), ("http://bags.test/a.gif", False),
    ("https://bags.test:8443/a.gif", False), ("https://bags.test@evil.test/a.gif", False), ("https://evil.test/a.gif", False), ("https://bags.test.evil.test/a.gif", False),
    ("https://127.0.0.1/a.gif", False), ("file:///etc/passwd", False), ("//bags.test/a.gif", False), ("https://[", False), (None, False), (7, False)])
def test_pictures_come_from_two_places_only(url, fine):
    assert bag_api._link(bag_api.api(HTTPS), url) == (url if fine else "")


def test_the_page_gets_only_the_pictures_of_its_own_board(isolated, monkeypatch):  # noqa: F811
    async def check():
        bodies = {"good": Bags.GIF, "large": b"GIF89a" + b"x" * bag_api.MAX_GIF, "other": b"<html>"}
        asked = []

        async def serve(request):
            asked.append(request)
            if request.match_info["name"] == "moved":
                raise web.HTTPFound("/good")
            return web.Response(body=bodies[request.match_info["name"]])
        source, app = web.Application(), web.Application()
        source.router.add_get("/{name}", serve)
        async with TestServer(source, host="127.0.0.1") as pictures:
            base = f"http://127.0.0.1:{pictures.port}"
            routes.register(app, config={"bag_board": {"url": base, "token": "s3cret"}})
            async with TestClient(TestServer(app)) as page:
                mine, foreign = await links.token("aa:bb"), await links.token("cc:dd")
                b = board.hub.board("aa:bb")
                board.hub.board("cc:dd")
                keys = {name: bag_show._key(b, bag_api.Picture(name, name, True, "64x64", f"{base}/{name}")) for name in (*bodies, "moved")}

                async def get(token, key):
                    response = await page.get(f"/board/{token}/pic/{key}.gif")
                    return response.status, await response.read(), response
                for _ in range(2):
                    status, body, response = await get(mine, keys["good"])
                    assert (status, body, response.headers["Content-Type"]) == (200, Bags.GIF, "image/gif")
                assert response.headers["Cache-Control"] == "no-store" and "default-src 'none'" in response.headers["Content-Security-Policy"]
                assert len(asked) == 1 and "Authorization" not in asked[0].headers
                for token, key in ((mine, keys["large"]), (mine, keys["other"]), (mine, keys["moved"]), (foreign, keys["good"]), ("unknown", keys["good"]), (mine, "0" * 32), (mine, "x")):
                    status, body, _ = await get(token, key)
                    assert status == 404 and not body
                with patch.object(routes, "LOOKUP_LIMIT", 0):  # Many pictures at once are no reason to refuse one, nor do they keep a page out.
                    assert (await get(mine, keys["good"]))[0] == 200 and (await page.get(f"/board/{mine}")).status == 503
                new = await links.token("aa:bb", rotate=True)
                assert new != mine
                assert (await get(mine, keys["good"]))[0] == 404
    asyncio.run(check())


@asynccontextmanager
async def source(reply):
    """(a picture of a server that answers with reply(request), the requests)"""
    asked, app = [], web.Application()

    async def serve(request):
        asked.append(request)
        return await reply(request)
    app.router.add_get("/{name:.*}", serve)
    async with TestServer(app, host="127.0.0.1") as server:
        yield bag_api.Picture("a", "a", True, "64x64", f"http://127.0.0.1:{server.port}/a"), asked


def test_a_picture_is_loaded_once_for_all_who_wait():
    async def check():
        gate = asyncio.Event()

        async def reply(request):
            await gate.wait()
            return web.Response(body=Bags.GIF)
        async with source(reply) as (picture, asked):
            waiting = [asyncio.create_task(bag_api.gif(picture)) for _ in range(3)]
            while not asked:
                await asyncio.sleep(.01)
            waiting[0].cancel()  # This page was closed.
            await asyncio.sleep(.01)
            gate.set()
            assert await asyncio.gather(*waiting[1:]) == [Bags.GIF] * 2 and waiting[0].cancelled()
            assert await bag_api.gif(picture) == Bags.GIF and len(asked) == 1
    asyncio.run(check())


def test_a_picture_that_trickles_in_is_given_up(monkeypatch):
    monkeypatch.setattr(download, "SECONDS", .2)

    async def reply(request):
        response = web.StreamResponse()
        await response.prepare(request)
        for _ in range(40):
            await response.write(b"GIF89a" + b"x" * 4096)
            await asyncio.to_thread(time.sleep, .05)  # The tests' asyncio.sleep() does not wait.
        return response

    async def check():
        async with source(reply) as (picture, asked):
            began = time.monotonic()
            assert await bag_api.gif(picture) is None and time.monotonic() - began < 1.5
            assert await bag_api.gif(picture) is None and len(asked) == 1  # Not asked at once again.
    asyncio.run(check())


def test_a_packed_answer_is_read_although_none_was_wanted():
    async def reply(request):
        response = web.json_response([dict(ble_name="NR_1", nick="Lili")])
        response.enable_compression(web.ContentCoding.gzip)
        return response

    async def check():
        async with source(reply) as (picture, asked):
            assert [bag.nick for bag in await bag_api.bags(bag_api.Api(picture.url, "t"))] == ["Lili"]
            assert asked[0].headers["Accept-Encoding"] == "identity"
    asyncio.run(check())


def test_the_kept_pictures_are_bounded():
    picture = bag_api.Picture("a", "a", True, "64x64")
    for n in range(40):
        bag_api.keep(dataclasses.replace(picture, id=str(n)), b"x" * bag_api.MAX_GIF)
    assert len(bag_api._gifs) == 32 and ("39", "64x64") in bag_api._gifs
