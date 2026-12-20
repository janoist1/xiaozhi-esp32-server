"""Opt-in real inference on locally provided speaker folders."""
import os
from pathlib import Path

import numpy as np
import pytest

from core.voiceid.decide import decide, unit
from core.voiceid.engine import Engine

ROOT = Path(os.getenv("VOICEPRINT_E2E_DIR", ""))
MODEL = Path(os.getenv("VOICEPRINT_MODEL", ""))


@pytest.mark.skipif(not os.getenv("VOICEPRINT_E2E_DIR") or not ROOT.is_dir() or not MODEL.is_file(),
                    reason="Set VOICEPRINT_E2E_DIR and VOICEPRINT_MODEL")
def test_real_speaker_accuracy():
    import soundfile as sf
    from scipy.signal import resample_poly

    engine = Engine({"model_path": MODEL, "model_url": ""})
    loading = engine.start(lambda model: None)
    profiles, queries = {}, []
    try:
        loading.result()
        assert engine.extractor is not None
        for folder in sorted(ROOT.iterdir()):
            if not folder.is_dir():
                continue
            files = sorted(folder.glob("*.wav"), key=lambda p: (len(p.stem), p.stem))
            if not files:
                continue
            assert len(files) >= 3
            vectors = []
            for path in files:
                audio, rate = sf.read(path, dtype="float32", always_2d=True)
                mono = audio.mean(axis=1)
                if rate != 16000:
                    mono = resample_poly(mono, 16000, rate)
                pcm = (np.clip(mono, -1, 1)*32767).astype("<i2").tobytes()
                vector, _ = engine.submit(pcm).result()
                assert vector is not None
                if len(vectors) < 3:
                    vectors.append(vector)
                else:
                    queries.append((folder.name, vector, len(pcm)/32000))
            profiles[folder.name] = unit(np.mean(vectors, axis=0))
    finally:
        engine.pool.shutdown()
    assert queries and len(profiles) >= 2
    correct = wrong_sure = 0
    for target, vector, speech in queries:
        d = decide(vector, profiles, speech, {})
        correct += d.name == target
        wrong_sure += d.level == "sure" and d.name != target
    accuracy = correct / len(queries)
    print(f"Accuracy {accuracy:.1%} ({len(queries)} turns), wrong sure {wrong_sure}")
    assert accuracy >= .9 and not wrong_sure
