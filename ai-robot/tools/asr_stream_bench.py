"""Run inside the server directory with AZURE_SPEECH_KEY in the environment.

python asr_stream_bench.py stream a.wav b.wav --tail 2.5 --gap 3
python asr_stream_bench.py rest a.wav b.wav
"""
import argparse
import asyncio
import sys
import threading
import time
import uuid
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

# Also support running the script by absolute path from the server directory.
sys.path.insert(0, str(Path.cwd()))

FRAME_BYTES = 1920
VAD_CONFIG = {
    "model_dir": "models/snakers4_silero-vad",
    "threshold": 0.5,
    "threshold_low": 0.2,
    "min_silence_duration_ms": 700,
    "pre_gain_db": 12,
}


class Websocket:
    async def send(self, message):
        pass


class Connection:
    def __init__(self, vad, asr, logger):
        self.vad, self.asr, self.logger = vad, asr, logger
        self.client_listen_mode = "auto"
        self.session_id = uuid.uuid4().hex
        self.loop = asyncio.get_running_loop()
        self.stop_event = threading.Event()
        self.features = {}
        self.headers = {"device-id": "asr-bench"}
        self.websocket = Websocket()
        self.voiceprint_provider = None
        self.client_audio_buffer = bytearray()
        self.client_voice_window = deque(maxlen=5)
        self.asr_audio = []
        self.reset_audio_states()

    def reset_audio_states(self):
        self.client_audio_buffer.clear()
        self.client_voice_window.clear()
        self.client_have_voice = self.client_voice_stop = self.last_is_voice = False
        self.vad_last_voice_time = 0.0
        self.asr_audio.clear()


@dataclass
class Measurement:
    speech_end: float
    decision: float
    kind: str
    ready: float = None
    text: str = ""

    @property
    def latency(self):
        if self.ready is None or self.speech_end is None:
            return "-"
        return f"{(self.ready - self.speech_end) * 1000:.0f}"


def load_pcm(path, tail):
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise ValueError(f"{path}: expected 16 kHz mono s16 WAV")
        pcm = wav.readframes(wav.getnframes())
    pcm += bytes(2 * round(16000 * tail))
    return pcm + bytes(-len(pcm) % FRAME_BYTES)


async def run_file(path, tail, vad, provider, base, logger):
    pcm = load_pcm(path, tail)
    asr = provider({"language": "hu-HU", "output_dir": "tmp/"}, delete_audio_file=True)
    conn = Connection(vad, asr, logger)
    measurements = []
    original = asr.handle_voice_stop
    last_voice = None

    async def measure(conn, frames):
        # Stream has already drained its final by this point. REST decides
        # directly in base.receive_audio, immediately before this call.
        turn = getattr(asr, "_turn", None)
        if turn:
            kind = "rest-fallback" if turn.result.failed else turn.kind
            row = Measurement(last_voice, turn.decision, kind)
        else:
            row = Measurement(last_voice, time.monotonic(), "vad")
        measurements.append(row)
        await original(conn, frames)

    async def capture(conn, text, speaker=None):
        measurements[-1].ready = time.monotonic()
        measurements[-1].text = text

    asr.handle_voice_stop = measure
    try:
        # The report queue is also downstream of recognition, and isn't
        # initialized on a benchmark connection.
        with patch.object(base, "startToChat", capture), patch.object(base, "enqueue_asr_report", lambda *a: None):
            start = time.monotonic()
            for pos in range(0, len(pcm), FRAME_BYTES):
                await asyncio.sleep(max(0, start + (pos + FRAME_BYTES) / 32000 - time.monotonic()))
                frame = pcm[pos:pos + FRAME_BYTES]
                have_voice = vad.is_vad(conn, frame)
                if conn.vad_last_voice_time:
                    # Translate Silero's wall-clock milliseconds before reset clears them.
                    last_voice = time.monotonic() - (time.time() - conn.vad_last_voice_time / 1000)
                await asr.receive_audio(conn, frame, have_voice)

            # A short tail may end before the independent watchdog fires.
            turn = getattr(asr, "_turn", None)
            if turn and (turn.finishing or not turn.result.failed or conn.client_voice_stop):
                try:
                    await asyncio.wait_for(turn.delivered.wait(), timeout=16)
                except asyncio.TimeoutError:
                    print(f"{path}: timed out waiting for recognition")
    finally:
        conn.stop_event.set()
        await asr.close()
        vad.release_conn_resources(conn)

    def stamp(t):
        return "-" if t is None else f"{t - start:.3f}s"

    if not measurements:
        reason = "no-voice" if last_voice is None else "no-decision"
        measurements.append(Measurement(last_voice, None, reason))
    for row in measurements:
        print(f"{path}  speech_end={stamp(row.speech_end)}  decision={stamp(row.decision)}  "
              f"ready={stamp(row.ready)}  eot={row.kind}  text={row.text!r}", flush=True)
    return measurements


async def main(args):
    from config.logger import setup_logging
    from core.providers.asr import base
    from core.providers.vad.silero import VADProvider

    if args.provider == "stream":
        from core.providers.asr.azure_stream import ASRProvider
    else:
        from core.providers.asr.azure import ASRProvider

    vad = VADProvider(VAD_CONFIG)
    logger = setup_logging()
    rows = []
    for index, path in enumerate(args.files):
        if index:
            await asyncio.sleep(args.gap)
        results = await run_file(path, args.tail, vad, ASRProvider, base, logger)
        for row in results:
            label = "rest-fallback" if row.kind == "rest-fallback" else args.provider
            rows.append((path, label, row))

    print("\nfile\tprovider\tspeech_end→text_ms\ttext")
    for path, provider, row in rows:
        print(f"{path}\t{provider}\t{row.latency}\t{row.text}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("stream", "rest"))
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--tail", type=float, default=2.5, help="seconds of trailing silence")
    parser.add_argument("--gap", type=float, default=3, help="seconds between files")
    args = parser.parse_args()
    if args.tail < 0 or args.gap < 0:
        parser.error("--tail and --gap must be nonnegative")
    # the server's logger/config loader calls asyncio.run(): import before the bench loop starts
    import config.logger, core.providers.asr.base, core.providers.vad.silero  # noqa: F401
    import core.providers.asr.azure, core.providers.asr.azure_stream  # noqa: F401
    asyncio.run(main(args))
