"""Per-connection Azure Speech streaming ASR for 16 kHz mono s16 PCM.

Uses the same credentials, language, output_dir and corrections as azure.py.
Additional options: phrases, phrase_limit, segmentation_silence_ms,
segmentation_strategy, final_wait_ms, max_turn_s and turn_end: names, fresh_tolerance_ms,
stable_ms, max_wait_ms, cutoff_window_ms, empty_retry_min_clip_ms, echo_guard_ms
and waits: {name in turn_end.WAITS: ms}, read at start. Whatever is missing there has the value of the code. quick_ms, short_ms, long_ms, vocative_ms,
empty_ms, min_short_ms, adaptive_max_ms and quick_phrases of older configurations are ignored.
"""
import asyncio
import json
import math
from contextvars import copy_context
import threading
import time
from dataclasses import dataclass, field
from itertools import islice

import numpy as np

from core import thread_adapter, turn_repair, turn_settings, turn_stats, voiceid
from core.ota import consent
from config.logger import setup_logging
from core.providers.asr.azure import (
    ASRProvider as RestProvider, NOT_UNDERSTOOD_MIN_CLIP_S, DEFAULT_CORRECTIONS, _build_corrections, _correct,
)
from core.providers.asr.base import ASRProviderBase
from core.providers.asr.dto.dto import InterfaceType
from core.providers.asr.phrases import (
    DEFAULT_PHRASE_LIMIT, build_phrases, extract_context_phrases, extract_prompt_phrases,
    extract_tool_phrases, extract_tool_results,
)
from core.utils.util import speech_lead_in, tail_bytes
from core.providers.asr.turn_end import DEFAULT_NAMES, WAITS, tuned, turn_end_wait

logger = setup_logging().bind(tag=__name__)

try:
    import azure.cognitiveservices.speech as sdk
except (ImportError, OSError, RuntimeError) as exc:
    sdk = None
    logger.error(f"Azure Speech SDK unavailable, using REST: {exc}")

try:
    from core.utils import phrase_learning
except ImportError:
    phrase_learning = None

LEARNED_PHRASE_LIMIT = 50
# How far (s) the voice may reach past the text before the text counts as late, see _late(). Silero hears a voice up to 0.4 s late.
BEHIND_PARTIAL = 0.5
BEHIND_FINAL = 1.0  # Azure closes a sentence after 0.6 s of silence, so what it wrote reaches that much further.
WORDLESS = 0.4  # this much voice without any text yet
STALE_MARGIN = 0.5  # s; text that is not fresh ends a turn this long after its wait at the earliest

DEFAULT_PHRASES = (
    "mondd újra", "ismételd meg", "Mikrobi", "Robi", "Nándi", "Nándi táskája",
    "Kamilla", "Kamilla táskája", "Viola", "Viola táskája", "varázsolj",
    "varázsolj a táskára", "mit látsz", "mikor jön a busz", "mikor jön a villamos",
    "hangosabban", "halkabban", "mesélj", "mesélj egy mesét",
    "táska", "kijelzős táska", "hátizsák", "LED-es táska", "animáció", "fényerő",
    "kapcsold ki", "kapcsold be", "tegyél fel", "pillangót", "galéria",
    "BKV", "villamos", "busz", "metró", "HÉV", "megálló", "menetrend",
    "fotózd le", "mi van előtted", "mit tartok a kezemben",
)

# Somebody who was cut off gets more time in the rest of the conversation. A command, a right answer or a move ends as soon as ever.
STRETCHED = ("complete", "telling", "incomplete")
# s without a new word that end a turn although the voices go on, and from which length on without his name. Measured on 205 real recordings
# (2026-12-24/25): 16 of the 19 that ran into the limit of 30 s end after 16 s on average.
WORDS_OVER_NAMED, WORDS_OVER, LONG_TURN = 1.2, 1.6, 8
PATIENCE_STEP, MAX_PATIENCE, MAX_STRETCHED_MS = 1.3, 1.8, 6000
CLEAN_TURNS = 3  # after so many turns without a cut-off, one step back
IMPATIENT_WITHIN = 15  # s after a turn, "hahó" is about its reply


