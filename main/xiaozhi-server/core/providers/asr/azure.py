"""ai-robot: Azure Speech STT provider (short-audio REST, hu-HU).

Config (ASR section, type: azure):
  api_key:  optional, defaults to env AZURE_SPEECH_KEY
  region:   optional, defaults to env AZURE_SPEECH_REGION (e.g. northeurope)
  language: hu-HU
  output_dir: tmp/
  corrections: optional {heard: meant} map, added to DEFAULT_CORRECTIONS. Whole words, case-insensitive; fixes
               mishearings Azure makes again and again on the robot's mic (e.g. "gond újra" for "mondd újra").
               The short-audio REST API has no phrase list, and fast transcription (which has one) hears Hungarian
               worse ("Mond wira") with no gain from the list – measured 2026-12-19.

"Not understood" signal: when Azure hears sound it cannot turn into words (NoMatch, or Success with empty text) in a clip
of at least NOT_UNDERSTOOD_MIN_CLIP_S, the upstream turn ends silently. We then send
{"type":"llm","emotion":"dont_understand"} so the robot's eyes can show a "?" look. Older firmware maps the
unknown emotion as a no-op (keeps the face), so this is safe before the eyes firmware lands. Shorter clips are
usually VAD noise and stay silent.
"""
import asyncio
import io
import json
import os
import re
import time
import wave
from contextvars import ContextVar
from typing import List, Optional, Tuple

import numpy as np
import requests

from config.logger import setup_logging
from core.ota import consent
from core.providers.asr.base import ASRProviderBase
from core.providers.asr.dto.dto import InterfaceType
from core.utils import turn_timing

TAG = __name__
logger = setup_logging()

NOT_UNDERSTOOD_MIN_CLIP_S = 1.0


def _normalize(pcm_bytes: bytes, target_dbfs: float = -3.0, max_gain_db: float = 24.0) -> Tuple[bytes, float]:
    """The robot's mic is very quiet (peaks around -28 dBFS): boost to a target peak."""
    pcm = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
    if peak < 1:
        return pcm_bytes, 0.0
    gain_db = min(max_gain_db, target_dbfs - 20 * np.log10(peak / 32768.0))
    if gain_db <= 0.5:
        return pcm_bytes, 0.0
    out = np.clip(pcm * (10 ** (gain_db / 20)), -32768, 32767).astype(np.int16)
    return out.tobytes(), gain_db


def _wav(pcm_bytes: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm_bytes)
    return buf.getvalue()


DEFAULT_CORRECTIONS = {
    "gond újra": "mondd újra",
    "mond újra": "mondd újra",
}


def _build_corrections(extra) -> List[Tuple["re.Pattern", str]]:
    table = dict(DEFAULT_CORRECTIONS)
    table.update({str(k): str(v) for k, v in (extra or {}).items()})
    # longest first, so a longer phrase wins over a shorter one inside it
    return [(re.compile(r"(?<!\w)" + re.escape(k) + r"(?!\w)", re.IGNORECASE), v)
            for k, v in sorted(table.items(), key=lambda kv: -len(kv[0]))]


def _correct(text: str, rules) -> str:
    for rx, meant in rules:
        text = rx.sub(lambda m: meant[:1].upper() + meant[1:] if m.group(0)[:1].isupper() else meant, text)
    return text


