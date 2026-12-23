"""Offline tests for the Azure streaming worker."""
from tests.ai_robot_paths import ROOT, patch_path, patch_dir_for  # noqa: E402
import importlib.util
import sys
import time
from pathlib import Path
from queue import Queue
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
import requests


class Response:
    def __init__(self, status=200, chunks=(), headers=None, on_chunk=None):
        self.status_code = status
        self.text = "test error"
        self.headers = headers or {}
        self.chunks = chunks
        self.on_chunk = on_chunk
        self.read = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            time.sleep(0.001)
            self.read += 1
            if self.on_chunk:
                self.on_chunk(self.read)
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


@pytest.fixture
def tts():
    modules = {name: ModuleType(name) for name in (
        "config", "config.logger", "core", "core.providers", "core.providers.tts",
        "core.providers.tts.base", "core.providers.tts.dto", "core.providers.tts.dto.dto",
        "core.utils", "core.utils.tts", "core.handle", "core.handle.sendAudioHandle",
    )}
    modules["config.logger"].setup_logging = Mock
    modules["core.providers.tts.base"].TTSProviderBase = object
    modules["core.providers.tts.dto.dto"].SentenceType = SimpleNamespace(FIRST="first")
    modules["core.utils"].textUtils = SimpleNamespace(check_emoji=lambda text: text)
    modules["core.utils.tts"].MarkdownCleaner = SimpleNamespace(clean_markdown=lambda text: text)
    modules["core"].handle = modules["core.handle"]
    modules["core.handle"].sendAudioHandle = modules["core.handle.sendAudioHandle"]
    modules["core.handle.sendAudioHandle"].send_tts_message = lambda *args: None

    path = patch_path("tts_azure.py")
    modules["core.utils"].__path__ = [str(patch_dir_for("turn_timing.py"))]
    spec = importlib.util.spec_from_file_location("tts_azure", path)
    azure = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(azure)
    azure.time = SimpleNamespace(time=lambda: 0, sleep=Mock())

    provider = azure.TTSProvider.__new__(azure.TTSProvider)
    provider.conn = SimpleNamespace(client_abort=False, sentence_id="old")
    provider.current_sentence_id = "old"
    provider._correct_words_pattern = None
    provider.robot_fx_cfg = None
    provider.tts_audio_queue = Queue()
    provider.ensure_encoder = Mock()
    provider.http = Mock()
    provider.url = "https://example.invalid"
    provider.api_key = "test"
    provider._ssml = lambda text, sentence_end=False: text
    provider.sleep = azure.time.sleep
    provider.log = azure.logger.bind.return_value
    return provider


@pytest.mark.parametrize("segments", [[("Hmm, gondolkodom", 21)], [("Hmm", 6), ("gondolkodom", 21)]])
def test_only_first_real_packet_reports(tts, segments):
    conn = tts.conn
    conn.logger = Mock()
    info = conn.logger.bind.return_value.info
    conn.turn_t = {"sid": "old", "speech_end": time.monotonic() - 3}
    conn._robot_filler = {"sid": "old", "filler_end": len("🤔 Hmm, gondolkodom...")}
    tts.http.post.side_effect = [Response(chunks=[b"ab", b"cd"]) for _ in range(len(segments) + 2)]
    handler = Mock()

    def encode(data, end_of_stream, callback):
        if data:
            callback(data)

    tts.ensure_encoder.return_value.encode_pcm_to_opus_stream.side_effect = encode
    for text, processed in segments:
        tts.processed_chars = processed
        tts.to_tts_stream(text, handler)
        assert set(conn.turn_t) == {"sid", "speech_end", "filler"}
        info.assert_not_called()
    tts.to_tts_stream("Answer", handler)
    assert conn.turn_t == {}
    tts.to_tts_stream("More", handler)
    info.assert_called_once()
    line = info.call_args.args[0]
    assert "filler at " in line
    for step in ("first_seg", "first_pcm", "first_opus"):
        assert f">{step} " in line and f">{step} -" not in line
    assert handler.call_args_list == [call(b"ab"), call(b"cd")] * (len(segments) + 2)


def test_replaced_reply_during_encoding(tts):
    tts.conn.turn_t = {"sid": "old"}
    tts.http.post.return_value = Response(chunks=[b"ab"])
    handler = Mock()

    def encode(data, end_of_stream, callback):
        if data:
            tts.conn.turn_t.clear()
            tts.conn.turn_t.update(sid="new")
            callback(data)

    tts.ensure_encoder.return_value.encode_pcm_to_opus_stream.side_effect = encode
    tts.to_tts_stream("Answer", handler)
    assert tts.conn.turn_t == {"sid": "new"}
    handler.assert_called_once_with(b"ab")


@pytest.mark.parametrize("change", [{"client_abort": True}, {"sentence_id": "new"}])
def test_interrupt_mid_stream(tts, change):
    def interrupt(index):
        if index == 3:
            vars(tts.conn).update(change)

    response = Response(chunks=[b"ab"] * 20, on_chunk=interrupt)
    tts.http.post.return_value = response
    handler = Mock()
    text = "a" * 50
    tts.to_tts_stream(text, handler)

    assert response.read == 3 and response.closed
    tts.http.post.assert_called_once()
    encoder = tts.ensure_encoder.return_value
    assert encoder.encode_pcm_to_opus_stream.call_args_list == [
        call(b"ab", end_of_stream=False, callback=handler)
    ] * 2
    encoder.reset_state.assert_called_once_with()
    assert tts.log.info.call_args_list[-1] == call("Azure TTS aborted: " + text[:40])
    assert tts.log.info.call_count == 2  # first audio and abort


