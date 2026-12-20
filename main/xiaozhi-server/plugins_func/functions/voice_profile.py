"""Household voice enrollment, independently switchable from the HTTP provider."""
from core import voiceid
from plugins_func.register import Action, ActionResponse, ToolType, register_function
from . import family_core

DESC = {
    "type": "function",
    "function": {
        "name": "voice_profile",
        "description": ("Learn the current speaker's voice on request (enroll), forget a voice without "
                        "forgetting the person (forget), or check stored voices (status). Ask for a name if unclear."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["enroll", "forget", "status"]},
                "name": {"type": "string", "description": "Nominative name, required except for status."},
            },
            "required": ["action"],
        },
    },
}


@register_function("voice_profile", DESC, ToolType.SYSTEM_CTL)
def voice_profile(conn, action="status", name="", _voice=None):
    from core.utils.history_store import household_of
    from core.voiceid.enrollment import start

    svc = voiceid.get_service()
    name = family_core._clean(name, family_core.MAX_NAME)
    if not svc:
        result = "A hangfelismerés nincs bekapcsolva."
    elif action != "status" and not name:
        result = "Kérdezd meg, hogy hívják!"
    else:
        home = household_of(svc.config, conn.device_id)
        if action == "forget":
            session = getattr(conn, "voice_enrollment", None)
            if session and family_core._key(session.name) == family_core._key(name):
                conn.voice_enrollment = None
            saved = getattr(conn, "voice_saved", None)
            if saved and family_core._key(saved[1]) == family_core._key(name):
                conn.voice_saved = None
            svc.profiles.delete(home, name)
            result = f"Töröltem a hangmintát ({name})."
        elif action == "enroll":
            if not svc.engine.extractor:
                result = "A hangfelismerés még nem áll készen, próbáld később!"
            elif _voice and _voice.row["household"] != home:
                result = "Kérlek, próbáld újra!"
            else:
                result = start(conn, svc.profiles, _voice, name)
        else:
            people = svc.profiles.read().get(home, {})
            result = ", ".join(f"{p['name']} ({len(p['samples'])} minta, "
                               f"{sum(s['speech_s'] for s in p['samples']):.1f} másodperc)"
                               for key, p in people.items() if not name or key == family_core._key(name))
            result = result or "Nincs mentett hangminta."
    return ActionResponse(Action.REQLLM, result)
