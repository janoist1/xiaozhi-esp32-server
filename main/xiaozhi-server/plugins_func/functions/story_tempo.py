"""ai-robot: the child changes the story tempo by voice ("mesélj lassabban", "hosszabb szünetekkel").

The admin panel's Mese tab sets the base; this shifts it for the current session only (until the robot
goes to sleep, or "normál tempóban"). See core/utils/story_mode.py.
"""
from plugins_func.register import Action, ActionResponse, ToolType, register_function

DESC = {
    "type": "function",
    "function": {
        "name": "story_tempo",
        "description": (
            "Change how stories are told, for this conversation: slower or faster speech, shorter or longer "
            "pauses between sentences, or back to normal. Use it when the child asks for it (\"mesélj "
            "lassabban\", \"gyorsabban\", \"rövidebb/hosszabb szünetekkel\", \"normál tempóban\"); "
            "steps 2-3 for \"sokkal\" / \"még sokkal\". Then confirm in one short sentence and go on with "
            "the story if one was going."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "change": {
                    "type": "string",
                    "enum": ["slower", "faster", "shorter_pauses", "longer_pauses", "normal"],
                },
                "steps": {"type": "integer", "minimum": 1, "maximum": 4, "description": "Default 1."},
            },
            "required": ["change"],
        },
    },
}


@register_function("story_tempo", DESC, ToolType.SYSTEM_CTL)
def story_tempo(conn, change="normal", steps=1):
    from core.utils import story_mode

    try:
        result = story_mode.adjust(conn, change, steps)
    except (ValueError, TypeError):
        return ActionResponse(Action.REQLLM, "Unknown change; use slower, faster, shorter_pauses, "
                                             "longer_pauses or normal.")
    text = result["status"]
    if result["at_limit"]:
        text += " This is the limit: it cannot go further in that direction; tell the child so kindly."
    return ActionResponse(Action.REQLLM, text)