class ASRProvider(ASRProviderBase):
    def __init__(self, config: dict, delete_audio_file: bool):
        super().__init__()
        self.interface_type = InterfaceType.NON_STREAM
        self.api_key = config.get("api_key") or os.environ.get("AZURE_SPEECH_KEY")
        self.region = config.get("region") or os.environ.get("AZURE_SPEECH_REGION", "northeurope")
        self.language = config.get("language") or "hu-HU"
        self.output_dir = config.get("output_dir", "tmp/")
        self.delete_audio_file = delete_audio_file
        self.url = (
            f"https://{self.region}.stt.speech.microsoft.com/speech/recognition/conversation/"
            f"cognitiveservices/v1?language={self.language}&format=simple&profanity=raw"
        )
        self.http = requests.Session()
        self.corrections = [] if config.get("isolated") else _build_corrections(config.get("corrections"))
        self._not_understood = set()
        self._turn_conn = ContextVar("azure_asr_conn", default=None)
        os.makedirs(self.output_dir, exist_ok=True)
        if not self.api_key:
            raise ValueError("Azure ASR: missing api_key / AZURE_SPEECH_KEY")

    def _recognize(self, pcm_bytes: bytes, file_path: Optional[str]):
        pcm, gain = _normalize(pcm_bytes)
        body = _wav(pcm)
        if file_path and gain:
            # keep the boosted copy next to the original for debugging (delete_audio: false)
            with open(file_path[:-4] + "_norm.wav", "wb") as f:
                f.write(body)
        t0 = time.time()
        resp = self.http.post(
            self.url,
            headers={
                "Ocp-Apim-Subscription-Key": self.api_key,
                "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000",
                "Accept": "application/json",
            },
            data=body,
            timeout=(3, 10),
        )
        took = time.time() - t0
        if resp.status_code != 200:
            raise Exception(f"HTTP {resp.status_code}: {resp.text[:200]}")
        result = resp.json()
        status = result.get("RecognitionStatus")
        text = result.get("DisplayText", "") if status == "Success" else ""
        fixed = _correct(text, self.corrections) if text else text
        off = (result.get("Offset") or 0) / 1e7
        return status, text, fixed, off, took, gain

    async def speech_to_text(
        self, opus_data: List[bytes], session_id: str, artifacts=None
    ) -> Tuple[Optional[str], Optional[str]]:
        if artifacts is None or not artifacts.pcm_bytes:
            return "", None
        try:
            status, text, fixed, off, took, gain = await asyncio.to_thread(
                self._recognize, artifacts.pcm_bytes, artifacts.file_path
            )
            conn = self._turn_conn.get()
            if conn is not None and (conn.stop_event.is_set() or conn.session_id != session_id):
                logger.bind(tag=TAG).info("Azure ASR result dropped (stale)")
                return "", None
            if consent.recognizing_reply.get():
                return text, artifacts.file_path
            if conn is not None and fixed:
                turn_timing.mark(conn, "asr_final")
            # clip = audio the server VAD collected for this turn (16 kHz s16); speech_from = where Azure heard the
            # first word (Offset, 100 ns ticks; its Duration is unreliable). A clip far longer than the spoken words
            # means the end-of-speech detection was late.
            clip = len(artifacts.pcm_bytes) / 32000
            logger.bind(tag=TAG).info(
                f"Azure ASR {took:.2f}s gain=+{gain:.1f}dB clip={clip:.1f}s speech_from={off:.1f}s "
                f"status={status}: {text}"
            )
            if fixed != text:
                logger.bind(tag=TAG).info(f"Azure ASR corrected: {text!r} -> {fixed!r}")
                text = fixed
            # NoMatch, or Success with no words (seen with mumbled/reversed speech) = heard something, understood
            # nothing. InitialSilenceTimeout (no speech at all) stays silent.
            no_words = not any(ch.isalnum() for ch in text)
            if status in ("NoMatch", "Success") and no_words and clip >= NOT_UNDERSTOOD_MIN_CLIP_S:
                self._not_understood.add(session_id)
            return text, artifacts.file_path
        except Exception as e:
            logger.bind(tag=TAG).error(f"Azure ASR failed: {e}")
            return "", None

    async def handle_voice_stop(self, conn, asr_audio_task: List[bytes]):
        # The provider instance is shared by connections: mark by session id, consume after the turn.
        session_id = conn.session_id
        owner = consent.turn_for(conn, asr_audio_task)
        self._not_understood.discard(session_id)
        # The base may run speech_to_text in a child task alongside voiceprint identification.
        token = self._turn_conn.set(conn)
        try:
            await super().handle_voice_stop(conn, asr_audio_task)
        finally:
            self._turn_conn.reset(token)
        if session_id not in self._not_understood:
            return
        self._not_understood.discard(session_id)
        if conn.stop_event.is_set() or conn.session_id != session_id or consent.stale(conn, owner):
            return
        if not (getattr(conn, "features", None) or {}).get("emoji", True):
            return
        try:
            await conn.websocket.send(json.dumps({
                "type": "llm", "text": "", "emotion": "dont_understand", "session_id": conn.session_id,
            }))
            logger.bind(tag=TAG).info("sent not-understood signal")
        except Exception as e:
            logger.bind(tag=TAG).warning(f"not-understood signal failed: {e}")
