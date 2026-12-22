"""Thinking eyes while the model works on an answer.

"tts start" makes the device drop its own thinking look, so chat() sends the emotion itself. The reply's first emotion
replaces it; end() does that for whatever has none: a prepared mode, an error, a silent or aborted turn.
Off per household / device with features.emoji = false.
"""

import asyncio

from core.utils import textUtils
from core.utils.stop_phrases import fold


def start(conn, sentence_id):
    """Show the thinking look, without waiting for it. Not between two parts of a tale."""
    try:
        if not (getattr(conn, "features", None) or {}).get("emoji", True):
            return
        if getattr(conn, "story_active", False):
            before, conn.tale_turn = getattr(conn, "tale_turn", None), conn.turn_count
            if before == conn.turn_count - 1:
                return

        async def send():
            if conn.sentence_id == sentence_id and not conn.client_abort:
                await textUtils.get_emotion(conn, "🤔", waiting=True)

        loop = conn.loop
        asyncio.run_coroutine_threadsafe(send(), loop)
    except Exception as e:  # never break a turn for a look
        conn.logger.bind(tag=__name__).warning(f"thinking look failed: {e}")


async def end(conn, text=None):
    """Before a sentence goes out (text), or when the turn is over: only the filler keeps the thinking look."""
    if getattr(conn, "thinking_look", False) is not True:
        return
    st, said = getattr(conn, "_robot_filler", None) or {}, fold(text or "")
    left = st.get("left", "")
    if said and f"{left} ".startswith(f"{said} "):  # The voice may split it at a comma.
        st["left"] = left[len(said):].strip()
        return
    await textUtils.get_emotion(conn, "😶")