def test_abort_before_first_chunk(tts):
    response = Response(chunks=[b"ab"], on_chunk=lambda _: setattr(tts.conn, "client_abort", True))
    tts.http.post.return_value = response
    tts.to_tts_stream("stop")
    assert response.closed and tts.tts_audio_queue.empty()
    tts.ensure_encoder.return_value.encode_pcm_to_opus_stream.assert_not_called()
    tts.ensure_encoder.return_value.reset_state.assert_called_once_with()
    tts.log.info.assert_called_once_with("Azure TTS aborted: stop")


def test_already_stale(tts):
    tts.conn.sentence_id = "new"
    tts.to_tts_stream("stop")
    tts.http.post.assert_not_called()
    assert tts.tts_audio_queue.empty()
    tts.ensure_encoder.return_value.reset_state.assert_called_once_with()


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_permanent_http_error(tts, status):
    response = Response(status)
    tts.http.post.return_value = response
    tts.to_tts_stream("test")
    tts.http.post.assert_called_once()
    assert response.closed and tts.tts_audio_queue.empty()
    tts.sleep.assert_not_called()
    tts.log.error.assert_called_once()


@pytest.mark.parametrize("status,headers,wait", [
    (503, {}, 0.9),
    (429, {}, 0.9),
    (429, {"Retry-After": "0"}, 0),
    (429, {"Retry-After": "2"}, 4),
    (429, {"Retry-After": "Thu, 01 Jan 1970 00:00:01 GMT"}, 2),
    (429, {"Retry-After": "30"}, 0.9),
    (429, {"Retry-After": "invalid"}, 0.9),
])
def test_http_retry_limit(tts, status, headers, wait):
    responses = [Response(status, headers=headers) for _ in range(tts.MAX_ATTEMPTS)]
    tts.http.post.side_effect = responses
    tts.to_tts_stream("test")
    assert tts.http.post.call_count == tts.MAX_ATTEMPTS
    assert all(r.closed for r in responses)
    assert sum(c.args[0] for c in tts.sleep.call_args_list) == pytest.approx(wait)
    assert tts.tts_audio_queue.empty()


@pytest.mark.parametrize("failure", [
    requests.ConnectionError(), requests.Timeout(),
    Response(chunks=[requests.exceptions.ChunkedEncodingError()]),
])
def test_transient_error_then_success(tts, failure):
    tts.http.post.side_effect = [failure, Response(chunks=[b"ok"])]
    tts.to_tts_stream("test")
    assert tts.http.post.call_count == 2
    assert tts.tts_audio_queue.qsize() == 1


def test_unrelated_error_is_not_retried(tts):
    tts.http.post.side_effect = ValueError("invalid input")
    tts.to_tts_stream("test")
    tts.http.post.assert_called_once()
    tts.log.error.assert_called_once()


def test_cancel_during_retry_after(tts):
    response = Response(429, headers={"Retry-After": "2"})
    tts.http.post.return_value = response
    tts.sleep.side_effect = lambda _: setattr(tts.conn, "client_abort", True)
    tts.to_tts_stream("stop")
    assert response.closed and tts.tts_audio_queue.empty()
    tts.http.post.assert_called_once()
    tts.sleep.assert_called_once()
    assert 0 < tts.sleep.call_args.args[0] <= 0.1
    tts.log.info.assert_called_once_with("Azure TTS aborted: stop")
    tts.ensure_encoder.return_value.reset_state.assert_called_once_with()


@pytest.mark.parametrize("abort", [False, True])
def test_broken_stream_after_audio_never_retries(tts, abort):
    def interrupt(index):
        if index == 2:
            tts.conn.client_abort = abort

    response = Response(chunks=[b"ab", requests.exceptions.ChunkedEncodingError()], on_chunk=interrupt)
    tts.http.post.return_value = response
    handler = Mock()
    tts.to_tts_stream("test", handler)
    tts.http.post.assert_called_once()
    assert response.closed
    encoder = tts.ensure_encoder.return_value
    if abort:
        encoder.reset_state.assert_called_once_with()
        encoder.encode_pcm_to_opus_stream.assert_called_once_with(b"ab", end_of_stream=False, callback=handler)
        assert not hasattr(tts.conn, "broken_speech")
    else:
        assert tts.conn.broken_speech == "old"
        assert tts.tts_audio_queue.get_nowait()[2] == "test"  # The caption goes out as before.
        encoder.encode_pcm_to_opus_stream.assert_called_with(b"", end_of_stream=True, callback=handler)


@pytest.mark.parametrize("ids", [("old", "old"), (None, "new"), ("old", None)])
def test_normal_stream(tts, ids):
    tts.current_sentence_id, tts.conn.sentence_id = ids
    if ids[1] is None:
        del tts.conn.sentence_id
        del tts.conn.client_abort
    response = Response(chunks=[b"abc", b"", b"d", b"ef"])
    tts.http.post.return_value = response
    handler = Mock()
    tts.to_tts_stream("test", handler)
    assert response.closed and response.read == 4
    tts.http.post.assert_called_once()
    assert tts.tts_audio_queue.get_nowait() == ("first", None, "test", ids[0])
    assert tts.tts_audio_queue.empty()
    encoder = tts.ensure_encoder.return_value
    assert encoder.encode_pcm_to_opus_stream.call_args_list == [
        call(chunk, end_of_stream=False, callback=handler) for chunk in (b"ab", b"cd", b"ef")
    ] + [call(b"", end_of_stream=True, callback=handler)]
    encoder.reset_state.assert_not_called()
