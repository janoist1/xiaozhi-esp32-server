"""ai-robot: Azure Speech TTS provider (streaming).

Streams raw PCM from the Azure TTS REST endpoint straight into the Opus encoder, so playback of a segment
starts as soon as the first bytes arrive (~0.3-1 s) instead of after the whole clip is synthesized.

Config (TTS section, type: azure):
  api_key:  optional, defaults to env AZURE_SPEECH_KEY
  region:   optional, defaults to env AZURE_SPEECH_REGION (e.g. northeurope)
  voice:    hu-HU-NoemiNeural | hu-HU-TamasNeural, or a multilingual voice (e.g. de-DE-Mia:MAI-Voice-2.1-Flash)
  speak_lang: language a multilingual voice must speak (default hu-HU)
  language: Hungarian        (used by the prompt template's {{language}})
  rate:     prosody rate in percent, e.g. 0 / 10 / -10
  pitch:    prosody pitch in percent
  first_segment_min_chars: first segment may end at a comma only after this many chars (default 14)
  first_segment_force_chars: try a safe word break on the first segment (default 48, 0 disables)
  soft_segment_max_chars:  later segments may end at a comma once this long (default 50)
  robot_fx: optional robot-timbre effect on the PCM before Opus, e.g. {comb_ms: 8, comb_fb: 0.65, comb_mix: 0.7,
            gain: 1.5} (see robot_fx.py; installed as core/providers/tts/robot_fx.py)

Segmenting (overrides TTSProviderBase._get_segment_text): upstream cuts the first segment at the first comma
("Ó," / "Egyszer volt,") and every later one only at . ? ! ; : - so a short first clip is followed by a gap
while the LLM writes a long sentence. Here the first cut needs a minimum length and later segments may break
at a comma once they are long enough.

Emotion per sentence: the LLM may start any sentence with one emoji from the server's list (textUtils.EMOJI_MAP).
The segmenter remembers the first listed emoji of each segment, and when that segment's audio starts playing the
robot gets {"type": "llm", "emotion": ...} right before the matching "sentence_start" (send_tts_message is wrapped
once at import; the emotion travels via conn._robot_emotions keyed by the segment text). Upstream only sends one
emotion per reply, from the first LLM chunk; that one still goes out at the start.
"""
import io
import json
import os
import re
import time
import wave
from email.utils import parsedate_to_datetime
from xml.sax.saxutils import escape

import requests

from config.logger import setup_logging
from core.providers.tts.base import TTSProviderBase
from core.providers.tts.dto.dto import SentenceType
from core.utils import textUtils, turn_timing
from core.utils import foreign_speech
from core.utils import story_mode  # ai-robot: slower stories with pauses
from core.utils.private_speech import cause, clean
from core.utils.tts import MarkdownCleaner
import core.handle.sendAudioHandle as _send_audio_handle

try:
    from core.providers.tts.robot_fx import RobotFx
except ImportError:  # robot_fx.py not installed: effect off
    RobotFx = None

TAG = __name__
logger = setup_logging()

_AVOID_FIRST_END = {
    "a", "az", "egy", "és", "s", "meg", "hogy", "de", "mert", "vagy", "ha",
    "is", "nem", "már", "még", "csak", "the",
}


def _segment_emotion(raw):
    """First emoji of the server's emotion list in a raw LLM segment, or None."""
    return next((ch for ch in raw if ch in textUtils.EMOJI_MAP), None)


def _install_emotion_hook():
    original = _send_audio_handle.send_tts_message
    if getattr(original, "_robot_emotion_hook", False):
        return

    # Pass-through signature: the deployed upstream is (conn, state, text=None), newer ones add sentence_id.
    async def send_tts_message(conn, state, text=None, *args, **kwargs):
        if state == "sentence_start" and text:
            emotions = getattr(conn, "_robot_emotions", None)
            sentence_id = args[0] if args else kwargs.get("sentence_id")
            turn = sentence_id or getattr(conn, "sentence_id", None)
            key = (turn, text) if getattr(conn, "scope", None) else text
            emoji = emotions.pop(key, None) if emotions else None
            current = not conn.client_abort and (sentence_id is None or sentence_id == getattr(conn, "sentence_id", None))
            if emoji and current and (getattr(conn, "features", None) or {}).get("emoji", True):
                conn.thinking_look = False
                try:
                    await conn.websocket.send(json.dumps({
                        "type": "llm", "text": emoji, "emotion": textUtils.EMOJI_MAP[emoji],
                        "session_id": conn.session_id,
                    }))
                except Exception as e:
                    logger.bind(tag=TAG).warning(f"sentence emotion send failed: {e}")
        return await original(conn, state, text, *args, **kwargs)

    send_tts_message._robot_emotion_hook = True
    _send_audio_handle.send_tts_message = send_tts_message


