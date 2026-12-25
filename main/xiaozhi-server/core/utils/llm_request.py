"""What chat() asks the model: the tools and the messages of one request. The early start (core/early_start.py) needs the same request before the turn has
ended, so everything is read from the connection and the given history, and nothing of the turn is changed here."""
from core import board, occasions, thread_adapter
from core.agent_policy import isolated
from core.board import bag_show, bag_view
from core.kids import board_offer, boards, entry, modes, state
from core.learning import lesson
from core.utils import story_mode, unfinished, variety

DIRECT_ANSWER_TOOL = {
    "type": "function",
    "function": {
        "name": "direct_answer",
        "description": "当用户的请求不匹配其他任何工具时，可用此选项直接回复。将回复内容写在response参数里。",
        "parameters": {
            "type": "object",
            "properties": {
                "response": {
                    "type": "string",
                    "description": "你回复用户的完整内容",
                },
            },
            "required": ["response"],
        },
    },
}


def tools(conn, sid, depth=0):
    """The ordinary tools, or None when this connection calls none. Board tools come with messages()."""
    if conn.intent_type != "function_call" or not hasattr(conn, "func_handler"):
        return None
    functions = list(conn.func_handler.get_functions())
    if getattr(conn, "_refused_move", None) == sid:  # Once per turn: now it has to answer the child.
        functions = [f for f in functions if f["function"]["name"] not in ("start_mode", "chess_move")]
    if getattr(getattr(conn, "kids_story", None), "request", ""):  # The tale has waited for our question: now it is told, nothing else.
        functions = [f for f in functions if f["function"]["name"] not in ("family_memory", "start_mode")]
    if depth == 0 and not isolated(conn):
        functions.append(DIRECT_ANSWER_TOOL)
    return functions


def messages(conn, dialogue, sid, functions, memory=None, speaker=None, first=None):
    """(messages, names of the advertised tools) for this history. An open board adds its tools to functions."""
    request = dialogue.get_llm_dialogue_with_memory(
        memory, conn.config.get("voiceprint", {}), speaker
    )
    if functions is not None and board.hub.connected(
        getattr(conn, "device_id", None), getattr(conn, "scope", None)
    ):
        functions += conn.func_handler.get_board_functions()
    advertised_tools = frozenset(f.get("function", {}).get("name") for f in functions or ())
    if "board_show" in advertised_tools:
        if boards.telling(conn):
            board.with_instruction(request, boards.STORY_INSTRUCTION)
        else:
            chooses = board.BAGS in advertised_tools
            board.with_layer(request, board.INSTRUCTION + ("\n" + bag_view.INSTRUCTION if chooses else ""))
            if drawn := board.drawing_note(conn.device_id, getattr(conn, "scope", None)):
                board.with_instruction(request, drawn.strip())
            if chooses and (tiles := bag_show.note(conn)):
                board.with_instruction(request, tiles)
    else:
        request = board.without_board_calls(request)
        if closed := board_offer.closed(conn):
            board.with_layer(request, closed + ("\n" + bag_view.CLOSED if board.BAGS in advertised_tools else ""))
    if playing := state.block(conn):
        board.with_instruction(request, playing)
    else:
        if said := state.server_said(conn, dialogue.dialogue):
            board.with_instruction(request, said)
        lesson.with_lesson(conn, request, "board_show" in advertised_tools)
        modes.with_story(conn, request)
        if getattr(conn, "story_resumes", False):
            board.with_instruction(request, story_mode.RESUME)
        if offered := board_offer.instruction(conn, sid):
            board.with_instruction(request, offered)
    if offered := board_offer.just_offered(conn):
        board.with_instruction(request, offered)
    if "start_mode" in advertised_tools and (waiting := entry.waiting(conn)):
        board.with_instruction(request, waiting)
    if not getattr(conn, "story_active", False) and (varied := variety.note(dialogue.dialogue, getattr(conn, "told_own_name", False),
                                                                                  first=getattr(conn, "turn_count", 0) == 1 if first is None else first)):
        board.with_instruction(request, varied)
    if special := occasions.note(conn, sid, dialogue.dialogue):
        board.with_instruction(request, special)
    said = next((m.content for m in reversed(dialogue.dialogue) if m.role == "user" and not getattr(m, "is_temporary", False) and isinstance(m.content, str)), "")
    held = thread_adapter.block(conn, sid, said)
    if not thread_adapter.may_be_quiet(conn, sid) and (short := unfinished.note(conn, dialogue.dialogue)):  # It asks for a word about everything.
        board.with_instruction(request, short)
    if held:
        board.with_instruction(request, held)
    return request, advertised_tools
