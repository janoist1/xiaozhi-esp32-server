"""Isolated Azure SDK owner for one public turn. Only anonymous pipes cross the boundary."""

import json
import sys
import threading
from collections import deque

from core.demo.config import ROOT
from core.demo.turns import TurnEnd

FINAL_WAIT_S = 0.4


class _Detector:
    """One local Silero state per utterance. No model downloads."""

    def __init__(self):
        import numpy as np
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.log_severity_level = 4
        self.model = ort.InferenceSession(str(ROOT / "models/snakers4_silero-vad/src/silero_vad/data/silero_vad.onnx"),
                                          sess_options=options, providers=["CPUExecutionProvider"])
        self.np = np
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)
        self.buffer = bytearray()
        self.window = deque(maxlen=5)
        self.active = False

    def voice(self, pcm):
        # core/providers/vad/silero.py: hysteresis and three of five 32 ms windows.
        np = self.np
        self.buffer.extend(pcm)
        while len(self.buffer) >= 1024:
            chunk = np.frombuffer(self.buffer[:1024], dtype="<i2").astype(np.float32) / 32768
            del self.buffer[:1024]
            audio = np.concatenate((self.context, chunk.reshape(1, -1)), axis=1)
            out, self.state = self.model.run(None, {"input": audio, "state": self.state,
                                                    "sr": np.array(16000, dtype=np.int64)})
            self.context = audio[:, -64:]
            probability = out.item()
            if probability >= 0.5:
                self.active = True
            elif probability <= 0.2:
                self.active = False
            self.window.append(self.active)
        return sum(self.window) >= 3


class SpeechTurn:
    def __init__(self, notify):
        self.notify = notify
        self.heard = threading.Event()
        self.stopped = threading.Event()
        self.aborted = threading.Event()

    def _heard(self):
        if not self.heard.is_set():
            self.heard.set()
            self.notify("heard")

    def run(self, sdk, key, region, auto, frames, endpoint=None):
        detector = _Detector() if auto else None
        timing = TurnEnd() if detector else None
        destination = {"endpoint": endpoint} if endpoint else {"region": region}
        cfg = sdk.SpeechConfig(subscription=key, **destination)
        cfg.speech_recognition_language = "hu-HU"
        if timing:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, "600")
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        stream = sdk.audio.PushAudioInputStream(fmt)
        lock = threading.Lock()
        parts, partial, finishing = [], "", False

        def update(event, final):
            nonlocal partial
            with lock:
                if self.stopped.is_set():
                    return
                result = event.result
                text = (result.text or "").strip()
                if final:
                    if result.reason == sdk.ResultReason.RecognizedSpeech and text:
                        parts.append(text)
                    else:
                        text = ""
                    partial = ""
                    if finishing and timing:
                        self.stopped.set()
                else:
                    partial = text
                if timing and text:
                    self._heard()
                    # Azure offsets and durations are in 100 ns ticks.
                    covered = ((result.offset or 0) + (result.duration or 0)) // 10000
                    timing.update(" ".join(parts + [partial]).strip(), covered)

        def canceled(event):
            if event.reason == sdk.CancellationReason.EndOfStream:
                self.stopped.set()
            else:
                self.aborted.set()
                self.stopped.set()

        rec = None
        try:
            rec = sdk.SpeechRecognizer(cfg, audio_config=sdk.audio.AudioConfig(stream=stream))
            if timing:
                rec.recognizing.connect(lambda e: update(e, False))
            rec.recognized.connect(lambda e: update(e, True))
            rec.canceled.connect(canceled)
            rec.session_stopped.connect(lambda _: self.stopped.set())
            start = rec.start_continuous_recognition_async()
            for frame in frames:
                if self.aborted.is_set():
                    raise RuntimeError
                if detector:
                    voice = detector.voice(frame)
                    if voice:
                        self._heard()
                    with lock:
                        ended = timing.advance(len(frame) // 32, voice)
                    if ended:
                        self.notify("stop")
                        detector = None
                stream.write(frame)
            with lock:
                finishing = True
                wait_final = not parts or bool(partial)
            stream.close()
            stream = None
            start.get()
            # Like azure_stream.py:_finish, keep the latest partial if the
            # final never arrives. Manual turns still wait for end of stream.
            if timing:
                if wait_final:
                    self.stopped.wait(FINAL_WAIT_S)
            elif not self.stopped.wait(3):
                raise RuntimeError
            with lock:
                self.stopped.set()
                if self.aborted.is_set():
                    raise RuntimeError
                return " ".join(parts + [partial]).strip()
        finally:
            if stream is not None:
                stream.close()
            with lock:
                self.stopped.set()
                parts.clear()
                partial = ""
            if rec is not None:
                rec.stop_continuous_recognition_async().get()


def _frames(pipe):
    while size := pipe.read(2):
        length = int.from_bytes(size, "big")
        if len(size) != 2 or length not in (640, 1280, 1920):
            raise ValueError
        frame = pipe.read(length)
        if len(frame) != length:
            raise ValueError
        yield frame


def main():
    import azure.cognitiveservices.speech as sdk

    sys.stdout.buffer.write(b"ready\n")
    sys.stdout.buffer.flush()
    pipe = sys.stdin.buffer
    key, region, auto, endpoint = json.loads(pipe.readline(8192))

    def notify(event, text=""):
        sys.stdout.buffer.write(json.dumps([event, text]).encode("ascii") + b"\n")
        sys.stdout.buffer.flush()

    result = SpeechTurn(notify).run(sdk, key, region, auto, _frames(pipe), endpoint)
    notify("result", result)


if __name__ == "__main__":
    main()
