"""Speech/board integration with no providers, robot or network."""
import asyncio
import importlib
import json
import sys
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from core import board
from core.board import kept as _kept  # noqa: F401  Loaded before patch.dict below, which forgets what is first loaded inside it: a second copy would miss the patches.
from core.board.routes import send
from core.kids import boards as kids_boards
from core.voiceid import decide as _decide  # noqa: F401
from tests.test_llm_guard import make_connection
from tools.board_demo import FRAMES

CAT = {"op": "draw", "id": "pic", "back": "meadow", "parts": ["🐱 50 70 50"], "alt": "Cica a kertben"}


def observed(observer):
    """All it was told, but for the request itself: the owner's Prompt page shows that as it was sent."""
    return [call for call in observer.mock_calls if call[0] != "asked"]


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.setattr(board.hub, "boards", {})
    stubs = {"config.logger": Mock(), "plugins_func.loadplugins": Mock(), "core.handle.sendAudioHandle": Mock()}
    for module in ("server_mcp", "device_iot", "device_mcp", "mcp_endpoint"):
        stubs["core.providers.tools." + module] = Mock()
    with patch.dict(sys.modules, stubs):
        plugin = importlib.import_module("plugins_func.functions.board_show")
        plugin.keep = importlib.import_module("plugins_func.functions.board_keep")
        from core.providers.tools.unified_tool_handler import UnifiedToolHandler
        from plugins_func.register import all_function_registry
        assert all_function_registry["board_show"].type == plugin.ToolType.SYSTEM_CTL
        yield plugin, UnifiedToolHandler


def test_stalled_socket_and_tool_results(tool):
    plugin, _ = tool

    async def check():
        conn = SimpleNamespace(device_id="a", sentence_id="one", turn_count=7)
        b = board.hub.board("a")
        ops = FRAMES[0]["ops"]
        result = await plugin.board_show(conn, ops=ops)
        assert result.action == plugin.Action.REQLLM and "no_viewer" in result.result
        started = asyncio.Event()

        async def stuck(message):
            started.set()
            await asyncio.Future()

        viewer = b.subscribe()
        writer = asyncio.create_task(send(SimpleNamespace(send_str=stuck), viewer, b))
        try:
            result = await plugin.board_show(conn, ops=ops)
            assert result.action == plugin.Action.REQLLM and "queued" in result.result
            await asyncio.wait_for(started.wait(), 1)
            assert b.turn == 7
            conn.board_spoken_sid = "one"
            start = time.monotonic()
            result = await asyncio.wait_for(plugin.board_show(conn, ops=ops), .1)
            assert time.monotonic() - start < .1 and not writer.done()
            assert result.action == plugin.Action.RECORD and b.seq == 2
            conn.sentence_id = "two"
            for bad in ({"ops": ops, "device": "b"}, {"ops":[{"op":"clear", "extra":True}]}):
                result = await plugin.board_show(conn, **bad)
                assert result.action == plugin.Action.REQLLM and "invalid" in result.result
            assert b.seq == 2
            for _ in range(2):
                result = await plugin.board_show(conn, ops=ops)
                assert result.action == plugin.Action.REQLLM and "queued" in result.result
            result = await plugin.board_show(conn, ops=ops)
            assert result.action == plugin.Action.REQLLM and "busy" in result.result
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)

    asyncio.run(check())


@pytest.fixture
def robot(tool):
    plugin, handler = tool
    module, conn = make_connection()
    module.board, module.Action, module.Message = board, plugin.Action, SimpleNamespace
    conn.tts.store_tts_text = Mock()
    conn.tts.tts_one_sentence = Mock()
    conn.device_id = "robot"
    conn.features = {"emoji": False}
    conn.system_introduced_speakers = set()
    conn.intent_type = "function_call"
    conn.config.update(selected_module={"Intent":"function_call"}, Intent={"function_call":{"functions":[]}})
    conn.func_handler = handler(conn)
    from core.providers.tools.base import ToolType
    conn.func_handler.tool_manager.executors = {ToolType.SERVER_PLUGIN: conn.func_handler.server_plugin_executor}
    conn.dialogue.get_llm_dialogue_with_memory.side_effect = lambda *a: [
        {"role":"system", "content":"static"}, {"role":"system", "content":"dynamic"}]
    b = board.hub.board(conn.device_id)
    b.reset(conn.session_id)
    return module, conn, b


