"""Per-turn VAD selection and speculative inference. Only futures cross threads."""
import asyncio
import time
from collections import deque

import numpy as np


def trim(pcm):
    # 20 ms RMS windows. Keep one window on either side of the audible region.
    data = np.frombuffer(pcm, "<i2")
    n = len(data) // 320
    if not n:
        return b""
    blocks = data[:n * 320].astype(np.float32).reshape(n, 320)
    rms = np.sqrt(np.mean(blocks ** 2, axis=1))
    # Relative to the noise floor, not to the peak: one loud click (robot mic, seen live at 0 dBFS) must not
    # push the threshold above the speech and cut it away.
    found = np.flatnonzero(rms >= max(10, min(rms.max() * .08, np.quantile(rms, .2) * 3)))
    if not len(found):
        return b""
    return pcm[max(0, int(found[0]) - 1) * 640:(int(found[-1]) + 2) * 640]


class VoiceTracker:
    def __init__(self, engine, options):
        self.engine = engine
        self.options = options
        self.before = deque(maxlen=options.get("hangover_frames", 2))
        self.after = 0
        self.speaking = False
        self.chunks = deque()
        self.buffered = 0
        self.limit = int(options.get("max_audio_s", 10) * 32000)
        self.length = 0
        self.jobs = []
        self.eot = None
        self.manual = self.prepared = False

    def _append(self, pcm):
        self.chunks.append(pcm)
        self.buffered += len(pcm)
        while self.chunks and self.buffered - len(self.chunks[0]) >= self.limit:
            self.buffered -= len(self.chunks.popleft())

    def feed(self, pcm, voice):
        if voice:
            for frame in self.before:
                self._append(frame)
            self.before.clear()
            self.after = self.before.maxlen
            self._append(pcm)
            self.length += len(pcm)
        elif self.after:
            self.after -= 1
            self._append(pcm)
        else:
            self.before.append(pcm)
        if self.speaking and not voice and self.speech_s >= self.options.get("min_speech_s", 1):
            self._submit(b"".join(self.chunks))
        self.speaking = voice

    @property
    def speech_s(self):
        return self.length / 32000

    def _submit(self, pcm):
        if not pcm:
            return
        if self.jobs:
            self.jobs[-1][1].cancel()  # only cancels queued jobs, keep running/finished results
        future = self.engine.submit(pcm)
        if future is not None:
            self.jobs.append((self.length, future))

    def prepare(self, frames):
        if self.prepared:
            return
        self.prepared = True
        if self.jobs and self.length == self.jobs[-1][0]:
            return
        if self.manual:
            # Select audible 20 ms windows, excluding internal pauses as well as both ends.
            data = np.frombuffer(b"".join(frames), "<i2")
            blocks = data[:len(data) // 320 * 320].reshape(-1, 320)
            rms = np.sqrt(np.mean(blocks.astype(np.float32) ** 2, axis=1))
            pcm = blocks[rms >= max(10, rms.max(initial=0) * .08)].tobytes()
            self.length = len(pcm)
        else:
            pcm = b"".join(self.chunks)
            if self.speech_s < self.options.get("min_speech_s", 1):
                fallback = trim(b"".join(frames))
                if len(fallback) > len(pcm):
                    pcm = fallback
                    self.length = len(pcm)
        self._submit(pcm)

    async def finish(self, full_pcm):
        start = time.monotonic()
        eot = start if self.eot is None else self.eot
        deadline = eot + self.options.get("wait_budget_ms", 150) / 1000
        self.prepare([full_pcm])
        # Never hold the previous push-to-talk delivery open for inference.
        # A second manual stop could otherwise target that finishing recording.
        if self.jobs and not self.manual:
            latest = self.jobs[-1][1]
            remaining = deadline - time.monotonic()
            if not latest.done() and remaining > 0:
                await asyncio.wait([asyncio.wrap_future(latest)], timeout=remaining)
        wait_ms = round((time.monotonic() - start) * 1000, 1)
        for size, job in reversed(self.jobs):
            if size < self.length * self.options.get("min_coverage", .70):
                break
            if job.done() and not job.cancelled():
                emb, finished = job.result()
                if emb is not None:
                    return emb, wait_ms, finished <= eot
        return None, wait_ms, False
