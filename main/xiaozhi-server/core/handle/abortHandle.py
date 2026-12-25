from core import board, occasions, turn_repair, voiceid
from core.ota import consent
from core.utils import turn_record  # ai-robot: local turn observation
from core.utils import thinking_look  # ai-robot
from core.utils import spoken_history  # ai-robot: history keeps only what was said
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler
TAG = __name__


async def handleAbortMessage(conn: "ConnectionHandler"):
    conn.logger.bind(tag=TAG).info("Abort message received")
    # 设置成打断状态，会自动打断llm、tts任务
    conn.close_after_chat = False
    voiceid.invalidate(conn)
    turn_repair.drop(conn)
    conn.client_abort = True
    board.hub.interrupt(conn)
    turn_record.finish(conn, aborted=True)  # ai-robot: keep only segments already sent
    spoken_history.on_abort(conn)  # ai-robot: cut the LLM history back to the sentences played
    occasions.cut(conn)
    conn.clear_queues()
    # 打断客户端说话状态
    await conn.websocket.send(
        json.dumps({"type": "tts", "state": "stop", "session_id": conn.session_id})
    )
    await thinking_look.end(conn)
    if consent.enabled(conn):
        from core.handle.sendAudioHandle import stop_playback

        stop_playback(conn, aborted=True)
    conn.clearSpeakStatus()
    conn.logger.bind(tag=TAG).info("Abort message received-end")
