import asyncio
import os
import uuid
import edge_tts
from datetime import datetime
from core.providers.tts.base import TTSProviderBase
from config.logger import setup_logging

TAG = __name__
logger = setup_logging()


class TTSProvider(TTSProviderBase):
    TTS_PARAM_CONFIG = [
        ("ttsVolume", "volume", 0, 100, 50, int),
        ("ttsRate", "speech_rate", -100, 100, 0, int),
        ("ttsPitch", "pitch_rate", -100, 100, 0, int),
    ]

    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        if config.get("private_voice"):
            self.voice = config.get("private_voice")
        else:
            self.voice = config.get("voice")
        self.audio_file_type = config.get("format", "mp3")

        volume = config.get("volume", "50")
        self.volume = int(volume) if volume else 50

        speech_rate = config.get("rate", "0")
        self.speech_rate = int(speech_rate) if speech_rate else 0

        pitch_rate = config.get("pitch", "0")
        self.pitch_rate = int(pitch_rate) if pitch_rate else 0

        # 应用百分比调整
        self._apply_percentage_params(config)

        self.edge_rate = f"{self.speech_rate:+}%"
        self.edge_volume = f"{self.volume:+}%"
        self.edge_pitch = f"{self.pitch_rate:+}Hz"

    def generate_filename(self, extension=".mp3"):
        return os.path.join(
            self.output_file,
            f"tts-{datetime.now().date()}@{uuid.uuid4().hex}{extension}",
        )

    # ---- ai-robot patch -------------------------------------------------------------------------------
    # The free Edge endpoint occasionally stalls for many seconds. To avoid audible gaps we hedge:
    # start one request; if it has produced no audio after HEDGE_AFTER seconds, start a second one and use
    # whichever finishes first. Each attempt is capped at ATTEMPT_TIMEOUT.
    HEDGE_AFTER = 1.2
    ATTEMPT_TIMEOUT = 6.0
    # Long sentences are also cut at commas (once they are this long) so the next chunk is ready in time.
    COMMA_SPLIT_MIN_CHARS = 45

    async def _attempt(self, text, first_audio: asyncio.Event) -> bytes:
        communicate = edge_tts.Communicate(
            text, voice=self.voice, rate=self.edge_rate, volume=self.edge_volume, pitch=self.edge_pitch,
        )
        buf = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
                first_audio.set()
        if not buf:
            raise Exception("Edge TTS returned no audio")
        return bytes(buf)

    async def _hedged(self, text) -> bytes:
        tasks = []
        first = asyncio.Event()

        def launch():
            tasks.append(asyncio.ensure_future(asyncio.wait_for(self._attempt(text, first), self.ATTEMPT_TIMEOUT)))

        launch()
        try:
            await asyncio.wait_for(first.wait(), self.HEDGE_AFTER)
        except asyncio.TimeoutError:
            logger.bind(tag=TAG).warning(f"Edge TTS slow (> {self.HEDGE_AFTER}s), hedging: {text[:30]}")
            launch()
        try:
            pending = set(tasks)
            last_err = None
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception() is None:
                        return t.result()
                    last_err = t.exception()
                if not pending and len(tasks) < 2:
                    launch()
                    pending = {tasks[-1]}
            raise Exception(f"Edge TTS failed: {last_err}")
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def text_to_speak(self, text, output_file):
        try:
            audio = await self._hedged(text)
        except Exception as e:
            raise Exception(f"Edge TTS请求失败: {e}")
        if output_file:
            os.makedirs(os.path.dirname(output_file), exist_ok=True)
            with open(output_file, "wb") as f:
                f.write(audio)
            return None
        return audio

    def _get_segment_text(self):
        seg = super()._get_segment_text()
        if seg is not None or self.is_first_sentence:
            return seg
        full_text = "".join(self.tts_text_buff)
        current = full_text[self.processed_chars:]
        for i, ch in enumerate(current):
            if ch in ",，" and i >= self.COMMA_SPLIT_MIN_CHARS and not self._is_numeric_separator(current, i):
                raw = current[: i + 1]
                self.processed_chars += len(raw)
                from core.utils import textUtils
                return textUtils.get_string_no_punctuation_or_emoji(raw)
        return None
