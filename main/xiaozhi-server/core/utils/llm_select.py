"""ai-robot: the language model that the owner has chosen on the admin page, one setting for the whole server.

data/admin/llm_model.json: {"model": "claude-sonnet-5-6", "ts": 1766300000}
A missing or damaged file, or a model that is no longer in MODELS, means the configured model. The choice is
cached in memory, applies from the next conversation and survives a restart.

It replaces only the model id of the selected LLM and VLLM entry, and only if that entry is a Claude Sonnet on
the OpenAI-compatible gateway. Every other entry, and the public demo, keeps what the config says.
"""
import json
import re
import threading
import time
from pathlib import Path

from core.utils.history_store import atomic_json

SELECT_PATH = "data/admin/llm_model.json"
# Full ids only: an alias such as "sonnet" would change its meaning with a CLI update.
MODELS = {"claude-sonnet-5-5": "Sonnet 5.5", "claude-sonnet-5-6": "Sonnet 5.6"}
KEEP_WARM = "_keep_warm"  # internal provider option: the gateway keeps processes ready for this model
SONNET = re.compile(r"(claude/)?(sonnet|claude-sonnet-[\w.-]+)")

_lock = threading.Lock()
_build_lock = threading.Lock()
_loaded = False
_choice = None
_instances = {}


def choice():
    """The chosen model id, or None (= the configured model)."""
    global _loaded, _choice
    with _lock:
        if not _loaded:
            try:
                model = json.loads(Path(SELECT_PATH).read_text(encoding="utf-8"))["model"]
                _choice = model if model in MODELS else None
            except (OSError, ValueError, KeyError, TypeError):
                _choice = None
            _loaded = True
        return _choice


def store(model):
    global _loaded, _choice
    if model not in MODELS:
        raise ValueError("Unknown model")
    with _lock:
        atomic_json(Path(SELECT_PATH), {"model": model, "ts": int(time.time())})
        _loaded, _choice = True, model


def reset_cache():
    """Tests / file edited by hand: re-read on next access."""
    global _loaded, _choice
    with _lock:
        _loaded, _choice = False, None
    with _build_lock:
        _instances.clear()


def split(options, name):
    """(prefix, model id) of an entry that the choice can apply to, else None."""
    match = SONNET.fullmatch(str(options.get("model_name") or ""))
    if not match or options.get("type", name) != "openai":
        return None
    return match[1] or "", match[2]


def effective(config, name, kind="LLM"):
    """The options of this entry with the choice applied. An entry other than the selected one was named on
    purpose, so it is returned as it is."""
    options = config[kind][name]
    if name != (config.get("selected_module") or {}).get(kind) or not (parts := split(options, name)):
        return options
    prefix, configured = parts
    model = choice() or configured
    if model != configured:
        options = {**options, "model_name": prefix + model}
    if kind == "LLM" and model in MODELS:
        options = {**options, KEEP_WARM: True}
    return options


def shared(name, options):
    """One provider per entry and model. Call it off the event loop: building a client takes a while."""
    from core.utils import llm
    from core.utils.llm_guard import harden_llm_client

    key = json.dumps([name, options], sort_keys=True, default=str)
    with _build_lock:
        if key not in _instances:
            provider = llm.create_instance(options.get("type", name), options)
            harden_llm_client(provider, options)
            _instances[key] = provider
        return _instances[key]
