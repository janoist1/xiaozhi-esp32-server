#!/bin/sh
# One whole game of chess with the real model. See ai-robot/docs/SCENARIO_TESTS.md
cd "$(dirname "$0")/../.." || exit 1
export DYLD_FALLBACK_LIBRARY_PATH="${DYLD_FALLBACK_LIBRARY_PATH:-/opt/homebrew/lib:/usr/local/lib:/usr/lib}"  # libopus
exec uv run -q --no-project --python 3.10 --with-requirements tools/scenarios/requirements.txt python -m tools.scenarios.chess_game "$@"