@pytest.mark.parametrize("joins", [False, True])
def test_memory_wait_freezes_ordinary_tools_but_not_viewers(tool, robot, joins):
    from core.providers.tools.base import ToolDefinition, ToolType

    plugin, _ = tool
    module, conn, b = robot
    handler = conn.func_handler
    ordinary = handler.get_functions()
    mcp = Mock()

    def catalog(*names):
        return {name: ToolDefinition(name, {"type": "function", "function": {"name": name}},
                                     ToolType.SERVER_MCP) for name in names}

    mcp.get_tools.return_value = catalog("second", "first")
    handler.tool_manager.register_executor(ToolType.SERVER_MCP, mcp)
    expected = ordinary + [t.description for t in mcp.get_tools.return_value.values()] + [module.llm_request.DIRECT_ANSWER_TOOL]
    viewer = None if joins else b.subscribe()

    async def query_memory(query):
        mcp.get_tools.return_value = catalog("replacement")
        handler.tool_manager.refresh_tools()
        if joins:
            b.subscribe()
        else:
            b.disconnect(viewer)

    async def check():
        conn.loop = asyncio.get_running_loop()
        conn.memory = SimpleNamespace(query_memory=query_memory)
        conn.llm.response_with_functions.return_value = iter([("OK", None)])
        await asyncio.to_thread(conn.chat, "Hello")
        request = conn.llm.response_with_functions.call_args
        assert request.kwargs["functions"] == expected + ([plugin.DESC, plugin.keep.DESC] if joins else [])
        assert [m["content"] for m in request.args[1]] == ["static", *([board.INSTRUCTION] if joins else []), "dynamic"]
        assert handler.get_functions() == ordinary + [mcp.get_tools.return_value["replacement"].description]

    asyncio.run(check())


@pytest.mark.parametrize("functions", [True, False])
def test_no_board_history_preserves_stored_dialogue(robot, functions):
    with patch.dict(sys.modules, {"core.utils.voiceprint_provider": Mock()}):
        from core.utils.dialogue import Dialogue, Message
    module, conn, _ = robot
    module.Message = Message
    conn.dialogue = Dialogue()
    if not functions:
        conn.intent_type = "nointent"
    respond = conn.llm.response_with_functions if functions else conn.llm.response
    respond.return_value = iter([("OK", None) if functions else "OK"])
    move = {"id": "m", "function": {"name": "move", "arguments": "{}"}}
    for i in ("1", "2"):
        calls = [{"id": i, "function": {"name": "board_show" if i == "2" else "board_keep", "arguments": "{}"}}]
        if i == "2":
            calls.append(move)
        conn.dialogue.put(Message(role="assistant", tool_calls=calls))
        conn.dialogue.put(Message(role="tool", tool_call_id=i, content="queued"))
    conn.dialogue.put(Message(role="tool", tool_call_id="m", content="done"))
    before = json.dumps(conn.dialogue.get_llm_dialogue())
    conn.chat("Go")
    assert respond.call_args.args[1] == [
        {"role": "assistant", "tool_calls": [move]},
        {"role": "tool", "tool_call_id": "m", "content": "done"},
        {"role": "user", "content": "Go"},
    ]
    assert json.dumps(conn.dialogue.get_llm_dialogue()[:-2]) == before


