"""ai-robot: the child changes the robot's voice by voice ("válts másik hangra", "beszélj Imre hangján").

Works only with the per-device TTS router (TTS type: multi, core/providers/tts/multi.py). The choice is
stored per device (core/utils/tts_select.py), the same place the admin panel writes, so it survives sleep
and restarts; the next sentence (this tool's confirmation) already uses the new voice.
"""
from plugins_func.register import Action, ActionResponse, ToolType, register_function

DESC = {
    "type": "function",
    "function": {
        "name": "tts_voice",
        "description": (
            "Change the robot's speaking voice for this device, or list the voices. Use it when asked to "
            "speak with another voice (\"válts másik hangra\", \"más hangon\" -> action next), with a named "
            "voice (\"beszélj Imre hangján\", \"legyél Noémi\" -> action set, voice=the name), with a described voice "
            "(\"egy fiatalabb lányhangot\" -> action list, then action set with the name that fits best), to go back to the "
            "usual voice (\"a régi hangodon\" -> action default) or which voices exist (action list). Then "
            "confirm in one short sentence in the new voice."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["next", "set", "default", "list"]},
                "voice": {"type": "string", "description": "Voice name for set, e.g. Imre, Noémi, Tamás."},
            },
            "required": ["action"],
        },
    },
}


@register_function("tts_voice", DESC, ToolType.SYSTEM_CTL)
def tts_voice(conn, action="list", voice=None):
    tts = getattr(conn, "tts", None)
    if not getattr(tts, "supports_tts_voice", False):
        return ActionResponse(Action.REQLLM, "Voice switching is not available on this robot; say so kindly.")

    from core.providers.tts import multi
    from core.utils import tts_select

    device = tts.device_id()
    if not device:
        return ActionResponse(Action.REQLLM, "Voice switching is not available right now.")
    options = multi.selectable(tts.engines)
    voices = multi.describe(tts.engines, options)
    current = tts.selection()
    current_name = multi.voice_name(tts.engines, current[0], current[1] or tts.engines[current[0]].default_voice())
    if action == "list":
        return ActionResponse(Action.REQLLM, f"Voices: {voices}. Current: {current_name}. If a described voice was asked "
                                             "for, call action set with the name that fits best.")
    if action == "default":
        tts_select.clear(device)
        now = tts.selection()
        name = multi.voice_name(tts.engines, now[0], tts.engines[now[0]].default_voice())
        return ActionResponse(Action.REQLLM, f"Back to the usual voice ({name}).")
    if action == "next":
        if len(options) < 2:
            return ActionResponse(Action.REQLLM, f"There is no other voice; it stays {current_name}.")
        here = (current[0], current[1] or tts.engines[current[0]].default_voice())
        index = options.index(here) if here in options else -1
        engine, voice_id = options[(index + 1) % len(options)]
    elif action == "set":
        found = multi.find_voice(tts.engines, voice)
        if not found or found not in options:
            return ActionResponse(Action.REQLLM, f"No voice called {voice!r}. Voices: {voices}. If one of them fits what was "
                                                 "asked, call action set with its name; otherwise say which voices there are.")
        engine, voice_id = found
    else:
        return ActionResponse(Action.REQLLM, "Unknown action; use next, set, default or list.")
    tts_select.set(device, engine, voice_id, by="voice")
    return ActionResponse(Action.REQLLM, f"Voice changed to {multi.voice_name(tts.engines, engine, voice_id)}. "
                                         "Confirm briefly; you already speak with the new voice.")
