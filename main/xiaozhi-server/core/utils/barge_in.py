"""ai-robot: server-side barge-in while the robot speaks.

A device that advertises features.barge_in keeps streaming its (echo-cancelled) microphone
while it plays TTS. Those frames must not reach the normal ASR turn: they carry an echo of the
robot's own voice and would become a "user" turn. Here they go to a separate Azure stream
recognizer instead, but only around voiced frames (VAD + ~300 ms preroll), which bounds the
cost. When a stop phrase shows up in a partial or final transcript and the robot is not saying
it itself (StopSpotter), the device gets {"type": "barge_in"}; it aborts playback exactly like a
local wake word and starts listening. If it stays speaking, the server aborts after 1.5 s.

Config (optional, top level):
  barge_in:
    enabled: true          # false turns the spotting off (frames are still kept from the ASR)
    phrases: [...]         # replaces DEFAULT_STOP_PHRASES
"""

import asyncio
import json
import os
import time
from collections import deque

from core import turn_repair
from core.utils import barge_in_record
from core.utils import story_mode
from core.utils.private_speech import private
from core.utils.stop_phrases import DEFAULT_STOP_PHRASES, StopSpotter

TAG = __name__

try:
    import azure.cognitiveservices.speech as sdk
except (ImportError, OSError, RuntimeError):
    sdk = None

PREROLL_FRAMES = 5      # ~300 ms of 60 ms frames before the first voiced one
HANGOVER_FRAMES = 4     # keep sending a little after the VAD drops
FALLBACK_ABORT_S = 1.5
TAIL_SWALLOW_S = 0.8    # frames in flight after the TTS stop still belong to playback


def _config(conn):
    return (getattr(conn, "config", None) or {}).get("barge_in") or {}


def supported(conn):
    return bool((getattr(conn, "features", None) or {}).get("barge_in"))


def enabled(conn):
    # Off by default since 2026-12-20: stopping by voice while the robot talks did not work (echo).
    return supported(conn) and _config(conn).get("enabled", False) is True


def _spotter(conn):
    spotter = getattr(conn, "_barge_spotter", None)
    if spotter is None:
        spotter = conn._barge_spotter = StopSpotter(_config(conn).get("phrases"))
    return spotter


def spoken(conn, text):
    """Called for every TTS sentence sent to the device."""
    if text and supported(conn):
        _spotter(conn).add_spoken(text)
        session = getattr(conn, "_barge", None)
        if session is not None and session.rec is not None:
            session.rec.event("tts", text=text)
        else:
            # The first sentence_start goes out before the first playback-time mic frame.
            pending = getattr(conn, "_barge_pending_tts", None)
            if pending is None:
                pending = conn._barge_pending_tts = deque(maxlen=4)
            pending.append(text)


def _credentials(conn):
    rest = getattr(getattr(conn, "asr", None), "rest", None)
    key = getattr(rest, "api_key", None) or os.environ.get("AZURE_SPEECH_KEY")
    region = getattr(rest, "region", None) or os.environ.get("AZURE_SPEECH_REGION", "northeurope")
    language = getattr(rest, "language", None) or "hu-HU"
    return key, region, language


def _abort_handler():
    from core.handle.abortHandle import handleAbortMessage  # late: abortHandle imports the handlers
    return handleAbortMessage


def _log(conn):
    return conn.logger.bind(tag=TAG)


PENDING_REF_BYTES = 3 * 32000  # TTS sent before the first playback-time mic frame (pre-buffer)


def sent_audio(conn, opus_packet):
    """Called for every TTS opus packet sent to the device: the reference track of the recording."""
    if not supported(conn) or not getattr(conn, "client_is_speaking", False):
        return
    if not barge_in_record.enabled(conn):
        return
    try:
        decoder = getattr(conn, "_barge_ref_decoder", None)
        if decoder is None:
            import opuslib_next
            decoder = conn._barge_ref_decoder = opuslib_next.Decoder(16000, 1)
        pcm = decoder.decode(bytes(opus_packet), 2880)
    except Exception:
        return  # the reference is a nice-to-have, never a reason to disturb playback
    session = getattr(conn, "_barge", None)
    if session is not None and session.rec is not None:
        session.rec.add_ref(pcm)
    else:
        pending = getattr(conn, "_barge_pending_ref", None)
        if pending is None:
            pending = conn._barge_pending_ref = bytearray()
        if len(pending) < PENDING_REF_BYTES:
            pending += pcm


def _stop_recognizer(recognizer):
    try:
        recognizer.stop_continuous_recognition_async().get()
    except Exception:
        pass  # the session is over either way


