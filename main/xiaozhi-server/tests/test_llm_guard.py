"""Offline tests for OpenAI client options and failed voice turns."""
from tests.ai_robot_paths import ROOT, patch_path, patch_dir_for  # noqa: E402
import importlib.util
import sys
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


def load_patch(name):
    path = patch_path(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeOpenAI:
    def __init__(self):
        self.with_options = Mock()


@pytest.fixture
def guard():
    try:
        import httpx
    except ImportError:
        httpx = SimpleNamespace(Timeout=SimpleNamespace)
    with patch.dict(sys.modules, {
        "config.logger": SimpleNamespace(setup_logging=Mock),
        "openai": SimpleNamespace(OpenAI=FakeOpenAI),
        "httpx": httpx,
    }):
        return load_patch("llm_guard")


@pytest.mark.parametrize("config, phases, retries", [
    ({}, (3, 20, 5, 2), 0),
    ({"timeout": {"connect": 1, "read": 45, "write": 4, "pool": 3}, "max_retries": 1},
     (1, 45, 4, 3), 1),
    ({"timeout": {"read": 30}}, (3, 30, 5, 2), 0),
    ({"timeout": 7.5}, (7.5, 7.5, 7.5, 7.5), 0),
    ({"timeout": {"read": None}, "max_retries": -1}, (3, 20, 5, 2), 0),
])
def test_client_options(guard, config, phases, retries):
    client = FakeOpenAI()
    llm = SimpleNamespace(client=client)
    guard.harden_llm_client(llm, dict(config, api_key="fake-key"))
    client.with_options.assert_called_once()
    assert llm.client is client.with_options.return_value
    options = client.with_options.call_args.kwargs
    timeout = options["timeout"]
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == phases
    assert options["max_retries"] == retries
    info = guard.logger.bind.return_value.info
    info.assert_called_once()
    assert "fake-key" not in str(info.call_args)


def test_unsupported_clients(guard):
    other = Mock()
    guard.harden_llm_client(SimpleNamespace(client=other), {})
    other.with_options.assert_not_called()
    client = FakeOpenAI()
    client.with_options.side_effect = TypeError
    llm = SimpleNamespace(client=client)
    guard.harden_llm_client(llm, {})
    assert llm.client is client
    guard.logger.bind.return_value.info.assert_not_called()


def make_connection():
    # Load the real policy, board hub and voice state before stubbing providers.
    import core.agent_policy
    import core.board
    import core.device_scope
    import core.utils
    import core.voiceid

    stubs = {name: Mock() for name in (
        "websockets", "opuslib_next", "numpy", "config.logger", "config.config_loader",
        "config.manage_api_client", "plugins_func.loadplugins", "plugins_func.register",
        "core.auth", "core.utils.llm_guard", "core.utils.log_redact",
        "core.utils.util", "core.utils.modules_initialize", "core.utils.dialogue",
        "core.utils.prompt_manager", "core.utils.voiceprint_provider", "core.handle.reportHandle",
        "core.handle.textHandle", "core.handle.sendAudioHandle", "core.providers.tts.default",
        "core.providers.asr.dto.dto", "core.providers.tools.unified_tool_handler",
    )}
    stubs["core.providers.tts.dto.dto"] = SimpleNamespace(
        TTSMessageDTO=SimpleNamespace,
        SentenceType=SimpleNamespace(FIRST="first", MIDDLE="middle", LAST="last"),
        ContentType=SimpleNamespace(TEXT="text", ACTION="action"),
    )
    stubs["core.utils.util"].get_system_error_response = lambda c: c["system_error_response"]
    with patch.dict(sys.modules, stubs):
        filler = load_patch("thinking_filler")
        filler.threading = SimpleNamespace(Lock=filler.threading.Lock, Timer=Mock())
        with patch.object(core, "thinking_filler", filler, create=True), \
                patch.object(core.utils, "textUtils", Mock(), create=True), \
                patch.object(core.utils, "turn_record", Mock(), create=True), \
                patch.object(core.utils, "turn_timing", Mock(), create=True):
            module = load_patch("connection")

    handler = module.ConnectionHandler
    conn = handler.__new__(handler)
    conn.logger = Mock()
    conn.config = {"system_error_response": "Please try again."}
    conn.tts = SimpleNamespace(tts_text_queue=Queue())
    conn.session_id = "session"
    conn.sentence_id = "parent"
    conn.client_abort = False
    conn.intent_type = "nointent"
    conn.dialogue = Mock(dialogue=[])
    conn.dialogue.get_llm_dialogue_with_memory.return_value = []
    conn.memory = None
    conn.llm = Mock()
    return module, conn


@pytest.mark.parametrize("depth", [0, 1])
@pytest.mark.parametrize("during_stream", [False, True])
def test_failed_turn(depth, during_stream):
    _, conn = make_connection()
    if during_stream:
        conn.llm.response.return_value = iter(Mock(side_effect=TimeoutError), None)
    else:
        conn.llm.response.side_effect = TimeoutError
    sid = conn.sentence_id if depth else None
    assert conn.chat("Hello", depth=depth, current_sentence_id=sid) is None
    conn.llm.response.assert_called_once()
    messages = list(conn.tts.tts_text_queue.queue)
    assert all(m.sentence_id == conn.sentence_id for m in messages)
    if depth == 0:
        assert [m.sentence_type for m in messages] == ["first", "middle", "last"]
        assert messages[-1].content_type == "action"
        assert conn._robot_filler["done"]
    else:
        assert conn.sentence_id == "parent"
        assert [m.sentence_type for m in messages] == ["middle"]
    error = next(m for m in messages if m.sentence_type == "middle")
    assert error.content_type == "text"
    assert error.content_detail == conn.config["system_error_response"]
