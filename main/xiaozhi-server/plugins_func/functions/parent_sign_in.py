"""ai-robot: a parent wants to sign in to the family portal, in words the server did not recognise itself (core/portal/voice.py)."""
from core.portal import voice
from plugins_func.register import Action, ActionResponse, ToolType, register_function

DESC = {
    "type": "function",
    "function": {
        "name": "parent_sign_in",
        "description": "A parent wants to sign in to the family web page (\"családi oldal\") or asks for its sign-in number. "
                       "Say nothing: the robot says the number itself afterwards. Never invent one. "
                       "You cannot sign anybody out: for that they say \"Léptess ki mindenkit!\".",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}


@register_function("parent_sign_in", DESC, ToolType.SYSTEM_CTL)
async def parent_sign_in(conn):
    if not voice.ready(conn):
        return ActionResponse(Action.REQLLM, "Signing in is not possible on this connection; say so briefly.")
    voice.wish(conn)
    # Without another model call. The number never passes through here.
    return ActionResponse(Action.RECORD, "The robot says the number after this turn.", "Rendben, mindjárt mondom a belépő számot.")
