"""Hungarian jokes go straight to speech. The LLM hosts the riddle game."""

from core.utils.humor import CATEGORIES, pick
from core.utils.story_mode import ends_sentence
from plugins_func.register import Action, ActionResponse, ToolType, register_function


def _description(name, description, kind):
    properties = {
        "category": {"type": "string", "enum": CATEGORIES[kind]},
        "age": {"type": "integer", "description": "Listener's age in years."},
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
RIDDLE = _description("get_riddle", 'Start a Hungarian riddle ("találós kérdés"). Follow the result.', "riddles")
_OTHER = "No match for the requested topic or category. Selected a different one."


@register_function("tell_joke", JOKE, ToolType.SYSTEM_CTL)
def tell_joke(conn, category=None, age=None, topic=None):
    item, relaxed = pick(conn, "jokes", category, age, topic)
    if not item:
        return ActionResponse(Action.RESPONSE, response="Most nem találtam neked való viccet.")
    # RESPONSE records only spoken text in dialogue, so include the mismatch there too.
    intro = "Erről most nincs viccem, mondok egy másikat. " if relaxed else ""
    pause = "\n" if ends_sentence(item["setup"]) else "…\n"
    speech = f'{intro}{item["setup"]}{pause}{item["punchline"]}'
    return ActionResponse(Action.RESPONSE, result=_OTHER if relaxed else None, response=speech)


@register_function("get_riddle", RIDDLE, ToolType.SYSTEM_CTL)
def get_riddle(conn, category=None, age=None, topic=None, difficulty=None):
    item, relaxed = pick(conn, "riddles", category, age, topic, difficulty)
    if not item:
        return ActionResponse(Action.RESPONSE, response="Most nem találtam neked való találós kérdést.")
    question = item["question"]
    instructions = (
        "Ask the question verbatim and wait. Nothing else this turn, no hints or answer. "
        "Judge generously (accepted answers, synonyms, speech recognition errors). If right, praise and explain. "
        "On a miss encourage and offer a hint. Give hints in order only on request or after a miss. "
        "Reveal answer and explanation only on giving up (feladom, mondd meg, nem tudom) "
        "or another miss after both hints.\n"
        f"Question: {question}\n"
        f"SECRET (for later turns only)\nAnswer: {item['answer']}\nAccept: {', '.join(item['accept'])}\n"
        f"Hints: 1. {item['hints'][0]} 2. {item['hints'][1]}\nExplanation: {item['explanation']}"
    )
    return ActionResponse(Action.REQLLM, result=(_OTHER + "\n" if relaxed else "") + instructions,
                          response=question)
