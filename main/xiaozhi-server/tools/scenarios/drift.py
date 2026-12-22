"""Which settings of the live robot differ from the scenario tests' ones? Prints names only, never a value.

  <command that prints the live .config.yaml> | uv run --no-project --with pyyaml python tools/scenarios/drift.py
"""
import re
import sys
from pathlib import Path

import yaml

# Credentials, and what is replaced or different here on purpose.
SECRET = re.compile(r"key|token|secret|password|credential|auth", re.I)
ELSEWHERE = re.compile(r"^(server|log|VAD|ASR|LLM|VLLM|demo|ota|portal|manager-api|delete_audio|tts_audio_send_delay|"
                       r"selected_module\.(VAD|ASR|LLM|VLLM)|board\.public_base_url|voiceprint_local\.(?!enabled)\w+|plugins\..*\.(tokens_file|base_url|file))(\.|$)|"
                       r"output_dir$|robot_fx")


def flat(value, path=""):
    if isinstance(value, dict) and value:
        return {k: v for key, item in value.items() for k, v in flat(item, f"{path}.{key}" if path else str(key)).items()}
    return {} if SECRET.search(path) or ELSEWHERE.search(path) else {path: value}


def differences(live, ours):
    """Unused sections of the live file are left out: only the selected voice and intent count."""
    for name in ("TTS", "Intent"):
        chosen = (live.get("selected_module") or {}).get(name)
        if name in live:
            live = {**live, name: {k: v for k, v in live[name].items() if k == chosen}}
    live, ours = flat(live), flat(ours)
    for path in sorted(live.keys() | ours.keys()):
        if path not in ours:
            yield f"only live  {path}"
        elif path not in live:
            yield f"only here  {path}"
        elif live[path] != ours[path]:
            yield f"differs    {path}"


def main():
    ours = (Path(__file__).parent / "server_config.yaml").read_text(encoding="utf-8")
    ours = yaml.safe_load(ours.replace("{{", "{").replace("}}", "}"))  # A leftover {name} is valid YAML, too.
    try:
        live = yaml.safe_load(sys.stdin)
    except yaml.YAMLError:
        raise SystemExit("The input is not valid YAML.") from None  # The parser's own message would quote the file.
    if not isinstance(live, dict):
        raise SystemExit("The input is not a configuration.")
    found = list(differences(live, ours))
    print("\n".join(found) or "No difference.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
