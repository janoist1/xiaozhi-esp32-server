"""One extractor per server, owned by a dedicated single worker."""
import hashlib
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

import numpy as np

from .decide import unit

FILE = "wespeaker_en_voxceleb_CAM++_LM.onnx"
URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + FILE
SHA256 = "0be5daa2973ccf935ff75016ac908e78a2b8bba6b0d92a4d51474a6f4e767704"
log = logging.getLogger(__name__)


def download(path, url, expected):
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            with urlopen(url, timeout=30) as response:
                while chunk := response.read(256 * 1024):
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("Model checksum mismatch")
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


class Engine:
    def __init__(self, options):
        self.options = options
        self.path = Path(options.get("model_path", "data/voiceprint/models/" + FILE))
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="voiceid")
        self.extractor = None

    def start(self, loaded):
        log.info("voiceid: inactive until model is ready")
        return self.pool.submit(self._load, loaded)

    def _load(self, loaded):
        try:
            import sherpa_onnx

            url = self.options.get("model_url", URL)
            if not self.path.is_file():
                if not url:
                    raise FileNotFoundError(self.path)
                download(self.path, url, self.options.get("model_sha256", SHA256))
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(self.path), num_threads=self.options.get("num_threads", 2), provider="cpu")
            extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            loaded(f"{self.path.name}:{extractor.dim}")
            self.extractor = extractor
            log.info("voiceid: ready (%s, %d)", self.path.name, extractor.dim)
        except Exception as exc:
            log.warning("voiceid: model unavailable (%s)", type(exc).__name__)

    def submit(self, pcm):
        if self.extractor is not None:
            return self.pool.submit(self._compute, pcm)

    def _compute(self, pcm):
        try:
            stream = self.extractor.create_stream()
            limit = int(self.options.get("max_audio_s", 10) * 16000)
            samples = np.frombuffer(pcm, "<i2")[-limit:].astype(np.float32) / 32768
            stream.accept_waveform(16000, samples)
            stream.input_finished()
            if hasattr(self.extractor, "is_ready") and not self.extractor.is_ready(stream):
                return None, time.monotonic()
            return unit(self.extractor.compute(stream)), time.monotonic()
        except Exception as exc:
            log.warning("voiceid: extraction failed (%s)", type(exc).__name__)
            return None, time.monotonic()
