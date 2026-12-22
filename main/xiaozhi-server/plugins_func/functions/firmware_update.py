"""ai-robot: the robot tells its firmware version and, on request, asks whether to install an update.

All logic and the safety rules are in core/ota/voice.py.
"""
from core.ota import voice
from plugins_func.register import Action, ActionResponse, ToolType, register_function

DESC = {
    "type": "function",
    "function": {
        "name": "firmware_update",
        "description": (
            "Your own software (firmware) version and updates. Call it with action=status when asked "
            "\"Van frissítésed?\", \"Milyen verzió fut rajtad?\" or \"Frissültél?\", and answer from the result in "
            "one or two short sentences. Write version numbers as digits (\"2.6.38\"); the voice reads them "
            "naturally. Call it with action=offer when the user wants the available update: you cannot install "
            "anything yourself, the robot then asks its own yes/no question and the user answers that. Never ask "
            "the install question yourself, and never claim that an update has started or finished."
        ),
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["status", "offer"]}},
            "required": ["action"],
        },
    },
}


@register_function("firmware_update", DESC, ToolType.SYSTEM_CTL)
async def firmware_update(conn, action="status"):
    return ActionResponse(Action.REQLLM, await voice.answer(conn, action))
