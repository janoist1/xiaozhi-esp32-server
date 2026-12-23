"""ai-robot: Mikrobi remembers the people of its household (the family_memory tool and the <family> prompt block).

Enable with `family_memory` in Intent.function_call.functions. Storage: plugins.family_memory.file
(default data/family.json, see family_core), one list of people per household of households.yaml
("default" without an allowlist). connection._init_prompt_enhancement puts prompt_block() into the
system prompt at the start of every conversation. The tool speaks the LLM's own `reply` after a
successful save (Action.RESPONSE, one LLM round); on failure it speaks the status instead.
"""

from config.logger import setup_logging
from core import households
from core.kids import entry
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from . import family_core as core

TAG = __name__
logger = setup_logging()
_stores = core._stores

DESC = {
    "type": "function",
    "function": {
        "name": "family_memory",
        "description": (
            "Long-term memory about the people of this home. action=remember: save or update one person "
            "(name, who they are in the family, age, one fact worth remembering such as a favourite thing, "
            "a pet or a birthday), only when it was said clearly; source tells whether they were introduced or only talked about. action=forget: forget one fact (fact given) or the whole person (no fact). "
            "One person per call. Several children named because they want to play or hear a tale together are not for this tool: call start_mode with players instead."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["remember", "forget"]},
                "source": {"type": "string", "enum": ["introduced", "heard"], "description": "introduced: they introduced themselves or were introduced to you (an acquaintance). heard: someone only talked about them. Default heard."},
                "about_speaker": {
                    "type": "boolean", "default": False,
                    "description": "True only when the person being saved is speaking right now, e.g. 'Szia, Peti vagyok'. False when they talk about or introduce someone else. Default false.",
                },
                "name": {"type": "string", "description": "The person's name in nominative, e.g. Peti (not Petit)."},
                "relation": {"type": "string", "description": "Who they are, in Hungarian, tied to a named person or a plain role, e.g. 'Anna öccse', 'anya', 'nagymama'; never relative to the speaker."},
                "age": {"type": "integer", "description": "Age in years, only if said."},
                "fact": {"type": "string", "description": "One short fact in Hungarian, e.g. 'szereti a dínókat'."},
                "reply": {"type": "string", "description": "What you say after saving: one short, warm Hungarian sentence to the person talking, about the saved person in the third person (unless they are the one talking)."},
                "follow_up": {"type": "string", "description": "Optional: ONE short Hungarian question to get to know them better, asked only if nobody speaks for a few seconds after your reply (e.g. 'Hány éves vagy?', 'Mit szeretsz a legjobban?'). Ask about what you do not know yet; leave empty when it would not fit."},
            },
            "required": ["action", "name"],
        },
    },
}


def _config(conn):
    return getattr(conn, "common_config", None) or conn.config


_store = core.configured_store


def household_of(config, device_id):
    info = households.device_info(config, device_id)
    return info[1] if info else "default"


def enabled(config):
    intent = (config.get("selected_module") or {}).get("Intent") or ""
    functions = ((config.get("Intent") or {}).get(intent) or {}).get("functions") or []
    return "family_memory" in functions


def prompt_block(config, device_id, home=None):
    """The people this device's household knows, as prompt lines ("" when none); None when the tool is off."""
    if not enabled(config):
        return None
    try:
        if home is None:
            home = household_of(config, device_id)
        return core.render(_store(config).members(home)) if home else ""
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"family prompt block failed ({type(exc).__name__})")
        return ""


def _arm_follow_up(conn, config, question):
    """After the reply: one question if the room stays quiet (core.utils.follow_up, checked on the audio stream)."""
    try:
        from core.utils import follow_up

        delay = ((config.get("plugins") or {}).get("family_memory") or {}).get("follow_up_ms")
        follow_up.arm(conn, question, delay)
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"follow-up not armed ({type(exc).__name__})")


@register_function("family_memory", DESC, ToolType.SYSTEM_CTL)
def family_memory(conn, action: str = "remember", name: str = "", relation: str = "", age=None,
                  fact: str = "", reply: str = "", follow_up: str = "", source: str = "heard",
                  about_speaker: bool = False, _voice=None):
    if action != "forget" and entry.only_to_play(conn):
        return ActionResponse(Action.REQLLM, "Not saved: these names were said only to play or for a tale. If no mode has started yet, call start_mode now with what "
                                             "they asked for, and with players if several children play. Do not mention this.")
    config = _config(conn)
    try:
        household = (conn.voice_household if hasattr(conn, "voice_household")
                     else household_of(config, (conn.headers or {}).get("device-id")))
        if not household:
            raise ValueError("Unresolved household")
        store = _store(config)
        if action == "forget":
            ok, status = store.forget(household, name, fact)
        else:
            ok, status = store.remember(household, name, relation, age, fact, source)
        logger.bind(tag=TAG).info(f"family_memory {action} ok={ok}")
    except Exception as exc:
        logger.bind(tag=TAG).error(f"family_memory failed ({type(exc).__name__})")
        ok, status = False, "Most nem sikerült megjegyeznem, bocsi."
    if ok and action == "remember" and source == "introduced" and about_speaker is True and _voice:
        try:
            from core import voiceid
            local = voiceid.get_service(conn)
            if local and local.enabled and _voice.row["household"] == household:
                from core.voiceid.enrollment import start
                start(conn, local.profiles, _voice, name, auto=True)
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"family voice update failed ({type(exc).__name__})")
    text = (reply or "").strip() if ok and (reply or "").strip() else status
    if ok and action != "forget" and (follow_up or "").strip():
        _arm_follow_up(conn, config, follow_up)
    return ActionResponse(Action.RESPONSE, status, text)