@pytest.mark.parametrize("native", [True, False])
def test_unadvertised_board_call_is_unknown_even_if_viewer_joins(robot, native):
    module, conn, b = robot
    module.redact = lambda value: value
    args = {"ops": FRAMES[0]["ops"]}

    def stream():
        b.subscribe()
        if native:
            yield None, [SimpleNamespace(id="abc", index=0, function=SimpleNamespace(
                name="board_show", arguments=json.dumps(args)))]
        else:
            body = json.dumps({"name": "board_show", "arguments": args})
            module.extract_json_from_string.return_value = body
            yield "<tool_call>" + body, None

    async def check():
        conn.loop = asyncio.get_running_loop()
        conn.llm.response_with_functions.side_effect = [stream(), iter([("Most nem megy.", None)])]
        with patch.object(conn.func_handler.tool_manager, "execute_tool") as execute, patch.object(
                module, "ActionResponse", lambda action, result=None, response=None: SimpleNamespace(action=action, result=result, response=response)):
            await asyncio.to_thread(conn.chat, "Show me")
            execute.assert_not_called()
        first, second = conn.llm.response_with_functions.call_args_list  # The model hears of the failure; no error text is spoken.
        assert all(f["function"]["name"] != "board_show" for f in first.kwargs["functions"])
        assert b.seq == 0
        conn.tts.tts_one_sentence.assert_not_called()
        for observer in (conn.logger, module.turn_record, module.enqueue_tool_report, conn.dialogue):
            assert "pizza4" not in str(observed(observer))

    asyncio.run(check())


@pytest.mark.parametrize("speech, envelope", [
    ("Egy szelet a négyből.", None), ("", None), ("   ", None), ("🙂", None),
    ("Look here. ", "tag"), ("Look here. ", "nested"), ("Look here. ", "string"),
])
def test_real_chat_dispatch(tool, robot, speech, envelope):
    plugin, _ = tool
    module, conn, b = robot
    viewer = b.subscribe()
    call = SimpleNamespace(id="abc", index=0, function=SimpleNamespace(
        name="board_show", arguments=json.dumps({"ops":FRAMES[0]["ops"]})))
    chunks = [(speech, None), (None, [call])]
    if envelope:
        module.redact = lambda value: value
        body = {"name":"board_show", "arguments":json.loads(call.function.arguments)}
        if envelope == "nested":
            body = {"type":"function", "function":body}
        elif envelope == "string":
            body = {"function":"board_show", "arguments":call.function.arguments}
        text = "<tool_call>\n" + json.dumps(body) + "\n </tool_call>"
        # The first chunk straddles the boundary. Split every subsequent marker and body.
        chunks = [(speech + text[0], None)] + [(c, None) for c in text[1:]]
    conn.llm.response_with_functions.side_effect = [iter(chunks), iter([("Egy negyed.", None)])]

    async def check():
        conn.loop = asyncio.get_running_loop()
        await asyncio.to_thread(conn.chat, "Mi az egy negyed?")
        requests = conn.llm.response_with_functions.call_args_list
        assert len(requests) == (1 if any(c.isalnum() for c in speech) else 2)
        assert requests[0].args[1][0]["content"] == "static"
        assert requests[0].args[1][1]["content"].endswith(board.INSTRUCTION)
        assert plugin.DESC in requests[0].kwargs["functions"]
        assert not b.seq  # Never before the voice.
        kids_boards.heard(conn, conn.sentence_id)
        assert conn.turn_count == b.turn == 1
        assert json.loads(viewer.queue.get_nowait())["seq"] == 1
        assert any(c.args[0].role == "tool" for c in conn.dialogue.put.call_args_list)
        assert board.call_id.get() is None
        if envelope:
            assert "".join(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue) == speech
            conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, speech)
            assert conn.dialogue.put.call_args_list[1].args[0].content == speech
        # Both RECORD and REQLLM must keep the original scene out of all observers.
        expected = {"ops":3, "types":["clear", "text", "svg"]}
        reports = module.enqueue_tool_report.call_args_list
        assert reports[0].args[2] == reports[1].args[2] == expected
        assert reports[1].args[3] == "queued"
        assert module.turn_record.tool_start.call_args.args[-1] == expected
        assert module.turn_record.tool_end.call_args.args[3] == "queued"
        for calls in (reports, observed(module.turn_record), conn.dialogue.put.call_args_list, conn.logger.mock_calls,
                      conn.func_handler.tool_manager.logger.mock_calls):
            assert "pizza4" not in str(calls)
        call_id = module.turn_record.tool_start.call_args.args[2]["id"]
        for args in (call.function.arguments, '{"ops":[],"ops":[{"op":"clear"}]}'):
            result = await conn.func_handler.handle_llm_function_call(
                conn, {"id":call_id, "name":"board_show", "arguments":args},
                advertised_tools={"board_show"})
            assert ("invalid" if args.startswith('{"ops":[]') else "queued") in result.result
            assert b.seq == 1

        b.disconnect(viewer)
        conn.llm.response_with_functions.side_effect = [iter([("Egy negyed.", None)])]
        await asyncio.to_thread(conn.chat, "Mi az egy negyed?")
        last = conn.llm.response_with_functions.call_args
        assert last.args[1] == [{"role":"system", "content":"static"}, {"role":"system", "content":"dynamic"}]
        assert last.kwargs["functions"] == [f for f in requests[0].kwargs["functions"] if f not in (plugin.DESC, plugin.keep.DESC)]
    asyncio.run(check())