class _Transcript:
    """SDK threads only see this turn's transcript. Never touch the connection here."""

    def __init__(self):
        self.lock = threading.Lock()
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.waiting = self.sealed = self.stopped = False
        self.failed = sdk is None
        self.finals = []
        self.ota = False
        self.first_final = None
        self.partial = ""
        self.status = "Empty"
        self.offset = None
        self.covered = 0.0
        self.no_match = False
        self.last_event = time.monotonic()

    def text(self):
        # Caller holds lock or has sealed the transcript.
        return " ".join(self.finals + [self.partial]).strip()

    def _notify(self):
        # Only wake a waiter for events *after* the decision. Earlier finals
        # may already have been superseded by a partial for a new segment.
        # An OTA reply wakes only on its answer or the end of the stream, never on noise or a filler.
        wake = self.first_final is not None or self.stopped if self.ota else self.waiting
        if wake and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.ready.set)

    def update(self, event, final):
        r = event.result
        with self.lock:
            if self.sealed or self.failed or self.ota and self.first_final is not None:
                return
            self.last_event = time.monotonic()
            text = (r.text or "").strip()
            offset = (r.offset or 0) / 1e7
            self.covered = offset + (r.duration or 0) / 1e7
            if text and not self.finals:
                self.offset = offset
            if not final:
                self.partial = text
                self.status = "Partial"
                return
            self.partial = ""
            if self.ota:
                # The first real reply decides, as before; noise (NoMatch) and bare hesitation sounds
                # before it do not close the window. A background sentence still ends it as unclear.
                text = "" if r.reason == sdk.ResultReason.NoMatch else text
                if not consent.is_filler(text):
                    self.first_final = text
                self._notify()
                return
            if r.reason == sdk.ResultReason.NoMatch:
                details = getattr(r, "no_match_details", None)
                initial = details and details.reason == sdk.NoMatchReason.InitialSilenceTimeout
                if self.finals:
                    self.status = "Success"
                else:
                    self.status = "InitialSilenceTimeout" if initial else "NoMatch"
                self.no_match |= not initial
            else:
                self.status = "Success"
                if text:
                    self.finals.append(text)
            self._notify()

    def fail(self, reason):
        with self.lock:
            if self.sealed or self.failed:
                return
            self.failed = True
            self._notify()
        if not getattr(self, "private", False):
            logger.warning(f"Azure ASR stream failed, using REST for this turn: {reason}")

    def canceled(self, event):
        details = event.cancellation_details
        if details.reason == sdk.CancellationReason.Error:
            self.fail(details.error_details or details.reason)

    def session_stopped(self, event):
        with self.lock:
            if not self.sealed:
                self.stopped = True
                self._notify()


@dataclass
class _Turn:
    conn: object
    started: float = field(default_factory=time.monotonic)
    result: _Transcript = field(default_factory=_Transcript)
    delivered: asyncio.Event = field(default_factory=asyncio.Event)
    watchdog: asyncio.Task = None
    stream: object = None
    recognizer: object = None
    finishing: bool = False
    audio_bytes: int = 0
    reserved_bytes: int = 0
    last_voice: float = 0.0
    speech_end: float = 0.0
    voiced: float = 0.0  # s with a voice in it
    speaking: bool = False  # the robot was speaking when it began
    aside: bool = False  # it began while the robot was thinking, and is only noted
    decision: float = 0.0
    ahead: float = 0.0  # s that the voice reached past the text at the decision
    kind: str = ""
    wait_ms: int = 0
    situation: str = ""
    early: object = None  # early_start.Watch
    by_words: bool = False  # it ended because no word came any more, not for silence
    judged: tuple = ()  # (text, what else it was judged from, (wait in ms, kind)), see _judge
    peak: float = 0.0
    gain: float = 0.0
    rest_path: str = None
    raw_text: str = ""
    fixed_text: str = ""
    owner: consent.RecognitionTurn | None = None

    def __post_init__(self):
        if self.owner is None:
            self.owner = consent.watch(self.conn)
        self.result.ota = self.ota_reply is not None

    @property
    def ota_reply(self):
        return self.owner.reply if self.owner else None

    def words(self):
        with self.result.lock:
            text = self.result.text()
        return text if any(ch.isalnum() for ch in text or "") else ""

    def normalize(self, frame):
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32)
        peak = float(np.max(np.abs(samples))) if samples.size else 0
        if peak > self.peak:
            self.peak = peak
            # Less boost for an OTA reply: room noise must not be lifted into words.
            limit = 12.0 if self.ota_reply else 24.0
            self.gain = min(limit, -3.0 - 20 * math.log10(peak / 32768))
        if not self.gain:
            return frame
        return np.clip(samples * (10 ** (self.gain / 20)), -32768, 32767).astype("<i2").tobytes()


def _device_id(conn):
    return getattr(conn, "device_id", None) or (getattr(conn, "headers", None) or {}).get("device-id")


def _learned_phrases(conn):
    if phrase_learning is None:
        return ()
    options = {"scope": conn.scope} if getattr(conn, "scope", None) else {}
    phrases = phrase_learning.learned_phrases(_device_id(conn), limit=LEARNED_PHRASE_LIMIT, **options)
    return islice(phrases, LEARNED_PHRASE_LIMIT)