class _Session:
    """One speaking period of one connection."""

    def __init__(self, conn):
        self.conn = conn
        self.loop = asyncio.get_running_loop()
        self.started = time.monotonic()
        self.preroll = deque(maxlen=PREROLL_FRAMES)
        self.hangover = 0
        self.pushed = 0
        self.stream = None
        self.recognizer = None
        self.failed = sdk is None
        self.fired = None
        self.heard = ""
        self.rec = barge_in_record.Recording(conn) if barge_in_record.enabled(conn) else None
        pending = getattr(conn, "_barge_pending_tts", None) or ()
        if self.rec is not None:
            for text in pending:
                self.rec.event("tts", text=text)
            self.rec.add_ref(bytes(getattr(conn, "_barge_pending_ref", None) or b""))
        conn._barge_pending_tts = None
        conn._barge_pending_ref = None

    def _start(self):
        key, region, language = _credentials(self.conn)
        if not key:
            raise RuntimeError("no Azure key")
        cfg = sdk.SpeechConfig(subscription=key, region=region)
        cfg.speech_recognition_language = language
        cfg.set_profanity(sdk.ProfanityOption.Raw)
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        self.stream = sdk.audio.PushAudioInputStream(fmt)
        rec = self.recognizer = sdk.SpeechRecognizer(cfg, audio_config=sdk.audio.AudioConfig(stream=self.stream))
        grammar = sdk.PhraseListGrammar.from_recognizer(rec)
        for phrase in _config(self.conn).get("phrases") or DEFAULT_STOP_PHRASES:
            grammar.addPhrase(phrase)
        rec.recognizing.connect(lambda e: self.loop.call_soon_threadsafe(self.on_text, e.result.text, False))
        rec.recognized.connect(lambda e: self.loop.call_soon_threadsafe(self.on_text, e.result.text, True))
        rec.start_continuous_recognition_async()

    def push(self, frame):
        if self.failed:
            return
        try:
            if self.stream is None:
                self._start()
            self.stream.write(frame)
            self.pushed += len(frame)
        except Exception as exc:
            self.failed = True
            _log(self.conn).error(f"barge-in recognizer failed: {exc}")

    def feed(self, frame, have_voice):
        if self.rec is not None:
            self.rec.add(frame)  # all of it, voiced or not: negatives are training data too
        if self.fired:
            return
        if have_voice:
            while self.preroll:
                self.push(self.preroll.popleft())
            self.push(frame)
            self.hangover = HANGOVER_FRAMES
        elif self.hangover > 0:
            self.push(frame)
            self.hangover -= 1
        else:
            self.preroll.append(frame)

    def on_text(self, text, final):
        conn = self.conn
        if self.fired or not text or getattr(conn, "_barge", None) is not self:
            return
        if final:
            self.heard = text
            _log(conn).info(f"barge-in heard: {text}")
            if self.rec is not None:
                self.rec.event("heard", text=text)
        else:
            _log(conn).debug(f"barge-in partial: {text}")
            if self.rec is not None:
                self.rec.event("partial", text=text)  # what Azure made of each attempt, for tuning
        # Story pauses hold no echo, and no audio follows a word said at the end of a pause (the
        # next sentence is not streamed), so a phrase there must not wait for another partial.
        phrase = _spotter(conn).match(text, final or story_mode.active(conn))
        if phrase:
            self.fired = phrase
            if self.rec is not None:
                self.rec.event("stop", phrase=phrase, text=text, final=final)
            _log(conn).info(f"barge-in: '{phrase}' after {time.monotonic() - self.started:.1f}s of speech ({text!r})")
            asyncio.ensure_future(self._fire(phrase))

    async def _fire(self, phrase):
        conn = self.conn
        try:
            await conn.websocket.send(json.dumps({"type": "barge_in", "text": phrase, "session_id": conn.session_id}))
        except Exception as exc:
            _log(conn).warning(f"barge-in send failed: {exc}")
        await asyncio.sleep(FALLBACK_ABORT_S)
        if conn.client_is_speaking and getattr(conn, "_barge", None) is self:
            _log(conn).info("barge-in: the device kept speaking, aborting from the server")
            await _abort_handler()(conn)

    def end(self):
        if self.recognizer is not None:
            recognizer, self.recognizer = self.recognizer, None
            try:
                self.stream.close()
            except Exception:
                pass
            self.loop.run_in_executor(None, _stop_recognizer, recognizer)
        _log(self.conn).info(
            f"barge-in session: speech {time.monotonic() - self.started:.1f}s, "
            f"sent to Azure {self.pushed / 32000:.1f}s, stop={self.fired or '-'}"
        )
        if self.rec is not None:
            ended = "stop" if self.fired else ("abort" if getattr(self.conn, "client_abort", False) else "end")
            barge_in_record.save(self.conn, self.rec, self.loop, ended=ended, stop=self.fired,
                                 sent_to_azure=round(self.pushed / 32000, 2), azure=not self.failed)
            self.rec = None


def _end(conn):
    conn._barge_pending_ref = None  # TTS of a period without mic frames (e.g. an announcement)
    session = getattr(conn, "_barge", None)
    if session is not None:
        conn._barge = None
        conn._barge_tail_until = time.monotonic() + TAIL_SWALLOW_S
        session.end()


def intercept(conn, pcm_frame, have_voice):
    """True when the frame belongs to playback and must not reach the ASR turn."""
    if not supported(conn):
        return False
    if not conn.client_is_speaking:
        _end(conn)
        return time.monotonic() < getattr(conn, "_barge_tail_until", 0.0)
    if turn_repair.waiting(conn):
        return False  # It thinks and has made no sound: a voice now belongs to the turn.
    if not enabled(conn) or not story_mode.active(conn) or private(getattr(conn, "sentence_id", None)):
        return True  # barge-in is only for the pauses of a story (older firmware streams always). The microphone hears a private sentence, too.
    session = getattr(conn, "_barge", None)
    if session is None:
        session = conn._barge = _Session(conn)
    session.feed(pcm_frame, have_voice)
    return True


def close(conn):
    _end(conn)