@pytest.mark.parametrize("granted", [True, False])
def test_isolated_prompt_and_cached_tools_follow_viewers(tool, tmp_path, granted):
    from core.device_scope import ScopeRegistry, project_config
    from tests.ai_robot_paths import ROOT

    plugin, handler = tool
    data = {"devices":{"owner":{}}, "households":{"other":{}}, "profiles":{}}
    config = {"_households":data}
    scopes = ScopeRegistry(config, tmp_path / "data", tmp_path / "tmp")
    data["devices"]["b"] = {"household":"other", "grants":["board_show"] if granted else []}
    module, conn = make_connection()
    module.board, module.Message = board, SimpleNamespace
    conn.scope = scopes.resolve_robot("b")
    assert conn.scope.policy.allows("server_plugin", "board_show") == granted
    conn.device_id = "b"
    conn.intent_type = "function_call"
    conn.features = {"emoji": False}
    conn.system_introduced_speakers = set()
    conn.config = project_config(config, conn.scope)
    conn.func_handler = handler(conn)
    conn.tts.store_tts_text = Mock()
    prompt = conn.config["prompt"]
    assert "board_show" not in (ROOT / "prompts/agent-prompt.txt").read_text()
    assert "board_show" not in prompt
    conn.dialogue.get_llm_dialogue_with_memory.side_effect = lambda *a: [{"role":"system", "content":prompt}]
    conn.llm.response_with_functions.side_effect = lambda *a, **k: iter([("Rendben.", None)])
    target = board.hub.board("b", board.assignment(conn.scope))
    original = [f for f in conn.func_handler.tool_manager.get_function_descriptions() if f not in (plugin.DESC, plugin.keep.DESC)]
    for connected in (False, True, False):
        viewer = target.subscribe() if connected else None
        conn.chat("Mutasd meg!")
        call = conn.llm.response_with_functions.call_args
        enabled = connected and granted
        expected = prompt + ("\n" + board.INSTRUCTION if enabled else "")
        assert call.args[1] == [{"role":"system", "content":expected}]
        assert call.kwargs["functions"] == original + ([plugin.DESC, plugin.keep.DESC] if enabled else [])
        if viewer:
            target.disconnect(viewer)


def test_a_kept_drawing_goes_through_the_whole_turn(tool, robot, tmp_path, monkeypatch):
    from core.board.kept import DrawingStore
    from core.utils import spoken_history

    monkeypatch.chdir(tmp_path)
    plugin, _ = tool
    module, conn, b = robot
    b.subscribe()
    b.redraw(1, [CAT])
    assert b.publish(1, [CAT], owner=conn.session_id) == "queued"
    b.showed()
    conn.dialogue.dialogue = []
    conn.dialogue.put = conn.dialogue.dialogue.append
    module.Message = lambda role, content=None, tool_calls=None, **_: SimpleNamespace(role=role, content=content, tool_calls=tool_calls)

    async def check():
        conn.loop = asyncio.get_running_loop()
        call = SimpleNamespace(index=0, id="k", function=SimpleNamespace(name="board_keep", arguments='{"action": "keep"}'))
        conn.llm.response_with_functions.side_effect = [iter([(None, [call])]), iter([("Eltettem!", None)])]
        await asyncio.to_thread(conn.chat, "Tedd el a rajzot!")
        told = [m.content for m in conn.dialogue.dialogue if m.role == "tool"]
        assert len(told) == 1 and told[0].startswith("kept:")
        assert [row["op"] for row in DrawingStore({}).list("default")] == [CAT]

        # The server's question is spoken as it is, and its sentence IDs say what was heard last.
        question = f"A mai rajznak ez a címe: {CAT['alt']}. Biztosan töröljem?"
        call.function.arguments = '{"action": "delete"}'
        for heard in (False, True):
            conn.llm.response_with_functions.side_effect = [iter([("Biztosan töröljem? ", None), (None, [call])])]  # Said by the model too.
            conn.tts.tts_one_sentence.reset_mock()
            await asyncio.to_thread(conn.chat, "Töröld a rajzot!" if not heard else "Igen!")
            assert conn.tts.tts_one_sentence.call_args.kwargs["content_detail"] == question == conn.dialogue.dialogue[-1].content
            spoken_history.spoken(conn, question)
            if heard:
                spoken_history.finished(conn, conn.sentence_id)
        assert len(DrawingStore({}).list("default")) == 1

    asyncio.run(check())


