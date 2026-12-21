"""Blind A/B sample set + latency table for every configured TTS engine/voice.

Runs the server's own engines (core/providers/tts/engines.py) on the same 10 Hungarian sentences and writes
  <out>/<letter>/<nn>.wav   one folder per voice, named A, B, C... in a shuffled order (blind)
  <out>/KEY.md              which letter is which voice (do not open before listening)
  <out>/results.json        time to first audio and total time per sentence, characters
Keys come from the environment (AZURE_SPEECH_KEY, GOOGLE_TTS_API_KEY, ...), never from this file.

In the server image (from main/xiaozhi-server):
  docker run --rm --env-file server/data/azure.env -v "$PWD":/t -w /t -v <data>:/t/data -v <out>:/out \
    --entrypoint python ai-robot-server:dev /tools/tts_samples.py --engines /tools/engines.yaml --out /out
"""
import argparse
import json
import random
import sys
import time
import wave

import yaml

SENTENCES = [
    "Szia! Mikrobi vagyok, miben segíthetek ma?",
    "A 12-es busz 3 perc múlva indul a Wesselényi utcától, utána 14:25-kor jön a következő.",
    "Ma 2026. december 21. van, hétfő.",
    "Kint -3,5 °C van, délutánra 2 fokra melegszik.",
    "A 4-es és a 6-os villamos 22:47-kor indul utoljára a Blaha Lujza térről.",
    "Egyszer volt, hol nem volt, élt egyszer egy kicsi sárkány, aki nagyon félt a sötétben.",
    "Hűha, ez nagyon érdekes kérdés! Szerinted miért kék az ég?",
    "Ne haragudj, most nem értem el a szervert. Próbáld meg újra egy kicsit később!",
    "A bolt 8:00-tól 20:30-ig van nyitva, a jegy ára 1 500 forint.",
    "Jó éjszakát, Panni! Holnap reggel 7-kor találkozunk.",
]
RATE = 24000


def _fold(text):
    import re
    import unicodedata
    text = unicodedata.normalize("NFC", text.casefold())
    return re.sub(r"[^0-9a-záéíóöőúüű]+", " ", text).split()


def _edit_distance(a, b):
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def asr_cer(pcm, reference):
    """Character error rate of Azure STT's transcript (numbers folded to words) against the reference."""
    import os
    import numpy as np
    import requests
    import soxr
    from core.utils import hu_normalize

    key, region = os.environ.get("AZURE_SPEECH_KEY"), os.environ.get("AZURE_SPEECH_REGION", "northeurope")
    if not key:
        return None
    audio = soxr.resample(np.frombuffer(pcm, dtype=np.int16), RATE, 16000).astype(np.int16).tobytes()
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(audio)
    resp = requests.post(
        f"https://{region}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1",
        params={"language": "hu-HU", "format": "simple"}, data=buf.getvalue(), timeout=20,
        headers={"Ocp-Apim-Subscription-Key": key, "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000"})
    if resp.status_code != 200:
        return None
    heard = " ".join(_fold(hu_normalize.normalize(resp.json().get("DisplayText", ""))))
    ref = " ".join(_fold(reference))
    return round(_edit_distance(heard, ref) / max(1, len(ref)), 3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engines", required=True, help="YAML: {name: engine config} (no secrets)")
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", nargs="*", help="engine names to run")
    parser.add_argument("--seed", type=int, default=20261221)
    parser.add_argument("--asr", action="store_true",
                        help="intelligibility proxy: Azure STT (hu-HU) on every clip, character error rate vs the text")
    args = parser.parse_args()

    import os
    sys.path.insert(0, os.getcwd())  # run from main/xiaozhi-server
    from core.providers.tts import engines as E
    from core.utils import hu_normalize

    with open(args.engines, encoding="utf-8") as f:
        configs = yaml.safe_load(f)
    voices = []
    for name, cfg in configs.items():
        if args.only and name not in args.only:
            continue
        engine = E.create(name, cfg)
        ok, reason = engine.available()
        if not ok:
            print(f"skip {name}: {reason}", file=sys.stderr)
            continue
        for voice in engine.voices or [{"id": engine.default_voice(), "name": name}]:
            voices.append((engine, voice))
    random.Random(args.seed).shuffle(voices)

    import os
    os.makedirs(args.out, exist_ok=True)
    results, key = [], ["# Key (open only after listening)", "", "| folder | engine | voice | license |", "|---|---|---|---|"]
    for index, (engine, voice) in enumerate(voices):
        letter = chr(ord("A") + index)
        folder = os.path.join(args.out, letter)
        os.makedirs(folder, exist_ok=True)
        key.append(f"| {letter} | {engine.name} ({engine.kind}) | {voice['name']} (`{voice['id']}`) | {engine.license} |")
        if hasattr(engine, "warm_up"):
            engine.warm_up()
        for n, sentence in enumerate(SENTENCES, 1):
            text = hu_normalize.normalize(sentence) if engine.normalize else sentence
            t0 = time.monotonic()
            first, pcm, error = None, b"", None
            try:
                for chunk in engine.stream(text, voice["id"], {}, RATE):
                    if first is None:
                        first = time.monotonic() - t0
                    pcm += chunk
            except Exception as e:  # keep going: one bad voice must not stop the set
                error = f"{type(e).__name__}: {e}"
            total = time.monotonic() - t0
            if pcm:
                with wave.open(os.path.join(folder, f"{n:02d}.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(pcm)
            cer = asr_cer(pcm, hu_normalize.normalize(sentence)) if args.asr and pcm else None
            results.append({"folder": letter, "cer": cer, "engine": engine.name, "voice": voice["id"], "sentence": n,
                            "chars": len(text), "first_audio_s": round(first, 3) if first is not None else None,
                            "total_s": round(total, 3), "audio_s": round(len(pcm) / 2 / RATE, 2), "error": error})
            print(f"{letter} {engine.name}/{voice['id']} #{n}: first={first} total={total:.2f}s {error or ''}",
                  file=sys.stderr)
    with open(os.path.join(args.out, "KEY.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(key) + "\n")
    with open(os.path.join(args.out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