_install_emotion_hook()

_RAW_FORMATS = {
    8000: "raw-8khz-16bit-mono-pcm",
    16000: "raw-16khz-16bit-mono-pcm",
    22050: "raw-22050hz-16bit-mono-pcm",
    24000: "raw-24khz-16bit-mono-pcm",
    44100: "raw-44100hz-16bit-mono-pcm",
    48000: "raw-48khz-16bit-mono-pcm",
}


class TTSProvider(TTSProviderBase):
    CONNECT_TIMEOUT = 3.0
    READ_TIMEOUT = 4.0  # max silence between chunks before we retry
    MAX_ATTEMPTS = 3
    LOG_NAME = "Azure TTS"  # multi.py (the per-device router) reuses this streaming worker
    private_speech = True

    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        self.api_key = config.get("api_key") or os.environ.get("AZURE_SPEECH_KEY")
        self.region = config.get("region") or os.environ.get("AZURE_SPEECH_REGION", "northeurope")
        self.voice = config.get("private_voice") or config.get("voice") or "hu-HU-NoemiNeural"
        self.voice_lang = "-".join(self.voice.split("-")[:2])
        self.xml_lang = config.get("speak_lang") or "hu-HU"
        self.rate = int(config.get("rate") or 0)
        self.pitch = int(config.get("pitch") or 0)
        self.audio_file_type = "wav"
        self.url = f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1"
        self.http = requests.Session()  # keep-alive: saves the TLS handshake on every segment
        self.first_min_chars = int(config.get("first_segment_min_chars") or 14)
        self.first_force_chars = int(config.get("first_segment_force_chars", 48))
        self.soft_max_chars = int(config.get("soft_segment_max_chars") or 50)
        self.robot_fx_cfg = config.get("robot_fx") if RobotFx else None
        if self.robot_fx_cfg:
            logger.bind(tag=TAG).info(f"Azure TTS robot_fx: {self.robot_fx_cfg}")
        if not self.api_key:
            raise ValueError("Azure TTS: missing api_key / AZURE_SPEECH_KEY")

    def _ssml(self, text, sentence_end=False):
        rate, pause_ms = self.rate, 0
        story = story_mode.tts_params(getattr(self, "conn", None))
        if story:
            rate += story["rate"]
            if sentence_end:
                pause_ms = story["pause_ms"]  # the child may say "állj" here (only pauses are heard)

        def toned(chunk):
            return f"<prosody rate='{rate:+d}%' pitch='{self.pitch:+d}%'>{escape(chunk)}</prosody>" if rate or self.pitch else escape(chunk)
        foreign = foreign_speech.of_turn(getattr(self, "conn", None), getattr(self, "current_sentence_id", None), text)
        if foreign and self.speaks_foreign():
            # Side by side, not nested: SSML allows no <lang> inside <prosody>.
            body = "".join(f"<lang xml:lang='{lang}'>{toned(chunk)}</lang>" for lang, chunk in foreign_speech.split(text, foreign, self.xml_lang))
            if pause_ms > 0:
                body += f"<break time='{pause_ms}ms'/>"
            return (f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{self.xml_lang}'>"
                    f"<voice name='{self.voice}'>{body}</voice></speak>")
        body = toned(text)
        if pause_ms > 0:
            body += f"<break time='{pause_ms}ms'/>"
        if self.voice_lang.lower() != self.xml_lang.lower():  # multilingual voice: make it speak our language
            body = f"<lang xml:lang='{self.xml_lang}'>{body}</lang>"
        return (
            f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{self.xml_lang}'>"
            f"<voice name='{self.voice}'>{body}</voice></speak>"
        )

    def speaks_foreign(self):
        return foreign_speech.multilingual(self.voice)

    def _post(self, text, sample_rate, sentence_end=False):
        return self.http.post(
            self.url,
            headers={
                "Ocp-Apim-Subscription-Key": self.api_key,
                "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": _RAW_FORMATS.get(sample_rate, "raw-24khz-16bit-mono-pcm"),
                "User-Agent": "ai-robot",
            },
            data=self._ssml(text, sentence_end).encode("utf-8"),
            stream=True,
            timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
        )

    def _fx_cfg(self, resp):
        """robot_fx for this response; multi.py takes it from the voice that really speaks."""
        return self.robot_fx_cfg

    _WEAK_PUNCT = ("，", ",", "、", "~")
    _END_TRAIL = ".!?…\"'”»)]"

    @staticmethod
    def _is_sentence_dot(text, i):
        """ASCII '.' as a sentence end (upstream only knows the Chinese '。').

        Needs to see the next char: '3.5', 'istvan.io' and the Hungarian ordinal '19. december' are not ends.
        After a digit it is an end only before whitespace + an uppercase letter ('... 19. Holnap')."""
        j = i + 1
        if j >= len(text):
            return False  # wait for the next token (the final flush handles a trailing dot)
        nxt = text[j]
        if text[i - 1:i].isdigit():
            if not nxt.isspace():
                return False
            rest = text[j:].lstrip()
            return bool(rest) and rest[0].isupper()
        return nxt.isspace() or nxt in "\"'”»)]"

    _HUNGARIAN_QUOTE = re.compile("„([^„”“\"]*)[”“\"]")
    _QUOTE_GOES_ON = re.compile(r"\s+[–—-](?:\s|$)")  # „Ki lakik itt?” – kérdezte.

    def _ends_segment(self, text, i, limit):
        """A cut may stand behind this character; limit is the least length for a weak one."""
        ch = text[i]
        if self._is_numeric_separator(text, i):
            return False
        return (ch in self.punctuations or ch == "…" or ch == "." and self._is_sentence_dot(text, i)
                or ch in self._WEAK_PUNCT and len(text[:i].strip()) >= limit)

    @classmethod
    def _paired_quotes(cls, text):
        """Same length. Upstream pairs “…” but closes „ only with the German “, so a Hungarian „…” stayed open for ever."""
        return cls._HUNGARIAN_QUOTE.sub("“\\1”", text).replace("„", "“")

    def _sentence_cut(self, text, pos, punctuations, limit):
        """The first safe cut from pos on that does not tear "– kérdezte" from its quote, -1 to wait for more text."""
        quotes = self._paired_quotes(text)
        while True:
            cut = self._quote_safe_cut(quotes, pos, punctuations)
            if cut == -1 or quotes[cut] not in "”“\"":
                return cut
            rest = quotes[cut + 1:]
            if not rest.strip():
                return -1  # The next word decides.
            if not self._QUOTE_GOES_ON.match(rest):
                return cut
            pos = next((i for i in range(cut + 1, len(quotes)) if self._ends_segment(quotes, i, limit)), -1)
            if pos == -1:
                return -1

    def _forced_first_cut(self, text):
        """Last safe word end before the possibly incomplete final token."""
        if self.first_force_chars <= 0 or len(text.strip()) < self.first_force_chars:
            return -1
        words = list(re.finditer(r"\S+", text))
        quote_text = self._paired_quotes(text)
        latest_end = len(text)
        for word in reversed(words[:-1]):
            if word.end() - words[0].start() < self.first_min_chars:
                break
            if word.end() > latest_end:
                continue
            last = textUtils.get_string_no_punctuation_or_emoji(word.group())
            last = last.strip(self._END_TRAIL + "„“«(").casefold()
            if not last or last[-1].isdigit() or last in _AVOID_FIRST_END:
                continue  # keep e.g. '19. december' and '3 500 forint' together
            cut = word.end() - 1
            if self._quote_safe_cut(quote_text, cut, ()) == cut:
                return cut
            # Quote balance cannot change until we back up past a quote.
            latest_end = max(quote_text.rfind(ch, 0, word.end()) for ch in self._QUOTE_CHARS)
        return -1

    def _get_segment_text(self):
        full_text = "".join(self.tts_text_buff)
        current_text = full_text[self.processed_chars :]
        strong = self.punctuations + ("…",)
        limit = self.first_min_chars if self.is_first_sentence else self.soft_max_chars
        cut = next((i for i in range(len(current_text)) if self._ends_segment(current_text, i, limit)), -1)
        if cut != -1:
            cut = self._sentence_cut(current_text, cut, strong + (".",) + self._WEAK_PUNCT, limit)
        if cut == -1 and self.is_first_sentence:
            cut = self._forced_first_cut(current_text)
        if cut == -1:
            return None
        while cut + 1 < len(current_text) and current_text[cut + 1] in self._END_TRAIL:
            cut += 1  # take '...', '?!' and closing quotes along
        raw = current_text[: cut + 1]
        self.processed_chars += len(raw)
        segment = textUtils.get_string_no_punctuation_or_emoji(raw)
        if story_mode.ends_sentence(raw):
            # ai-robot: the punctuation is stripped from the segment; remember where a sentence ends.
            ends = getattr(self, "_sentence_end_texts", None)
            if ends is None or len(ends) > 200:
                ends = self._sentence_end_texts = set()
            ends.add(segment)
        self.is_first_sentence = False
        emoji = _segment_emotion(raw)
        if emoji:
            self._segment_emoji = emoji  # consumed by to_tts_stream for this segment
        return segment

    def _clean(self, text):
        text = textUtils.check_emoji(MarkdownCleaner.clean_markdown(text))  # never speak an emoji
        if self._correct_words_pattern:
            text = self._correct_words_pattern.sub(lambda m: self.correct_words[m.group(0)], text)
        return text

    def _cancelled(self, sentence_id) -> bool:
        # A new reply can clear client_abort while the old request is still in flight.
        current = getattr(self.conn, "sentence_id", None)
        return bool(getattr(self.conn, "client_abort", False)) or (
            sentence_id is not None and current is not None and sentence_id != current
        )

    @staticmethod
    def _retry_delay(attempt, error, error_response):
        """Seconds before retrying, or None for a permanent failure."""
        backoff = 0.3 * attempt
        if error_response is None:
            transient = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)
            return backoff if isinstance(error, transient) else None
        status = error_response.status_code
        if status != 429:
            return backoff if 500 <= status < 600 else None

        header = error_response.headers.get("Retry-After")
        if not header:
            return backoff
        try:
            delay = float(header)
        except ValueError:
            try:
                delay = parsedate_to_datetime(header).timestamp() - time.time()
            except (ValueError, OverflowError, OSError):
                return backoff
        return delay if 0 <= delay <= 2 else backoff

    # Streaming path used for every LLM segment.
    def to_tts_stream(self, text, opus_handler=None) -> None:
        encoder = self.ensure_encoder()
        original_text = text
        text = self._clean(text)
        if not text.strip():
            return None  # an emoji-only segment keeps its emotion for the next one
        emoji, self._segment_emoji = getattr(self, "_segment_emoji", None), None
        if emoji and original_text:
            if getattr(self.conn, "_robot_emotions", None) is None or len(self.conn._robot_emotions) > 50:
                self.conn._robot_emotions = {}  # entries of aborted replies are never popped
            key = (getattr(self, "current_sentence_id", None), original_text) if getattr(self.conn, "scope", None) else original_text
            self.conn._robot_emotions[key] = emoji
        sentence_id = getattr(self, "current_sentence_id", None)
        shown = clean(sentence_id, original_text)
        ends = getattr(self, "_sentence_end_texts", None) or set()
        sentence_end = original_text in ends
        ends.discard(original_text)
        marks = getattr(self.conn, "turn_t", None)
        time_reply = False
        if sentence_id is not None and isinstance(marks, dict) and marks.get("sid") == sentence_id:
            state = getattr(self.conn, "_robot_filler", None)
            # A low first-segment threshold can split the filler at the comma after "Hmm".
            filler = isinstance(state, dict) and state.get("sid") == sentence_id and "filler_end" in state
            if filler and getattr(self, "processed_chars", state["filler_end"]) >= state["filler_end"]:
                state.pop("filler_end", None)
            time_reply = not filler
            forward = opus_handler

            def first_packet(packet):
                nonlocal opus_handler
                opus_handler = forward  # subsequent frames bypass timing
                name = "filler" if filler else "opus_first"
                if turn_timing.mark(self.conn, name, only_once=True, sid=sentence_id) and not filler:
                    turn_timing.report(self.conn, sid=sentence_id)
                return forward(packet)

            if forward is not None:
                opus_handler = first_packet
        rate = getattr(self.conn, "sample_rate", 24000)
        if rate not in _RAW_FORMATS:
            rate = 24000
        # 16-bit mono -> 2 bytes per sample; feed the encoder in 60 ms pieces
        chunk_bytes = int(rate * 0.06) * 2
        started = False

        def abort():
            logger.bind(tag=TAG).info(f"{self.LOG_NAME} aborted: {shown[:40]}")
            encoder.reset_state()  # discard buffered PCM without sending a padded final frame

        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            if self._cancelled(sentence_id):
                return abort()
            if time_reply and attempt == 1:
                turn_timing.mark(self.conn, "seg_first", only_once=True, sid=sentence_id)
            t0 = time.time()
            error_response = None
            try:
                with self._post(text, rate, sentence_end) as resp:
                    if self._cancelled(sentence_id):
                        return abort()
                    if resp.status_code != 200:
                        error_response = resp
                        raise requests.HTTPError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                    fx_cfg = self._fx_cfg(resp)
                    fx = RobotFx.from_config(fx_cfg, rate) if fx_cfg else None  # fresh state per segment
                    pending = b""
                    for chunk in resp.iter_content(chunk_size=chunk_bytes):
                        if self._cancelled(sentence_id):
                            return abort()
                        if not chunk:
                            continue
                        if not started:
                            if time_reply:
                                turn_timing.mark(self.conn, "pcm_first", only_once=True, sid=sentence_id)
                            started = True
                            logger.bind(tag=TAG).info(
                                f"{self.LOG_NAME} first audio {time.time() - t0:.2f}s (try {attempt}): {shown[:40]}"
                            )
                            self.tts_audio_queue.put((SentenceType.FIRST, None, original_text, sentence_id))
                        data = pending + chunk
                        cut = len(data) - (len(data) % 2)  # keep whole samples only
                        pending = data[cut:]
                        if cut:
                            out = fx.process(data[:cut]) if fx else data[:cut]
                            encoder.encode_pcm_to_opus_stream(out, end_of_stream=False, callback=opus_handler)
                    if self._cancelled(sentence_id):
                        return abort()
                    encoder.encode_pcm_to_opus_stream(b"", end_of_stream=True, callback=opus_handler)
                return None
            except Exception as e:
                if self._cancelled(sentence_id):
                    return abort()
                if started:
                    # Audio already went out: retrying would repeat words. Close the stream and move on.
                    self.conn.broken_speech = sentence_id  # No yes counts after it (spoken_history.finished).
                    logger.bind(tag=TAG).error(f"{self.LOG_NAME} broke mid-stream: {cause(sentence_id, e)}")
                    encoder.encode_pcm_to_opus_stream(b"", end_of_stream=True, callback=opus_handler)
                    return None
                delay = self._retry_delay(attempt, e, error_response)
                if delay is None:
                    logger.bind(tag=TAG).error(f"{self.LOG_NAME} failed: {cause(sentence_id, e)}")
                    return None
                logger.bind(tag=TAG).warning(f"{self.LOG_NAME} try {attempt} failed after {time.time() - t0:.2f}s: {cause(sentence_id, e)}")
            if attempt < self.MAX_ATTEMPTS:
                while delay > 0:
                    if self._cancelled(sentence_id):
                        return abort()
                    step = min(0.05, delay)
                    time.sleep(step)
                    delay -= step
        logger.bind(tag=TAG).error(f"{self.LOG_NAME} gave up: {shown}")
        return None

    # Non-streaming path (used by to_tts, e.g. for test playback / file output).
    async def text_to_speak(self, text, output_file):
        rate = 24000
        resp = self._post(text, rate)
        try:
            if resp.status_code != 200:
                raise Exception(f"Azure TTS HTTP {resp.status_code}: {resp.text[:200]}")
            pcm = resp.content
            if self.robot_fx_cfg:
                pcm = RobotFx.from_config(self.robot_fx_cfg, rate).process(pcm)
        finally:
            resp.close()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        audio = buf.getvalue()
        if output_file:
            os.makedirs(os.path.dirname(output_file), exist_ok=True)
            with open(output_file, "wb") as f:
                f.write(audio)
            return None
        return audio
