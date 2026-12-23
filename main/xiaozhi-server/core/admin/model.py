"""The owner's choice of the language model (Beállítások tab). Server-wide, see core/utils/llm_select.py."""
import logging

from core.utils import llm_select

log = logging.getLogger(__name__)
CHECK_TIMEOUT = 20.0


def _entries(config):
    """{kind: (options, prefix, configured model id)} of the selected entries that the choice applies to."""
    found = {}
    for kind in ("LLM", "VLLM"):
        name = (config.get("selected_module") or {}).get(kind)
        options = (config.get(kind) or {}).get(name)
        if options and (parts := llm_select.split(options, name)):
            found[kind] = options, *parts
    return found


def label(model):
    return llm_select.MODELS.get(model, model)


def view(config):
    entries = _entries(config)
    if "LLM" not in entries:
        return {"available": False}
    chosen = llm_select.choice()
    model = chosen or entries["LLM"][2]
    return {"available": True, "model": model, "label": label(model), "source": "admin" if chosen else "config",
            "vision": "VLLM" in entries, "models": [dict(id=k, label=v) for k, v in llm_select.MODELS.items()]}


def answers(config, model):
    """Does the model answer a tiny request on each gateway that would use it? Blocking."""
    import openai

    targets = {}
    for options, prefix, _ in _entries(config).values():
        url = options["base_url"] if "base_url" in options else options.get("url")
        targets.setdefault((url, options.get("api_key")), prefix + model)
    try:
        for (url, key), name in targets.items():
            with openai.OpenAI(api_key=key, base_url=url, timeout=CHECK_TIMEOUT, max_retries=0) as client:
                reply = client.chat.completions.create(
                    model=name, stream=False, messages=[{"role": "user", "content": "Válaszolj egy szóval: rendben."}])
            if not (reply.choices[0].message.content or "").strip():
                raise ValueError("Empty answer")
        return True
    except Exception as exc:
        log.warning("Model check failed for %s (%s)", model, type(exc).__name__)
        return False
