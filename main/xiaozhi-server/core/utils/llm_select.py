"""ai-robot: the language model that the owner has chosen on the admin page, one setting for the whole server.

data/admin/llm_model.json: {"model": "claude-sonnet-5-6", "ts": 1766300000}
A missing or damaged file, or a model that is no longer in MODELS, means the configured model. The choice is
cached in memory, applies from the next conversation and survives a restart.

It replaces only the model id of the selected LLM and VLLM entry, and only if the LLM is a Claude Sonnet on the
OpenAI-compatible gateway. That is so for every robot, also for one whose own profile selects the entry. An entry that
is not selected, and the public demo, keep what the config says.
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
_write_lock = threading.Lock()  # not _lock: a slow disk must not hold up choice() on the event loop
_loaded = False
_choice = None
_configured = None  # the model id of the server's own config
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
    with _write_lock:
        atomic_json(Path(SELECT_PATH), {"model": model, "ts": int(time.time())})
        with _lock:
            _loaded, _choice = True, model


def reset_cache():
    """Tests / file edited by hand: re-read on next access."""
    global _loaded, _choice, _configured
    with _lock:
        _loaded, _choice, _configured = False, None, None
    with _build_lock:
        _instances.clear()


def configure(config):
    """At the start of the server: which model is current while nothing is chosen."""
    global _configured
    name = (config.get("selected_module") or {}).get("LLM")
    parts = split((config.get("LLM") or {}).get(name) or {}, name)
    _configured = parts and parts[1]


def is_current(model_name):
    """Whether new conversations of this server use the model. The gateway keeps one model warm, so a conversation that still
    runs on the one before, or a robot with another model in its profile, must not ask for its own."""
    match = SONNET.fullmatch(str(model_name or ""))
    return bool(match) and match[2] == (choice() or _configured)


def marked(llm, purpose):
    """The argument that tells the gateway what a call is for, or {} for a provider that cannot pass it on. ai-robot/docs/USAGE.md"""
    return {"purpose": purpose} if getattr(llm, "can_mark", False) is True else {}


def split(options, name):
    """(prefix, model id) of an entry that the choice can apply to, else None."""
    match = SONNET.fullmatch(str(options.get("model_name") or ""))
    if not match or options.get("type", name) != "openai":
        return None
    return match[1] or "", match[2]


def effective(config, name, kind="LLM"):
    """The options of this entry with the choice applied. An entry other than the selected one was named on
    purpose, so it is returned as it is."""
    options, selected = config[kind][name], config.get("selected_module") or {}
    if name != selected.get(kind) or not (parts := split(options, name)):
        return options
    if kind != "LLM" and not split((config.get("LLM") or {}).get(selected.get("LLM")) or {}, selected.get("LLM")):
        return options  # The page offers no choice then, so an old one does not count either.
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