def _kids_phrases(conn):
    from core import kids
    from core.kids import games, routines

    if not kids.enabled(conn):
        return ()
    desk = routines.desk_of(conn)
    return games.phrase_hints(getattr(conn, "active_riddle", None), routine=bool(desk and desk.item))


def _record_phrase_learning(conn, text, raw_text):
    try:
        bot_reply = phrase_learning.last_bot_reply(conn)
    except Exception as exc:
        logger.debug(f"phrase learning last_bot_reply failed ({type(exc).__name__})")
        bot_reply = None
    try:
        scope = getattr(conn, "scope", None)
        options = {"scope": scope, "turns": conn._phrase_turns} if scope and not scope.legacy else {}
        events = phrase_learning.record_turn(_device_id(conn), text, raw_text=raw_text, bot_reply=bot_reply, **options)
        if events:
            logger.info(f"phrase learning events: {events}")
    except Exception as exc:
        logger.debug(f"phrase learning record_turn failed ({type(exc).__name__})")


def _wait_for_start(future, result):
    try:
        future.get()
    except Exception as exc:
        result.fail(exc)


def _save_stats():
    try:
        turn_stats.save()
    except Exception as exc:
        logger.warning(f"turn_end: numbers not saved ({type(exc).__name__})")


def _stop(recognizer):
    try:
        recognizer.stop_continuous_recognition_async().get()
    except Exception as exc:
        logger.warning(f"Azure ASR stream stop failed: {exc}")


