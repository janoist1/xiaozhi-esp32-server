"""What the model may ask of a chess game. The turn itself carries it out (connection._prepare_mode, core/kids/chess.py)."""
from core.kids import chess
from plugins_func.register import Action, ActionResponse, ToolType, register_function

_LEVEL = {"type": "integer", "minimum": 1, "maximum": 6, "description": "1 weakest to 6 strongest. Only when the child's words ask for a strength, never on your own."}
_MODE = {"type": "string", "enum": [chess.NORMAL, chess.QUIET], "description": "csendes: you say only your moves. Only if they ask for it."}

# Only in chess_set, which is offered while a game is open: chess_start is in every prompt, and there the child's own words name the mode.
_MODES = {"type": "string", "enum": list(chess.MODES), "description": "tanuló: you help them learn. dumás: you talk a lot. csendes: you say only your moves. Only if they ask for it."}


def _tool(name, description, properties=None, required=()):
    """Registers a tool whose call becomes a wish for this turn."""
    desc = {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}}

    @register_function(name, desc, ToolType.SYSTEM_CTL)
    async def call(conn, /, **arguments):
        if not chess.available(conn):
            return ActionResponse(Action.REQLLM, chess.UNAVAILABLE)
        return ActionResponse(Action.ENTER, "Done.", chess.Wish(name, arguments))
    return call


chess_start = _tool(
    chess.START,
    "Start a real game of chess (sakk) against you, by voice, or go on with the unfinished one. The server keeps the board and the rules and speaks your moves. "
    "Call it at once, without a word, when they want to play chess or say yes to your offer of it. Merely talking about chess is no wish. Never play chess from your head.",
    {"level": _LEVEL, "mode": _MODE,
     "colour": {"type": "string", "enum": ["white", "black"], "description": "The child's colour, only if they said it."},
     "game": {"type": "string", "enum": ["new", "continue"], "description": "Only if they said that they want a new game, or to continue the old one."}})
chess_move = _tool(
    "chess_move", "The child's move in the open chess game, when it stands among other words or was badly recognised. The server checks it and answers.",
    {"move": {"type": "string", "description": "Only the move, in Hungarian, as they said it: \"huszár f3\", \"gyalog üti\", \"kis sánc\". Never your own idea."}}, ["move"])
chess_undo = _tool("chess_undo", "Take the child's last move back, and your answer with it. Always allowed.")
chess_hint = _tool("chess_hint", "The child wants help with their next move: what to move, where, or a tip, in whatever words. The server works the hint out, says it and shows it on the board.")
chess_set = _tool(
    "chess_set", "Change how the open chess game is played, because the child asks for it.",
    {"level": _LEVEL, "mode": _MODES,
     "request": {"type": "string", "description": "A wish to remember until the end of this game, in a few of their own words: \"ne segíts\", \"lassan játsszunk\"."}})
chess_review = _tool("chess_review", "Look back at the chess game together: the server names a good move and a turning point.")
chess_stop = _tool("chess_stop", "Stop the chess game because the child clearly wants to. It is kept and can be continued.")
