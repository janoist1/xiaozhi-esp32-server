"""ai-robot test helper: where an ai-robot file lives in this tree (the add-on Dockerfile's patches/X.py -> <dst>)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # main/xiaozhi-server
_MAP = {
    "device_scope": "core/device_scope.py",
    "logger": "config/logger.py",
    "isolated_prompt": "prompts/isolated-robot-hu.txt",
    "modules_initialize": "core/utils/modules_initialize.py",
    "intent_llm": "core/providers/intent/intent_llm/intent_llm.py",
    "memory_local": "core/providers/memory/mem_local_short/mem_local_short.py",
    "tool_manager": "core/providers/tools/unified_tool_manager.py",
    "tool_handler": "core/providers/tools/unified_tool_handler.py",
    "wake_store": "core/utils/wakeup_word.py",
    "demo_init": "core/demo/__init__.py",
    "demo_config": "core/demo/config.py",
    "demo_admission": "core/demo/admission.py",
    "demo_budget": "core/demo/budget.py",
    "demo_turns": "core/demo/turns.py",
    "demo_speech_worker": "core/demo/speech_worker.py",
    "demo_providers": "core/demo/providers.py",
    "demo_session": "core/demo/session.py",
    "demo_handler": "core/api/demo_handler.py",
    "demo_prompt": "prompts/demo-hu.txt",
    "demo_fakes": "tests/demo_fakes.py",
    "robot_auth": "core/auth.py",
    "server_logger": "config/logger.py",
    "web_demo_e2e": "../../ai-robot/tools/web_demo_e2e.py",
    "admin_voices": "core/admin/voices.py",
    "voice_profile": "plugins_func/functions/voice_profile.py",
    "asr_base": "core/providers/asr/base.py",
    "tts_base": "core/providers/tts/base.py",
    "mcp_endpoint_executor": "core/providers/tools/mcp_endpoint/mcp_endpoint_executor.py",
    "voiceid_init": "core/voiceid/__init__.py",
    "voiceid_archive": "core/voiceid/archive.py",
    "voiceid_cluster": "core/voiceid/cluster.py",
    "voiceid_decide": "core/voiceid/decide.py",
    "voiceid_engine": "core/voiceid/engine.py",
    "voiceid_enrollment": "core/voiceid/enrollment.py",
    "voiceid_service": "core/voiceid/service.py",
    "voiceid_store": "core/voiceid/store.py",
    "voiceid_tracker": "core/voiceid/tracker.py",
    "test_voiceid_review": "tests/test_voiceid_review.py",
    "test_voiceid_core": "tests/test_voiceid_core.py",
    "test_voiceid_integration": "tests/test_voiceid_integration.py",
    "test_voiceid_e2e": "tests/test_voiceid_e2e.py",
    "app": "app.py",
    "admin_init": "core/admin/__init__.py",
    "admin_diagnostics": "core/admin/diagnostics.py",
    "admin_audio": "core/admin/audio.py",
    "admin_services": "core/admin/services.py",
    "admin_server": "core/admin/server.py",
    "admin_html": "core/admin/static/index.html",
    "admin_js": "core/admin/static/app.js",
    "admin_css": "core/admin/static/style.css",
    "history_store": "core/utils/history_store.py",
    "turn_record": "core/utils/turn_record.py",
    "memory_digest": "core/utils/memory_digest.py",
    "device_status": "core/utils/device_status.py",
    "abortHandle": "core/handle/abortHandle.py",
    "sendAudioHandle": "core/handle/sendAudioHandle.py",
    "helloHandle": "core/handle/helloHandle.py",
    "intentHandler": "core/handle/intentHandler.py",
    "prompt_manager": "core/utils/prompt_manager.py",
    "agent_prompt": "prompts/agent-prompt.txt",
    "test_history_store": "tests/test_history_store.py",
    "test_memory_digest": "tests/test_memory_digest.py",
    "test_device_status": "tests/test_device_status.py",
    "test_admin_api": "tests/test_admin_api.py",
    "admin_docs": "../../ai-robot/ADMIN_PANEL.md",
    "asr_openai": "core/providers/asr/openai.py",
    "tts_edge": "core/providers/tts/edge.py",
    "tts_azure": "core/providers/tts/azure.py",
    "robot_fx": "core/providers/tts/robot_fx.py",
    "tts_multi": "core/providers/tts/multi.py",
    "tts_engines": "core/providers/tts/engines.py",
    "hu_normalize": "core/utils/hu_normalize.py",
    "tts_select": "core/utils/tts_select.py",
    "tts_cache": "core/utils/tts_cache.py",
    "admin_tts": "core/admin/tts.py",
    "tts_voice": "plugins_func/functions/tts_voice.py",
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
    "llm_openai": "core/providers/llm/openai/openai.py",
    "vllm_openai": "core/providers/vllm/openai.py",
    "vision_handler": "core/api/vision_handler.py",
    "departures_core": "plugins_func/functions/departures_core.py",
    "get_departures": "plugins_func/functions/get_departures.py",
    "home_control_core": "plugins_func/functions/home_control_core.py",
    "home_control": "plugins_func/functions/home_control.py",
    "family_core": "plugins_func/functions/family_core.py",
    "family_memory": "plugins_func/functions/family_memory.py",
    "follow_up": "core/utils/follow_up.py",
    "spoken_dedupe": "core/utils/spoken_dedupe.py",
    "plugin_executor": "core/providers/tools/server_plugins/plugin_executor.py",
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


def load_module(name: str, alias: str = None):
    """Import one ai-robot module by file path under a flat name, e.g. load_module("asr_phrases", "phrases").

    Never put tests/ or a source folder on sys.path: tests/core/ (upstream) would shadow the real `core`
    package, and core/providers/asr/ holds openai.py / azure.py, which would shadow the real packages.
    """
    import importlib.util
    import sys

    alias = alias or (name[:-3] if name.endswith(".py") else name)
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, patch_path(name))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module