class ASRProvider(ASRProviderBase):
    preroll_ms = 1800  # searched for the beginning of the speech, see speech_lead_in
    repair = adapt = False

    def __init__(self, config: dict, delete_audio_file: bool):
        super().__init__()
        self.interface_type = InterfaceType.STREAM
        self.rest = RestProvider(config, delete_audio_file)
        self.output_dir = self.rest.output_dir
        self.delete_audio_file = delete_audio_file
        self.isolated = config.get("isolated", False)
        self.reserve_stream = None
        self.corrections = [] if self.isolated else _build_corrections(config.get("corrections"))
        self.misheard = tuple({**DEFAULT_CORRECTIONS, **(config.get("corrections") or {})})
        configured = config.get("phrases") or ()
        if isinstance(configured, str):
            configured = (configured,)
        self.config_phrases = (*configured, *DEFAULT_PHRASES)
        if self.isolated:
            self.config_phrases = self.misheard = ()
        limit = config.get("phrase_limit")
        self.phrase_limit = int(limit) if limit is not None else DEFAULT_PHRASE_LIMIT
        self.segmentation_ms = config.get("segmentation_silence_ms", 600)
        self.strategy = config.get("segmentation_strategy")
        self.params = dict(config.get("turn_end") or {})
        wrong = turn_settings.defaults(self.params)[1]
        if wrong:
            logger.warning(f"turn_end.waits, defaults used instead: {'; '.join(wrong)}")
        self._settle()
        if changed := {name: ms for name, ms in self.waits.items() if ms != WAITS[name]}:
            logger.info(f"turn_end.waits from the configuration or the admin page: {changed}")
        self.patience, self._clean = 1.0, 0  # longer waits for somebody who was cut off, see _learn()
        self._last_judged = None  # (situation, kind, when the voice ended) of the last turn with words
        self.cutoffs = 0  # turns that began right after another one: it was probably ended too early
        self.retry_min_clip = float(self.params.get("empty_retry_min_clip_ms", 1500)) / 1000
        self.echo_guard = float(self.params.get("echo_guard_ms", 2000)) / 1000
        self.cutoff_window = float(self.params.get("cutoff_window_ms", 1500)) / 1000
        self._last_end = self._last_word_end = -math.inf
        self.names = self.params.get("names")
        if self.names is None:
            self.names = () if self.isolated else DEFAULT_NAMES
        self.tolerance = float(self.params.get("fresh_tolerance_ms", 150)) / 1000
        self.stable = float(self.params.get("stable_ms", 450)) / 1000
        self.max_wait = float(self.params.get("max_wait_ms", 2500)) / 1000
        self.max_turn = float(config.get("max_turn_s", self.params.get("max_turn_s", 30)))
        self.final_wait = float(config.get("final_wait_ms", self.params.get("final_wait_ms", 400))) / 1000
        self._turn = None
        self._closed = False

    def _phrases_for_turn(self, conn):
        def dialogue():
            return getattr(getattr(conn, "dialogue", None), "dialogue", ()) or ()

        def tool_schemas():
            handler = getattr(conn, "func_handler", None)
            return extract_tool_phrases(handler.get_functions()) if handler is not None else ()

        readers = (
            ("learned", 50, lambda: _learned_phrases(conn)),
            ("thread", 47, lambda: thread_adapter.phrases(conn)),
            ("kids", 45, lambda: _kids_phrases(conn)),
            ("config", 40, lambda: self.config_phrases),
            ("prompt", 30, lambda: extract_prompt_phrases(getattr(conn, "prompt", None))),
            ("tools", 20, lambda: extract_tool_results(dialogue())),
            ("tools", 20, tool_schemas),
            # TODO: add household names when they are exposed on the connection.
            ("households", 10, tuple),
            ("context", 0, lambda: extract_context_phrases(dialogue())),
        )
        if self.isolated:
            readers = readers[:1]  # Only this device's learned hints. No prompt LRU or schema extraction.
        sources = []
        for name, priority, read in readers:
            try:
                # Materialize each source here so iterator failures stay isolated.
                sources.append((name, priority, tuple(read())))
            except Exception as exc:
                logger.debug(f"phrase source {name} skipped ({type(exc).__name__})")
        phrases, counts = build_phrases(sources, self.phrase_limit, exclude=self.misheard)
        breakdown = ", ".join(f"{name} {count}" for name, count in counts.items() if count)
        logger.debug(f"phrases: {len(phrases)}" + (f" ({breakdown})" if breakdown else ""))
        return phrases

    def _start(self, turn):
        cfg = sdk.SpeechConfig(subscription=self.rest.api_key, region=self.rest.region)
        cfg.speech_recognition_language = self.rest.language
        cfg.set_profanity(sdk.ProfanityOption.Raw)
        if self.segmentation_ms:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(self.segmentation_ms))
        if self.strategy:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationStrategy, self.strategy)
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        turn.stream = sdk.audio.PushAudioInputStream(fmt)
        rec = turn.recognizer = sdk.SpeechRecognizer(cfg, audio_config=sdk.audio.AudioConfig(stream=turn.stream))
        grammar = sdk.PhraseListGrammar.from_recognizer(rec)
        for phrase in self._phrases_for_turn(turn.conn):
            grammar.addPhrase(phrase)
        result = turn.result
        rec.recognizing.connect(lambda e: result.update(e, False))
        rec.recognized.connect(lambda e: result.update(e, True))
        rec.canceled.connect(result.canceled)
        rec.session_stopped.connect(result.session_stopped)
        future = rec.start_continuous_recognition_async()
        # The push stream accepts audio while Azure is still connecting.
        asyncio.get_running_loop().run_in_executor(None, _wait_for_start, future, result)

    async def receive_audio(self, conn, pcm_frame, audio_have_voice):
        owner = consent.watch(conn)
        if self._turn and self._turn.finishing:
            # Backpressure the base audio consumer until metering/chat returns.
            await self._turn.delivered.wait()
        if self._closed or consent.stale(conn, owner):
            return
        # A new listen/start can clear the previous buffer between watchdog ticks.
        if self._turn and not conn.asr_audio:
            self.stop_ws_connection()
        await super().receive_audio(conn, pcm_frame, audio_have_voice)
        now = time.monotonic()
        turn = self._turn
        if turn is None and audio_have_voice and conn.client_listen_mode != "manual":
            usual = ASRProviderBase.preroll_ms + len(pcm_frame) // 32  # the pre-roll and the frame with the voice
            conn.asr_audio = speech_lead_in(tail_bytes(conn.asr_audio, self.preroll_ms), usual)
            lead_in = sum(map(len, conn.asr_audio)) // 32
            if lead_in > usual:
                logger.info(f"longer lead-in: {lead_in} ms (voice detected late, or loud background)")
        if self.isolated and (audio_have_voice or turn or (owner and owner.reply)):
            # Reserve whole seconds before opening the stream or crossing the
            # paid boundary. Avoid rewriting the file for every 60 ms frame.
            size = turn.audio_bytes + len(pcm_frame) if turn else sum(map(len, conn.asr_audio))
            paid = turn.reserved_bytes if turn else 0
            if size > paid:
                seconds = math.ceil((size - paid) / 32000)
                if not conn.scope.current() or not self.reserve_stream or not self.reserve_stream(seconds):
                    self.stop_ws_connection()
                    conn.reset_audio_states()
                    return
                paid += seconds * 32000
        if turn is None:
            # An OTA reply streams from its first frame: Azure finds the speech itself, so a quiet or
            # far "igen" that Silero misses is still heard.
            if not audio_have_voice and not (owner and owner.reply):
                return
            self._settle()
            self._turn = turn = _Turn(conn, started=now, owner=owner)
            turn.result.private = self.isolated
            turn.speaking = getattr(conn, "client_is_speaking", False) is True
            turn.aside = turn_repair.aside(conn)
            frames = conn.asr_audio  # includes the triggering frame exactly once
            if sdk is not None:
                try:
                    self._start(turn)
                except Exception as exc:
                    turn.result.fail(exc)
            turn.watchdog = asyncio.create_task(self._watch(turn))
        else:
            frames = (pcm_frame,)

        if self.isolated:
            turn.reserved_bytes = paid
        turn.audio_bytes += sum(map(len, frames))
        if audio_have_voice:
            turn.last_voice = now
            turn.voiced += len(pcm_frame) / 32000
            turn.speech_end = turn.audio_bytes / 32000
            # Silero latches this flag, even if speech resumes during a long wait.
            conn.client_voice_stop = False
        with turn.result.lock:
            failed = turn.result.failed
        if not failed:
            try:
                for frame in frames:
                    turn.stream.write(turn.normalize(frame))
            except Exception as exc:
                turn.result.fail(exc)
                failed = True
        if conn.client_listen_mode != "manual":
            if turn.audio_bytes >= self.max_turn * 32000:
                await self._finish(turn, "max_turn", 0)
            elif failed:
                await self._finish_blind(turn)

    async def _finish_blind(self, turn):
        """The stream has failed, so there are no words to judge: a careful wait, then REST reads the whole recording. True: the turn has ended."""
        wait_ms = max(self.waits["failed"], self._judge(turn, "")[0])
        if not turn.conn.client_voice_stop or time.monotonic() - turn.last_voice < wait_ms / 1000:
            return False
        await self._finish(turn, "failed", wait_ms)
        return True

    async def _watch(self, turn):
        if turn.ota_reply:
            await turn.result.ready.wait()
            if turn.result.first_final is not None and not consent.stale(turn.conn, turn.owner):
                await self._finish(turn, "final", 0)
            return
        while True:
            await asyncio.sleep(0.04)
            if self._turn is not turn or turn.finishing:
                return
            conn = turn.conn
            if conn.stop_event.is_set() or not conn.asr_audio:
                self.stop_ws_connection()
                return
            if conn.client_listen_mode == "manual":
                continue
            result = turn.result
            with result.lock:
                failed, text, covered, last_event = result.failed, result.text(), result.covered, result.last_event
                final = bool(result.finals) and not result.partial
                late = self._late(turn)
            if failed:
                if await self._finish_blind(turn):
                    return
                continue
            wait_ms, kind = self._judge(turn, text)
            if self.repair and (words := turn.words()):
                await turn_repair.heard(conn, words)
            if not turn.aside:
                self._watch_early(turn, text, final, kind)
            if self.by_words and final and not turn.aside and self._words_over(turn, text, last_event, wait_ms):
                turn.by_words = True
                await self._finish(turn, kind, wait_ms)
                return
            silence = time.monotonic() - turn.last_voice
            # fresh: the text reaches the end of speech, or Azure has gone quiet (no new partial for stable_ms
            # after the speech ended – the VAD hears noisy robot-mic tails longer than the words) and is not late
            now = time.monotonic()
            fresh = covered >= turn.speech_end - self.tolerance or not late and (
                now - last_event >= self.stable and now - turn.last_voice >= self.stable)
            if silence >= wait_ms / 1000 and (fresh or silence >= max(self.max_wait, wait_ms / 1000 + STALE_MARGIN)):
                await self._finish(turn, kind, wait_ms)
                return

    @staticmethod
    def _words_over(turn, text, last_event, wait_ms):
        """Among people who talk the voice never ends, but the words do: the text is final, and no new word has come for a while. Without his name only
        when the turn is long already."""
        if not any(ch.isalnum() for ch in text):
            return False
        named = thread_adapter.named(text)
        if not named and turn.audio_bytes < LONG_TURN * 32000:
            return False
        return time.monotonic() - last_event >= max(wait_ms / 1000, WORDS_OVER_NAMED if named else WORDS_OVER)

    @staticmethod
    def _late(turn):
        """Whether words are probably still on their way: the voice reaches clearly further than the text. Under the result's lock."""
        result = turn.result
        if result.partial:
            return turn.speech_end - result.covered > BEHIND_PARTIAL
        if result.finals:
            return turn.speech_end - result.covered > BEHIND_FINAL
        return result.status == "Empty" and turn.voiced >= WORDLESS

    def _watch_early(self, turn, text, final, kind):
        try:
            if turn.early is None:
                from core import early_start

                turn.early = early_start.Watch(on=early_start.switched_on(turn.conn))
            turn.early.tick(turn.conn, turn_repair.whole(turn.conn, _correct(text, self.corrections)), final, kind, turn.last_voice, time.monotonic())
        except Exception as exc:  # It must never end or block a turn.
            logger.warning(f"early start: not watched ({type(exc).__name__})")

    def _judge(self, turn, text):
        """(wait in ms, kind) for the text heard so far. Judged again only when the text or the game changes, not on every tick."""
        conn = turn.conn
        around = [getattr(conn, name, None) for name in ("active_riddle", "lesson", "story_active", "sentence_id")]
        if turn.judged and turn.judged[0] == text and all(a is b for a, b in zip(turn.judged[1], around)):
            return turn.judged[2]
        situation, settled = "talk", ""
        try:
            from core.kids import patience

            situation = patience.situation(conn)
            settled = patience.settled(conn, text)
            if not settled and text:
                from core import direct

                settled = "whole" if direct.whole(text) else ""
        except Exception as exc:  # It must never end or block a turn.
            logger.warning(f"turn_end: not judged ({type(exc).__name__})")
        if text and not turn.aside and (told := thread_adapter.heard(conn, text)) and situation in ("talk", "yes_no"):
            settled = told
        turn.situation = situation
        wait_ms, kind = turn_end_wait(text, situation, settled, self.names, self.waits)
        if self.adapt and kind in STRETCHED:
            wait_ms = max(wait_ms, min(MAX_STRETCHED_MS, round(wait_ms * self.patience)))
        turn.judged = (text, around, (wait_ms, kind))
        return turn.judged[2]

    def _learn(self, turn, text, cut):
        """A turn with words has ended. cut: it goes on with the one before, which was ended too early."""
        before, waits = self._last_judged, turn_repair.impatient(text)
        cut = cut and not waits
        if not waits:
            self._last_judged = (turn.situation, turn.kind, turn.last_voice)
        if waits:
            pass  # No turn of its own: neither a clean one nor a cut one.
        elif cut:
            self._clean, self.patience = 0, min(MAX_PATIENCE, self.patience * PATIENCE_STEP)
        elif (clean := self._clean + 1) >= CLEAN_TURNS:
            self._clean, self.patience = 0, max(1.0, self.patience / PATIENCE_STEP)
        else:
            self._clean = clean
        if self.isolated:
            return
        try:
            house = getattr(getattr(turn.conn, "scope", None), "household", None) or turn_stats.NO_HOUSEHOLD
            if before and cut:
                turn_stats.add(house, *before[:2], "cut", *(("joined",) if turn_repair.joining(turn.conn, text) else ()), pause=turn.started - before[2])
            elif before and waits and turn.started - before[2] < IMPATIENT_WITHIN:
                turn_stats.add(house, *before[:2], "slow")
            if not waits:
                turn_stats.add(house, turn.situation, turn.kind, "turns")
            if turn_stats.due():
                asyncio.get_running_loop().run_in_executor(None, _save_stats)
        except Exception as exc:  # Counting must never cost a turn.
            logger.warning(f"turn_end: not counted ({type(exc).__name__})")

    def _settle(self):
        """What the owner has set counts from the next turn on (core/turn_settings.py)."""
        settings = turn_settings.effective(self.params)
        self.waits, self.adapt, self.overhear = settings["waits"], settings["adapt"], settings["overhear"]
        self.repair = settings["repair"] and not self.overhear
        self.by_words = settings["words"] and not self.isolated

    async def _send_stop_request(self):
        if self._turn:
            await self._finish(self._turn, "stop", 0)

    @staticmethod
    def _close_input(turn):
        stream, turn.stream = turn.stream, None
        if stream is not None:
            try:
                stream.close()
            except Exception as exc:
                turn.result.fail(exc)

    def _release(self, turn):
        with turn.result.lock:
            if turn.result.sealed:
                return
            turn.result.sealed = True
        self._close_input(turn)
        if turn.recognizer is not None:
            asyncio.get_running_loop().run_in_executor(None, copy_context().run, _stop, turn.recognizer)
            turn.recognizer = None
        if turn.watchdog and turn.watchdog is not asyncio.current_task():
            turn.watchdog.cancel()

    async def _finish(self, turn, kind, wait_ms):
        if self._turn is not turn or turn.finishing:
            return
        turn.finishing = True
        turn.decision = time.monotonic()
        turn.kind, turn.wait_ms = kind, wait_ms
        turn.ahead = max(0.0, turn.speech_end - turn.result.covered)
        result = turn.result
        conn = turn.conn
        try:
            # Start inference at EOT without moving the provider's capture/reset.
            tracker = getattr(conn, "voice_tracker", None)
            if not turn.ota_reply and tracker is not None and voiceid.enabled(conn):
                tracker.prepare(conn.asr_audio)
            # Arm before closing, as close() itself can cause a final callback.
            with result.lock:
                waiting_for_final = (result.first_final is None if turn.ota_reply
                                     else result.status in ("Empty", "Partial"))
                result.waiting = not (result.failed or result.stopped) and waiting_for_final
            self._close_input(turn)
            if result.waiting:
                try:
                    wait = (max(0, turn.ota_reply.deadline - time.monotonic()) if turn.ota_reply
                            else self.final_wait)
                    await asyncio.wait_for(result.ready.wait(), wait)
                except asyncio.TimeoutError:
                    pass  # keep the latest partial
            self._release(turn)
            if self._closed or conn.stop_event.is_set() or self._turn is not turn or consent.stale(conn, turn.owner):
                return
            frames = conn.asr_audio.copy() if turn.ota_reply else voiceid.capture(conn, turn.decision)
            # Silero hears a voice up to 0.4 s late. A child who goes on just as the turn ends has begun the next word in this
            # audio: what came after the last voice stays as the lead-in of the next turn. A new listen/start clears it.
            since_voice = 0 if turn.ota_reply or getattr(conn, "client_listen_mode", None) == "manual" else turn.audio_bytes - round(turn.speech_end * 32000)
            rest = b"".join(conn.asr_audio)[-since_voice:] if since_voice > 0 else b""
            conn.reset_audio_states()
            if rest:
                conn.asr_audio.append(rest)
            if frames or turn.ota_reply:
                await self._deliver(turn, frames)
        finally:
            self._release(turn)
            if self._turn is turn:
                self._turn = None
            if turn.early is not None:
                turn.early.abandon()
            turn.delivered.set()

    def save_audio_to_file(self, pcm_data, session_id):
        # REST needs the path early for its normalized debug WAV. Reuse it in the base wrapper.
        if self._turn and self._turn.rest_path:
            return self._turn.rest_path
        return super().save_audio_to_file(pcm_data, session_id)

    async def _rest_recognize(self, turn, frames):
        """(reason, text, fixed, offset, gain) from the REST provider; never raises."""
        # REST speech_to_text merges empty Success and NoMatch. Keep the actual status.
        try:
            if self.isolated:
                if not turn.conn.scope.current():
                    return "Limit", "", "", 0, 0
                if sdk is not None and not self.reserve_stream(math.ceil(turn.audio_bytes / 32000)):
                    return "Limit", "", "", 0, 0
            if not turn.ota_reply and not self.delete_audio_file and not turn.rest_path:
                turn.rest_path = await asyncio.to_thread(self.save_audio_to_file, frames, turn.conn.session_id)
            reason, text, fixed, offset, _, gain = await asyncio.to_thread(
                self.rest._recognize, b"".join(frames), turn.rest_path
            )
            return reason, text, fixed, offset, gain
        except Exception as exc:
            logger.error(f"Azure ASR REST failed: {exc}")
            return "Error", "", "", 0, 0

    async def _deliver(self, turn, frames):
        # The legacy meter runs on delivery. Isolated streams paid before sending audio.
        conn, result = turn.conn, turn.result
        session_id = conn.session_id
        if consent.stale(conn, turn.owner):
            return
        if turn.ota_reply:
            if result.first_final is not None:
                text = result.first_final
            elif result.failed and frames:
                remaining = turn.ota_reply.deadline - time.monotonic()
                if remaining <= 0:
                    return
                try:
                    reason, text, _, _, _ = await asyncio.wait_for(self._rest_recognize(turn, frames), remaining)
                except asyncio.TimeoutError:
                    return
                text = text if reason == "Success" else None
            else:
                text = None
            if not consent.stale(conn, turn.owner):
                turn.raw_text = text or ""
                await self.handle_voice_stop(conn, consent.TurnFrames(frames, turn.owner))
            return
        clip = turn.audio_bytes / 32000
        if result.failed:
            reason, text, fixed, offset, gain = await self._rest_recognize(turn, frames)
            if self._closed or conn.stop_event.is_set() or conn.session_id != session_id or consent.stale(conn, turn.owner):
                return
            no_match = reason == "NoMatch"
            status = "REST"
        else:
            text = result.text()
            fixed = _correct(text, self.corrections)
            no_match = result.no_match
            status, offset, gain = result.status, result.offset, turn.gain

        now = time.monotonic()
        since_previous = turn.started - self._last_end
        # Words right behind words while the robot was still silent: the second half of a turn that was cut, and no echo.
        second_half = self._last_word_end == self._last_end and not turn.speaking and turn.voiced >= WORDLESS
        self._last_end = now
        has_words = any(ch.isalnum() for ch in fixed or "")
        if has_words and turn.early is not None:
            if line := turn.early.line(turn_repair.whole(conn, fixed), now):
                logger.info(line)
            from core import early_start

            early_start.ended(conn, turn.early)
        logger.info(
            f"Azure ASR stream {now - turn.last_voice:.2f}s gain={gain:+.1f}dB clip={clip:.1f}s "
            f"speech_from={offset or 0:.1f}s status={status if has_words else 'Empty'} "
            f"eot={turn.kind}/{turn.wait_ms}ms situation={turn.situation or '-'} "
            f"{'by words ' if turn.by_words else ''}silence={turn.decision - turn.last_voice:.2f}s ahead={turn.ahead:.1f}s: {text}"
        )
        if not has_words and turn_repair.aside(conn, turn):
            return  # Only a sound while the robot thinks: no second try, and no sign that it did not understand.
        if not has_words and not result.failed and clip >= self.retry_min_clip and (since_previous > self.echo_guard or second_half):
            # Azure streaming sometimes returns nothing for real speech (seen live: the user then asked "Nem
            # hallasz?"). One REST retry on the same audio; the echo guard keeps the robot's own voice / the tail of
            # the previous turn out (those come < 2 s after a turn).
            reason, text, fixed, offset, gain = await self._rest_recognize(turn, frames)
            if self._closed or conn.stop_event.is_set() or conn.session_id != session_id or consent.stale(conn, turn.owner):
                return
            no_match = no_match or reason == "NoMatch"
            has_words = any(ch.isalnum() for ch in fixed or "")
            logger.info(f"stream empty → REST retry: {text if has_words else '(' + str(reason) + ')'}")
        if not has_words:
            # Empty recognitions bypass the metered chat path but still belong in the archive.
            if getattr(frames, "tracker", None):
                pcm = b"".join(frames)
                await voiceid.finish(conn, voiceid.begin(conn, frames, pcm), pcm, accepted=False)
            if no_match and clip >= NOT_UNDERSTOOD_MIN_CLIP_S and since_previous > self.echo_guard:
                await self._send_not_understood(conn)
            return

        if self.repair and not consent.stale(conn, turn.owner):
            await turn_repair.heard(conn, fixed)  # The words may have come only now, from REST or when the stream was closed.
        # Use the start time, even if the words arrived only when we closed the stream.
        cut = turn.started - self._last_word_end < self.cutoff_window or turn_repair.goes_on(conn)
        self._learn(turn, fixed, cut)
        if cut:
            self.cutoffs += 1
            logger.info(f"turn_end: likely cut-off, {turn.started - self._last_word_end:.2f}s after the previous turn "
                        f"({self.cutoffs} on this connection)")
        if not (self.repair or self.overhear) or not turn_repair.impatient(fixed):  # "Hahó, ott vagy?" does not come between the two halves.
            self._last_word_end = now
        if turn.by_words:  # The voices go on at once: that is no sentence cut in two.
            self._last_word_end, self._last_judged = -math.inf, None
        marks = getattr(conn, "turn_t", None)
        if isinstance(marks, dict):
            marks.update(speech_end=turn.last_voice, eot=turn.decision, asr_final=now)
        if fixed != text:
            logger.info(f"Azure ASR corrected: {text!r} -> {fixed!r}")
        turn.raw_text, turn.fixed_text = text, fixed
        if not consent.stale(conn, turn.owner):
            if not turn_repair.expect(conn, fixed, turn):
                logger.info("no turn: the reply is on its way")
                return
            await self.handle_voice_stop(conn, frames)

    async def speech_to_text(self, opus_data, session_id, artifacts=None):
        turn = self._turn
        if not turn or not artifacts or not artifacts.pcm_bytes:
            return "", None
        if consent.recognizing_reply.get():
            return turn.raw_text, artifacts.file_path
        if phrase_learning is not None:
            # Learning can write to disk. Finish it before the dialogue receives this turn.
            await asyncio.to_thread(_record_phrase_learning, turn.conn, turn.fixed_text, turn.raw_text)
        return turn.fixed_text, artifacts.file_path

    @staticmethod
    async def _send_not_understood(conn):
        if not (getattr(conn, "features", None) or {}).get("emoji", True):
            return
        try:
            await conn.websocket.send(json.dumps({
                "type": "llm", "text": "", "emotion": "dont_understand", "session_id": conn.session_id,
            }))
        except Exception as exc:
            logger.warning(f"not-understood signal failed: {exc}")

    def discard_ota_audio(self):
        turn, self._turn = self._turn, None
        if turn:
            if turn.early is not None:
                turn.early.abandon()
            self._release(turn)
            with turn.result.lock:
                turn.result.finals.clear()
                turn.result.partial = ""
                turn.result.first_final = None
            turn.raw_text = turn.fixed_text = ""
            turn.result.ready.set()
            turn.delivered.set()

    def stop_ws_connection(self):
        turn = self._turn
        if not turn or turn.result.sealed:
            return
        self._release(turn)
        if turn.early is not None:
            turn.early.abandon()
        self._turn = None
        turn.result.ready.set()
        turn.delivered.set()

    async def close(self):
        self._closed = True
        self.stop_ws_connection()
        await asyncio.to_thread(_save_stats)
        try:
            self.rest.http.close()
        except Exception as exc:
            logger.warning(f"Azure ASR REST close failed: {exc}")
