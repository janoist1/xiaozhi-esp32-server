"""Speak curated Hungarian jokes and questions. Judge riddles on the server."""

from core.utils.humor import CATEGORIES, pick
from core.utils.story_mode import ends_sentence
from plugins_func.register import Action, ActionResponse, ToolType, register_function


def _description(name, description, kind):
    properties = {
        "category": {"type": "string", "enum": CATEGORIES[kind]},
        "age": {"type": "integer", "description": "Optional lower age limit for a younger listener."},
        "topic": {"type": "string", "description": "Hungarian keyword."},
    }
    if kind == "riddles":
        properties["difficulty"] = {"type": "integer", "enum": [1, 2, 3]}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties},
        },
    }


JOKE = _description("tell_joke", 'Speak one Hungarian joke ("mondj egy viccet"). No preamble.', "jokes")
RIDDLE = _description("get_riddle", 'Speak one Hungarian riddle ("találós kérdés"). No preamble.', "riddles")
_OTHER = "No match for the requested topic or category. Selected a different one."


@register_function("tell_joke", JOKE, ToolType.SYSTEM_CTL)
def tell_joke(conn, category=None, age=None, topic=None, *, _speaker=None):
    item, relaxed, commit = pick(conn, "jokes", category, age, topic, speaker=_speaker)
    if not item:
        return ActionResponse(Action.RESPONSE, response="Most nem találtam neked való viccet.")
    # RESPONSE records only spoken text in dialogue, so include the mismatch there too.
    intro = "Erről most nincs viccem, mondok egy másikat. " if relaxed else ""
    pause = "\n" if ends_sentence(item["setup"]) else "…\n"
    speech = f'{intro}{item["setup"]}{pause}{item["punchline"]}'
    return ActionResponse(Action.RESPONSE, result=_OTHER if relaxed else None, response=speech, commit=commit)


@register_function("get_riddle", RIDDLE, ToolType.SYSTEM_CTL)
def get_riddle(conn, category=None, age=None, topic=None, difficulty=None, *, _speaker=None):
    item, relaxed, commit = pick(conn, "riddles", category, age, topic, difficulty, speaker=_speaker)
    if not item:
        return ActionResponse(Action.RESPONSE, response="Most nem találtam neked való találós kérdést.")
    intro = "Erről most nincs találós kérdésem, mondok egy másikat. " if relaxed else ""
    return ActionResponse(Action.RESPONSE, response=intro + item["question"], commit=commit)
