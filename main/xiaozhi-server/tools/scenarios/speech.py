"""How well does the speech recogniser hear a list of sentences? Separate from the scenarios: it uses the paid Azure key.

  tools/scenarios/speech.sh                    make the recordings on this Mac, print the amount and the price, send nothing
  tools/scenarios/speech.sh --send             send them (needs AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in the environment)
  tools/scenarios/speech.sh --wavs FOLDER      real recordings instead: name.wav (16 kHz mono) with the sentence in name.txt

The recogniser, its phrase list and the corrections are the server's own (azure_stream.py). Turn-end detection is not
used: every recording is one whole sentence. The key is the live robot's, and its free tier allows one stream at a time.
"""
import argparse
import re
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import yaml

from . import HERE, ROOT

VOICE = "Tünde (Premium)"  # A macOS voice: free and local.
USD_PER_HOUR = 1.0  # Standard real-time recognition, North Europe, prices.azure.com on 2026-12-22.
FREE_HOURS = 5  # The free tier's monthly allowance.


def words(text):
    return re.sub(r"[^\w ]", "", text.lower()).split()


def synthetic(folder):
    def make(numbered):
        n, item = numbered
        item = item if isinstance(item, dict) else {"said": item}
        path = folder / f"{n:02}.wav"
        subprocess.run(["say", "-v", VOICE, "-o", path, "--data-format=LEI16@16000", item["said"]], check=True)
        return path, [item["said"], *item.get("or", [])]

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(make, enumerate(yaml.safe_load((HERE / "speech_phrases.yaml").read_text(encoding="utf-8")))))


def recorded(folder):
    return [(path, [path.with_suffix(".txt").read_text(encoding="utf-8").strip()]) for path in sorted(folder.glob("*.wav"))]


def seconds(path):
    with wave.open(str(path)) as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f"{path}: must be 16 kHz mono 16 bit")
        return wav.getnframes() / wav.getframerate()


def recogniser():
    """A function that sends one recording and returns (what was heard, problem)."""
    import azure.cognitiveservices.speech as sdk
    from loguru import logger
    # The server's own logger needs a full configuration, and this test has none.
    sys.modules["config.logger"] = SimpleNamespace(setup_logging=lambda: logger)
    logger.remove()
    from core.providers.asr.azure_stream import ASRProvider, _correct

    asr = ASRProvider({"language": "hu-HU", "output_dir": tempfile.gettempdir(), "phrases": ["Mikrobi"]}, True)
    phrases = asr._phrases_for_turn(SimpleNamespace())
    config = sdk.SpeechConfig(subscription=asr.rest.api_key, region=asr.rest.region)
    config.speech_recognition_language = asr.rest.language
    config.set_profanity(sdk.ProfanityOption.Raw)

    def hear(path):
        one = sdk.SpeechRecognizer(config, sdk.audio.AudioConfig(filename=str(path)))
        grammar = sdk.PhraseListGrammar.from_recognizer(one)
        for phrase in phrases:
            grammar.addPhrase(phrase)
        result = one.recognize_once()
        if result.reason == sdk.ResultReason.Canceled:
            return "", f"{result.cancellation_details.code}"
        return _correct(result.text, asr.corrections), None

    return hear


def main():
    parser = argparse.ArgumentParser(prog="speech.sh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--send", action="store_true", help="send the recordings to Azure (paid, ask the owner first)")
    parser.add_argument("--wavs", type=Path, help="folder with real recordings")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        items = recorded(args.wavs) if args.wavs else synthetic(Path(folder))
        total = sum(seconds(path) for path, _ in items)
        print(f"{len(items)} recordings, {total:.0f} s of sound: {total / 36 / FREE_HOURS:.1f}% of the monthly free allowance, "
              f"or {total / 3600 * USD_PER_HOUR:.3f} USD on the paid tier.")
        if not args.send:
            print("Nothing was sent. Add --send to run it.")
            return
        hear, right, started = recogniser(), 0, time.monotonic()
        for path, accepted in items:
            heard, problem = hear(path)
            if problem:
                raise SystemExit(f"Stopped at {accepted[0]!r}: {problem}")  # Do not go on using up a shared quota.
            ok = words(heard) in [words(text) for text in accepted]
            right += ok
            print(f"{'PASS' if ok else 'FAIL'}  {accepted[0]}" + ("" if ok else f"   heard: {heard or '(nothing)'}"))
        print(f"\n{right}/{len(items)} heard correctly in {time.monotonic() - started:.0f} s. Server: {ROOT}")


if __name__ == "__main__":
    main()
