"""The model names a prepared children's mode; the turn itself starts it (core/kids/entry.py, connection._prepare_mode)."""
from core.kids import entry
from plugins_func.register import Action, ActionResponse, ToolType, register_function

DESC = {
    "type": "function",
    "function": {
        "name": "start_mode",
        "description": (
            "Start one of your prepared games, quizzes, lessons, tales, routines or timers. The server then speaks, keeps the rules, "
            "shows the board and judges the answers. Call it whenever the user wants one of them, however short, incomplete or badly "
            "recognised the sentence is (\"Egy amőbát\", \"amővel\", \"Az angol\", \"valami kvízes\"), and when they say yes to your offer "
            "or somebody else takes over and wants a turn (\"most én vagyok Zsombi, engem is kérdezz\"). "
            "You read speech recognition: a wish that makes little sense but sounds like the name of a mode most likely means it "
            "(\"talános kérdést\": riddle; \"messét\": tale; for \"Tévezzünk!\" ask \"Kvízezni szeretnél?\"). "
            "A tale too begins with this call, unless <story> rules are given already: then just tell it. "
            "\"Mesélj ...\" about somebody as in a tale (\"a farkasról\") is a tale; about yourself, a fact or their day (\"a Holdról\") it only means \"tell me\": answer that. "
            "Call it at once, without saying anything first. Never play, imitate or explain one of these from your head, even if you could. "
            "If the wish is likely but not certain, ask one short question naming the mode (\"Angolul szeretnél játszani?\") instead of "
            "calling; after a yes call this tool, after anything else go on as usual and do not ask again. "
            "Merely talking about a game, a language, homework, a tale or teeth is no wish to start. Jokes, songs, questions about the "
            "world, translating a word and games not listed here are not modes: answer those yourself."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string", "enum": list(entry.KINDS),
                    "description": (
                        "quiz: kvíz, mixed questions, no topics; riddle: találós kérdés; tic_tac_toe: amőba; memory: memória, párkereső; word_guessing: szókitaláló, "
                        "akasztófa, by letters and clues (not barkochba with yes-or-no questions: that you play yourself, and keep your word secret); language: English or German words; tale: mese; lesson: practising a school subject or homework; "
                        "timer: időzítő, szünet; menu: they want to play but not what; "
                        "move: only while a <game> is open, their move or answer goes to it; stop: they want to end the open game, quiz or riddle."
                    ),
                },
                "language": {"type": "string", "enum": list(entry.LANGUAGES), "description": "Only for language, only if they said it."},
                "topic": {"type": "string", "description": "For tale, riddle, lesson or quiz: the subject they named, in Hungarian. For move: the move alone, as they said it."},
                "answer": {"type": "string", "description": "Only beside a wish for something else or a harder one while a <game> is open: the answer to its question that they gave, too. Never a subject."},
                "minutes": {"type": "number", "description": "Only for timer: the time they said."},
                "who": {"type": "string", "description": "Only with <waiting>: the first name in this sentence of the child who will listen or play."},
                "age": {"type": "integer", "description": "Only with <waiting>: that child's age, if this sentence says it."},
                "players": {
                    "type": "array", "description": "Only if several children play together: every name, and age if said, of this sentence (\"Panni vagyok, ő meg Marci, ő hét, kvízeznénk\").",
                    "items": {"type": "object", "properties": {"name": {"type": "string"}, "age": {"type": "integer"}}, "required": ["name"]},
                },
            },
            "required": ["kind"],
        },
    },
}


@register_function("start_mode", DESC, ToolType.SYSTEM_CTL)
async def start_mode(conn, /, kind=None, language=None, topic=None, minutes=None, who=None, age=None, players=None, answer=None, **_):
    if not entry.available(conn):
        return ActionResponse(Action.REQLLM, entry.UNAVAILABLE)
    try:
        return ActionResponse(Action.ENTER, entry.STARTED, entry.choice(kind, language, topic, minutes, who, age, players, answer))
    except ValueError as exc:
        return ActionResponse(Action.REQLLM, f"invalid: {exc}")
