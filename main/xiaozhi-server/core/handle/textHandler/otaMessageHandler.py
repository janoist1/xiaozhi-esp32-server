from core import households
from core.handle.textMessageHandler import TextMessageHandler
from core.handle.textMessageType import TextMessageType
from core.ota import consent
from core.ota.workers import OtaBusy
from core.portal import voice as portal_voice
from core.utils import story_mode
from core.handle.sendAudioHandle import playback_active


def _busy(conn):
    tts = getattr(conn, "tts", None)
    queues = (getattr(tts, "tts_audio_queue", None), getattr(tts, "tts_text_queue", None))
    rate = getattr(conn, "audio_rate_controller", None)
    return (consent.blocked(conn) or portal_voice.holds(conn) or story_mode.active(conn) or playback_active(conn)
            or getattr(conn, "client_is_speaking", False) or getattr(conn, "calling", False)
            or getattr(rate, "queue", None) or any(queue is not None and not queue.empty() for queue in queues))


class OtaTextMessageHandler(TextMessageHandler):
    @property
    def message_type(self):
        return TextMessageType.OTA

    async def handle(self, conn, msg_json):
        store = getattr(conn, "ota_store", None)
        if store is None:
            return

        from core.ota.release import version_tuple

        op = msg_json.get("op")
        offer_id = msg_json.get("offer_id")
        if not isinstance(offer_id, str) or not consent.OFFER_ID.fullmatch(offer_id):
            return
        verified = getattr(conn, "ota_verified", False) is True
        if op == "end":
            if verified and (active := consent.current(conn)) and active.offer_id == offer_id:
                consent.end(conn, active)
            return
        action, version = msg_json.get("action"), msg_json.get("version")
        if op != "begin" or action not in ("install", "rollback") or version_tuple(version) is None:
            return
        device = households.normalize(conn.device_id)
        if not verified or _busy(conn):
            await consent.send(conn, "busy", offer_id)
            return
        try:
            if not await store.workers.run(store.known, device):
                await consent.send(conn, "busy", offer_id)
                return
            if action == "install":
                assignment = await store.workers.run(store.assignment, device)
                if not assignment or assignment["manifest"].split("\n")[3] != version or _busy(conn):
                    await consent.send(conn, "busy", offer_id)
                    return
        except OtaBusy:
            await consent.send(conn, "busy", offer_id)
            return
        if _busy(conn):
            await consent.send(conn, "busy", offer_id)
            return
        session = consent.begin(conn, offer_id)
        try:
            await consent.send(conn, "ready", offer_id)
        except BaseException:
            consent.end(conn, session)
            raise
