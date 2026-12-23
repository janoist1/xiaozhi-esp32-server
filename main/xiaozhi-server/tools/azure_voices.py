"""List the Azure voices that speak Hungarian in the server's own region: name, gender, type and status.

Run from main/xiaozhi-server: python tools/azure_voices.py
In the add-on, whose key is in a file that only the server process reads (nothing of it is printed):
docker exec CONTAINER sh -c 'set -a; . /config/azure.env; set +a; exec python tools/azure_voices.py'
The key and the region come from the selected TTS entry or the environment, as for the robot. Neither they nor any other
setting is printed, and a failure shows only the exception type.
"""
import asyncio
import contextlib
import os
import sys

import requests

LANG = "hu-HU"


def azure_engine(config):
    from core.providers.tts import engines

    name = config["selected_module"]["TTS"]
    section = config["TTS"][name]
    entries = section["engines"] if section.get("type") == "multi" else {name: section}
    return next(engine for engine in (engines.create(n, c or {}) for n, c in entries.items()) if engine.kind == "azure")


def voices(engine):
    response = requests.get(f"https://{engine.region}.tts.speech.microsoft.com/cognitiveservices/voices/list",
                            headers={"Ocp-Apim-Subscription-Key": engine.api_key}, timeout=15, allow_redirects=False)
    response.raise_for_status()
    return sorted((v["ShortName"], v["Gender"], v["VoiceType"], v["Status"]) for v in response.json()
                  if LANG in (v["Locale"], *(v.get("SecondaryLocaleList") or ())))


def main():
    try:
        # The loader and what it imports may log. Only the list below may reach the terminal.
        with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet):
            from config.config_loader import load_config
            engine = azure_engine(asyncio.run(load_config()))
            found = voices(engine) if engine.api_key else None
    except Exception as exc:
        print(type(exc).__name__)
        return 1
    if found is None:
        print("no Azure key")
        return 1
    for voice in found:
        print("  ".join(voice))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    sys.exit(main())
