"""Exercise the intent and audio handlers without loading server configuration."""

import asyncio
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest


@pytest.fixture
def runtime():
    handlers = Path(__file__).resolve().parents[3] / "core" / "handle"
    stubs = {
        "opuslib_next": Mock(),
        "core.utils.audioRateController": Mock(),
        "core.utils.dialogue": SimpleNamespace(Message=SimpleNamespace),
        "core.utils.util": Mock(
            remove_punctuation_and_length=lambda s: (0, s.replace(" ", "").strip("!"))
        ),
        "core.handle.helloHandle": Mock(checkWakeupWords=AsyncMock(return_value=False)),
        "core.handle.reportHandle": Mock(),
        "plugins_func.register": Mock(),
    }
    with patch.dict(sys.modules, stubs):
        audio = SimpleNamespace(**runpy.run_path(str(handlers / "sendAudioHandle.py")))
        sys.modules["core.handle.sendAudioHandle"] = audio
        intent = SimpleNamespace(**runpy.run_path(str(handlers / "intentHandler.py")))

    conn = SimpleNamespace(
        config={},
        cmd_exit=["退出", "关闭"],
        intent_type="function_call",
        session_id="session",
        sentence_id="old",
        client_abort=True,
        close_after_chat=False,
        calling=False,
        close=AsyncMock(),
        logger=Mock(),
        dialogue=Mock(),
        tts=Mock(),
        clearSpeakStatus=Mock(),
        websocket=SimpleNamespace(send=AsyncMock()),
    )
    return conn, intent, audio


@pytest.mark.parametrize("with_speaker", [False, True])
def test_goodbye_closes_after_last_audio(runtime, with_speaker):
    conn, intent, audio = runtime
    text = "Mondom hogy ne figyelj Robi"
    asr = json.dumps({"speaker": "Juli", "content": text}) if with_speaker else text
    assert asyncio.run(intent.handle_user_intent(conn, asr)) is True
    intent.checkWakeupWords.assert_not_awaited()
    assert json.loads(conn.websocket.send.await_args_list[0].args[0])["text"] == text
    assert conn.close_after_chat and not conn.client_abort
    assert conn.sentence_id and conn.sentence_id != "old"
    user, reply = [call.args[0] for call in conn.dialogue.put.call_args_list]
    assert (user.role, user.content) == ("user", text)
    assert reply.role == "assistant" and reply.content
    conn.tts.tts_one_sentence.assert_called_once_with(
        conn, intent.ContentType.TEXT, content_detail=reply.content
    )
    first, last = [call.args[0] for call in conn.tts.tts_text_queue.put.call_args_list]
    assert first.sentence_id == last.sentence_id == conn.sentence_id
    assert first.sentence_type == intent.SentenceType.FIRST
    assert last.sentence_type == intent.SentenceType.LAST
    conn.close.assert_not_awaited()

    asyncio.run(
        audio.sendAudioMessage(conn, last.sentence_type, [], None, last.sentence_id)
    )
    assert json.loads(conn.websocket.send.await_args.args[0])["state"] == "stop"
    conn.close.assert_awaited_once_with()


def test_disabled_fallback_continues_chat(runtime):
    conn, intent, _ = runtime
    conn.config["exit_phrase_fallback"] = False
    assert asyncio.run(intent.handle_user_intent(conn, "ne figyelj")) is False
    assert not conn.close_after_chat
    conn.websocket.send.assert_not_awaited()
    conn.close.assert_not_awaited()


@pytest.mark.parametrize("command", ["退出", "关闭"])
def test_direct_exit_still_closes_immediately(runtime, command):
    conn, intent, _ = runtime
    assert asyncio.run(intent.handle_user_intent(conn, command + "!")) is True
    conn.close.assert_awaited_once_with()
    conn.tts.tts_one_sentence.assert_not_called()


def test_hello_right_after_wake_is_not_an_exit(runtime):
    conn, intent, _ = runtime
    conn.dialogue = SimpleNamespace(dialogue=[SimpleNamespace(role="system")], put=Mock())
    assert asyncio.run(intent.handle_user_intent(conn, "Szia Robi!")) is False
    assert not conn.close_after_chat


def test_bye_after_a_turn_exits(runtime):
    conn, intent, _ = runtime
    conn.dialogue = SimpleNamespace(
        dialogue=[SimpleNamespace(role="system"), SimpleNamespace(role="user")], put=Mock()
    )
    assert asyncio.run(intent.handle_user_intent(conn, "Szia Robi!")) is True
    assert conn.close_after_chat


def test_a_shy_child_answers_our_hello_with_a_second_one(runtime):
    conn, intent, _ = runtime
    said = [SimpleNamespace(role="user", content="[hang: Peti] Szia!"), SimpleNamespace(role="assistant", content="Szia!")]
    conn.dialogue = SimpleNamespace(dialogue=said, put=Mock())
    assert asyncio.run(intent.handle_user_intent(conn, "Szia.")) is False and not conn.close_after_chat
    said += [SimpleNamespace(role="user", content="Szia."), SimpleNamespace(role="assistant", content="Hogy vagy?")]
    assert asyncio.run(intent.handle_user_intent(conn, "Szia.")) is True and conn.close_after_chat


def test_the_examples_for_the_model_are_no_turn_of_the_child(runtime):
    conn, intent, _ = runtime
    say = lambda text, temporary: SimpleNamespace(role="user", content=text, is_temporary=temporary)  # noqa: E731
    conn.dialogue = SimpleNamespace(dialogue=[SimpleNamespace(role="system"), say("拜拜", True)], put=Mock())
    assert asyncio.run(intent.handle_user_intent(conn, "Szia.")) is False
    assert not conn.close_after_chat
    conn.dialogue.dialogue.append(say("Miért esik az eső?", False))
    assert asyncio.run(intent.handle_user_intent(conn, "Szia.")) is True
    assert conn.close_after_chat


def test_the_example_turns_are_hungarian_and_nobody_said_them():
    """The Chinese ones answered a wish for a tale with "what kind?", against our own rule."""
    import re
    from pathlib import Path
    code = (Path(__file__).parents[3] / "core/connection.py").read_text(encoding="utf-8")
    body = code[code.index("        # Examples in the robot's language"):code.index("    def _init_report_threads")]
    examples = body[:body.index("self.logger")]
    assert not re.search(r"[\u4e00-\u9fff]", examples) and "is_temporary = True" in examples
    assert examples.count(", NOT_SAID)") == examples.count("  example(") == 2
