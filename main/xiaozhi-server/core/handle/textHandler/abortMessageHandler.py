from typing import Dict, Any

from core.handle.abortHandle import handleAbortMessage
from core.handle.textMessageHandler import TextMessageHandler
from core.handle.textMessageType import TextMessageType
from core.kids import board_offer, group


class AbortTextMessageHandler(TextMessageHandler):
    """Abort消息处理器"""

    @property
    def message_type(self) -> TextMessageType:
        return TextMessageType.ABORT

    async def handle(self, conn, msg_json: Dict[str, Any]) -> None:
        if msg_json.get("reason") != "wake_word_detected":  # Behind the wake word may come the answer to our question.
            with conn._turn_lock:  # The button, unlike speech: whatever waited behind a question of ours is not wanted any more.
                conn.kids_question = None
                group.unask(conn)
                board_offer.unask(conn)
        await handleAbortMessage(conn)
