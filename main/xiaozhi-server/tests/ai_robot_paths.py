"""ai-robot test helper: where an ai-robot file lives in this tree (the add-on Dockerfile's patches/X.py -> <dst>)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # main/xiaozhi-server
_MAP = {
    "asr_openai": "core/providers/asr/openai.py",
    "tts_edge": "core/providers/tts/edge.py",
    "tts_azure": "core/providers/tts/azure.py",
    "robot_fx": "core/providers/tts/robot_fx.py",
    "asr_azure": "core/providers/asr/azure.py",
    "phrase_learning": "core/utils/phrase_learning.py",
    "asr_azure_stream": "core/providers/asr/azure_stream.py",
    "asr_turn_end": "core/providers/asr/turn_end.py",
    "asr_phrases": "core/providers/asr/phrases.py",
    "households": "core/households.py",
    "connection": "core/connection.py",
    "thinking_filler": "core/thinking_filler.py",
    "ota_handler": "core/api/ota_handler.py",
    "websocket_server": "core/websocket_server.py",
    "mcp_handler": "core/providers/tools/device_mcp/mcp_handler.py",
    "log_redact": "core/utils/log_redact.py",
    "llm_guard": "core/utils/llm_guard.py",
    "turn_timing": "core/utils/turn_timing.py",
    "vad_silero": "core/providers/vad/silero.py",
    "vllm_openai": "core/providers/vllm/openai.py",
    "vision_handler": "core/api/vision_handler.py",
    "departures_core": "plugins_func/functions/departures_core.py",
    "get_departures": "plugins_func/functions/get_departures.py",
    "receiveAudioHandle": "core/handle/receiveAudioHandle.py",
    "listenMessageHandler": "core/handle/textHandler/listenMessageHandler.py",
    "http_server": "core/http_server.py",
    "departures_line_handler": "core/api/departures_line_handler.py",
}


def patch_path(name: str) -> Path:
    """patch_path("tts_azure.py") -> main/xiaozhi-server/core/providers/tts/azure.py"""
    return ROOT / _MAP[name[:-3] if name.endswith(".py") else name]


def patch_dir_for(name: str) -> Path:
    return patch_path(name).parent