@pytest.fixture
def talk(tool, robot, tmp_path, monkeypatch):
    """A robot with two kept drawings of the same title and an open question about the first one."""
    from core.board.kept import DrawingStore
    from core.utils import spoken_history

    monkeypatch.chdir(tmp_path)
    module, conn, _ = robot
    conn.dialogue.dialogue = []
    conn.dialogue.put = conn.dialogue.dialogue.append
    module.Message = lambda role, content=None, tool_calls=None, **_: SimpleNamespace(role=role, content=content, tool_calls=tool_calls)
    store = DrawingStore({})
    _, row = store.keep("default", CAT, "Bence")
    store.keep("default", dict(CAT, parts=["🐱 20 70 50"]))

    def say(text, *replies):
        """What the robot said last after this sentence, and how many times the model was called."""
        async def turn():
            conn.loop = asyncio.get_running_loop()
            conn.llm.response_with_functions.reset_mock()
            conn.llm.response_with_functions.side_effect = [iter([reply]) for reply in replies]
            conn.tts.tts_one_sentence.reset_mock()
            await asyncio.to_thread(conn.chat, text)
        asyncio.run(turn())
        return conn.tts.tts_one_sentence.call_args and conn.tts.tts_one_sentence.call_args.kwargs["content_detail"], conn.llm.response_with_functions.call_count

    def call(**arguments):
        return None, [SimpleNamespace(index=0, id="k", function=SimpleNamespace(name="board_keep", arguments=json.dumps(arguments)))]

    def hear(text):
        spoken_history.spoken(conn, text)
        spoken_history.finished(conn, conn.sentence_id)

    def ask():
        question, _ = say("Töröld Bence rajzát!", call(action="delete", id=row["id"]))
        assert question.startswith("Bence mai rajzának")
        return question
    b = board.hub.board(conn.device_id)
    b.subscribe()
    return SimpleNamespace(conn=conn, store=store, row=row, say=say, call=call, hear=hear, ask=ask, history=spoken_history,
                           said=lambda: [m.content for m in conn.dialogue.dialogue if not m.tool_calls][-2:], left=lambda: len(store.list("default")))


def test_the_server_carries_out_the_yes_and_a_second_one_does_nothing(talk):
    talk.hear(talk.ask())
    assert talk.say("Igen!") == ("Kész, kitöröltem a rajzot.", 0) and talk.said() == ["Igen!", "Kész, kitöröltem a rajzot."]
    assert [row["child"] for row in talk.store.list("default")] == [""]  # Only the one in the question.
    queued = [m.sentence_type for m in list(talk.conn.tts.tts_text_queue.queue) if m.sentence_id == talk.conn.sentence_id]
    assert queued == ["first", "last"]
    talk.hear("Kész, kitöröltem a rajzot.")
    assert talk.say("Igen!", ("Mit játsszunk?", None)) == (None, 1) and talk.left() == 1
    talk.hear("Mit játsszunk?")
    question, _ = talk.say("Igen!", talk.call(action="delete"))  # Even if the model calls the tool, it only asks.
    assert question == "A mai rajznak ez a címe: Cica a kertben. Biztosan töröljem?" and talk.left() == 1


