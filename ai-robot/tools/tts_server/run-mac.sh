#!/usr/bin/env bash
# Run the Mikrobi local TTS service in the foreground.
# Optional env: MIKROBI_TTS_PORT (default 8766), MIKROBI_TTS_TOKEN, MIKROBI_TTS_ZONOS_VOICE, ...
set -euo pipefail
VENV="${MIKROBI_TTS_VENV:-$HOME/.cache/mikrobi-tts/venv}"
cd "$(dirname "$0")"
# The HF cache already has the model; skip the online revision check at startup.
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
exec "$VENV/bin/python" server.py "$@"
