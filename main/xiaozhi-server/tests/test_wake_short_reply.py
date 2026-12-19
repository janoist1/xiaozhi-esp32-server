"""ai-robot: the wake word starts listening silently, or with one random short phrase when configured."""
import asyncio
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

_FILE = Path(__file__).resolve().parents[1] / "core" / "handle" / "textHandler" / "listenMessageHandler.py"


def _strip(s):
    return (0, "".join(c for c in s if c not in " ,.!?"))


# Load the handler without the server config / logger: stub the heavy imports.
_stubs = {
    "core.utils.turn_timing": Mock(),
    "core.utils.dialogue": SimpleNamespace(Message=SimpleNamespace),
    "core.providers.asr.dto.dto": Mock(),
    "core.handle.receiveAudioHandle": Mock(),
    "core.handle.reportHandle": Mock(),
    "core.handle.sendAudioHandle": Mock(),
    "core.handle.textMessageHandler": SimpleNamespace(TextMessageHandler=object),
    "core.handle.textMessageType": Mock(),
    "core.utils.util": Mock(remove_punctuation_and_length=_strip),
    "core.providers.tts.dto.dto": Mock(),
}
with patch.dict(sys.modules, _stubs):
    _ns = runpy.run_path(str(_FILE))
mod = SimpleNamespace(**_ns)


def _conn(config):
    tts = Mock()
    return SimpleNamespace(
        config={"enable_greeting": False, "wakeup_words": ["Mikrobi", "FigyeljRobi"], **config},
        tts=tts, client_have_voice=True, client_abort=True, client_is_speaking=True, sentence_id="old",
        last_activity_time=0, reset_audio_states=Mock(), logger=Mock(), dialogue=Mock(),
    )


def _detect(conn, text):
    stt, tts_msg, chat = AsyncMock(), AsyncMock(), AsyncMock()
    g = mod.ListenTextMessageHandler.handle.__globals__
    with patch.dict(g, {"send_stt_message": stt, "send_tts_message": tts_msg, "startToChat": chat,
                        "enqueue_asr_report": Mock()}):
        asyncio.run(mod.ListenTextMessageHandler().handle(conn, {"type": "listen", "state": "detect", "text": text}))
    return stt, tts_msg, chat


def test_reply_picker():
    assert mod._wake_short_reply({}) is None
    assert mod._wake_short_reply({"wake_short_replies": []}) is None
    assert mod._wake_short_reply({"wake_short_replies": ["  ", 3]}) is None
    assert mod._wake_short_reply({"wake_short_replies": ["Igen?", "Mondd!"]}) in ("Igen?", "Mondd!")


def test_silent_by_default():
    for text in ("Mikrobi", "Figyelj, Robi"):
        conn = _conn({})
        stt, tts_msg, chat = _detect(conn, text)
        stt.assert_awaited_once()
        tts_msg.assert_awaited_once_with(conn, "stop", None)
        chat.assert_not_awaited()
        conn.tts.tts_one_sentence.assert_not_called()
        assert conn.client_is_speaking is False


def test_short_reply_when_configured():
    conn = _conn({"wake_short_replies": ["Igen?"]})
    stt, tts_msg, chat = _detect(conn, "Mikrobi")
    chat.assert_not_awaited()
    tts_msg.assert_not_awaited()
    conn.tts.tts_one_sentence.assert_called_once()
    assert conn.tts.tts_one_sentence.call_args.kwargs["content_detail"] == "Igen?"
    assert conn.sentence_id != "old" and conn.client_abort is False
    conn.dialogue.put.assert_not_called()


def test_other_text_still_goes_to_llm():
    conn = _conn({"wake_short_replies": ["Igen?"]})
    _, _, chat = _detect(conn, "Mesélj egy mesét")
    chat.assert_awaited_once()