@pytest.mark.parametrize("said", ["Nem!", "Igen, de ne azt!", "Igen? Miért?", "Igen, Zsófiét!", "Mennyi az idő?"])
def test_what_is_no_clear_yes_goes_to_the_model(talk, said):
    talk.hear(talk.ask())
    assert talk.say(said, ("Rendben.", None)) == (None, 1) and talk.left() == 2


@pytest.mark.parametrize("trouble", ["late", "broken", "unheard", "abort"])
def test_a_yes_that_does_not_count_goes_to_the_model(talk, monkeypatch, trouble):
    question = talk.ask()
    if trouble == "broken":
        talk.conn.broken_speech = talk.conn.sentence_id
    if trouble != "unheard":
        talk.hear(question)
    if trouble == "abort":
        talk.history.on_abort(talk.conn)
    if trouble == "late":
        now = talk.history.time.monotonic() + 61
        monkeypatch.setattr(talk.history, "time", SimpleNamespace(monotonic=lambda: now))
    again, calls = talk.say("Igen!", talk.call(action="delete"))
    assert again == question and calls == 1 and talk.left() == 2


def test_a_drawing_that_is_gone_meanwhile(talk):
    talk.hear(talk.ask())
    talk.store.delete("default", talk.row["id"])
    assert talk.say("Igen!") == ("Ez a rajz már nincs meg.", 0) and talk.left() == 1


@pytest.mark.parametrize("name", ["_rows", "atomic_json"])
def test_a_deletion_that_fails_is_never_called_done(talk, monkeypatch, name):
    from core.board import kept

    talk.hear(talk.ask())
    with monkeypatch.context() as patched:
        patched.setattr(kept.DrawingStore if name == "_rows" else kept, name, Mock(side_effect=kept.Unreadable if name == "_rows" else OSError))
        assert talk.say("Igen!") == ("Most nem sikerült kitörölni a rajzot. Próbáljuk meg később!", 0)
    assert talk.left() == 2
    talk.hear("Most nem sikerült kitörölni a rajzot. Próbáljuk meg később!")
    assert talk.say("Igen!", ("Mit játsszunk?", None))[1] == 1 and talk.left() == 2


def test_an_abort_before_the_deletion(talk, monkeypatch):
    from core.board import kept

    talk.hear(talk.ask())
    listed, reads = kept.DrawingStore.list, []

    def aborted(self, home):
        reads.append(home)
        if len(reads) == 2:  # In the tool, after the server has seen the yes.
            talk.conn.client_abort = True
        return listed(self, home)
    with monkeypatch.context() as patched:
        patched.setattr(kept.DrawingStore, "list", aborted)
        assert talk.say("Igen!") == (None, 0)
    assert talk.left() == 2


def test_a_mode_neither_takes_the_yes_nor_ends(talk):
    talk.hear(talk.ask())
    conn = talk.conn
    playing, lesson = object(), object()
    conn.active_riddle, conn.lesson, conn.story_active = playing, lesson, False
    conn.drawing_to_delete = replace(conn.drawing_to_delete, story=True)  # A tale was going on, and send_stt_message has just ended it.
    assert talk.say("Igen, töröld!") == ("Kész, kitöröltem a rajzot.", 0) and talk.left() == 1
    assert conn.active_riddle is playing and conn.lesson is lesson and conn.story_active is True


@pytest.mark.parametrize("said, left", [("Igen!", 1), ("Nem!", 2)])
def test_the_answer_about_the_drawing_is_not_the_guests(talk, said, left):
    """"Marci vagyok. Töröld a cicás rajzot!": the group waits for Marci, but the drawing was asked about last."""
    from core.kids import group

    talk.hear(talk.ask())
    players = group.Group(players=(group.Player("Panni"), group.Player("Zsombi")), guest="Marci", asked=group.GUEST, used=time.monotonic())
    talk.conn.kids_group = players
    talk.say(said, ("Rendben.", None))
    assert talk.left() == left and group.current(talk.conn).players == players.players and group.current(talk.conn).asked == ""
    talk.say("Igen!", ("Mit játsszunk?", None))  # The next yes does not let him in either.
    assert group.current(talk.conn).players == players.players


def test_a_sure_voice_names_the_drawing_and_the_log_does_not(tool, robot, tmp_path, monkeypatch):
    from core.board.kept import DrawingStore
    from core.voiceid import VoiceTurn
    from core.voiceid.decide import VoiceDecision

    monkeypatch.chdir(tmp_path)
    plugin, _ = tool
    _, conn, b = robot
    b.subscribe()
    b.redraw(1, [CAT])
    b.publish(1, [CAT], owner=conn.session_id)
    b.showed()
    conn.dialogue.dialogue = [SimpleNamespace(role="user", content="Tedd el!", tool_calls=None)]
    conn.config["voiceprint_local"] = {"enabled": True}
    conn.services = SimpleNamespace(config=conn.config, family=SimpleNamespace(members=lambda home: []))
    speaker = VoiceTurn({}, VoiceDecision("sure", "Zsófi"), None, 0, "")
    manager = conn.func_handler.tool_manager
    result = asyncio.run(manager.execute_tool("board_keep", {"action": "keep", "child": "Zsófi", "title": "Cica"}, speaker=speaker))
    assert result.result.startswith("kept:")
    assert [row["child"] for row in DrawingStore({}).list("default")] == ["Zsófi"]
    logged = str(manager.logger.mock_calls)
    assert "Executing tool board_keep with keep" in logged and "Zsófi" not in logged and "Cica" not in logged


def test_report_queue_and_persisted_history_contain_only_metadata(tmp_path):
    from queue import Queue
    from core.utils import turn_record
    from core.utils.history_store import HistoryStore
    with patch.dict(sys.modules, {"config.manage_api_client": Mock()}):
        from core.handle.reportHandle import enqueue_tool_report

    args = {"ops":[{"op":"clear"}, {"op":"text", "id":"a", "text":"private-content"},
                   {"op":"private-content"}]}
    history = HistoryStore({"history":{"dir":str(tmp_path)}})
    conn = SimpleNamespace(services=SimpleNamespace(history=history), sentence_id="sid", session_id="session",
                           device_id="robot", config={}, read_config_from_api=True, need_bind=False,
                           chat_history_conf=1, report_queue=Queue())
    try:
        enqueue_tool_report(conn, "board_show", args, "invalid: private-content")
        reports = list(conn.report_queue.queue)
        assert len(reports) == 2 and "private-content" not in str(reports)
        assert "clear" in reports[0][1] and "invalid" in reports[1][1]
        turn_record.begin(conn, "sid", "Kérdés")
        call = turn_record.tool_start(conn, "sid", {"name":"board_show"}, args)
        turn_record.tool_end(conn, "sid", call, "invalid: private-content")
        turn_record.finish(conn)
    finally:
        history.close()
    line = next(tmp_path.glob("*.jsonl")).read_text()
    assert "private-content" not in line
    item, = json.loads(line)["tools"]
    assert item["arguments"] == {"ops":3, "types":["clear", "text"]}
    assert item["result"] == "invalid"


def test_the_tool_says_which_picture_shows_no_feeling(tool):
    plugin, _ = tool

    async def check():
        b = board.hub.board("a")
        b.subscribe()

        def draw(turn, *parts):
            conn = SimpleNamespace(device_id="a", sentence_id=str(turn), turn_count=turn)
            return plugin.board_show(conn, ops=[{"op": "draw", "id": "pic", "back": "meadow", "parts": list(parts), "alt": "Szomorú állatok"}])
        result = await draw(1, "🦁 30 60 50 sad", "🐱 70 60 50 Szomorú,")
        assert "queued" in result.result and "🦁 cannot show a feeling" in result.result and "🐱" not in result.result
        assert b.scene.items["pic"]["parts"] == ["🦁 30 60 50 sad", "🐱 70 60 50 sad"]
        b.times.clear()
        proud = (await draw(1, "🤖 30 60 50 proud")).result
        assert "queued" in proud and "does not show: proud" in proud
        assert "does not show" not in result.result and "feeling" not in (await draw(2, "🐱 70 60 50 sad", "🦁 30 60 50")).result
        assert "🤖 50 60 50 sad" in (await draw(3, "🐱 70 60")).result  # The refusal shows the right form.
    asyncio.run(check())
