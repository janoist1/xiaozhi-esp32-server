"""Offline handler tests (core/handle/textHandler/listenMessageHandler.py). Run: python -m pytest tests/test_proactive.py"""
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module

sys.dont_write_bytecode = True


def module(**items):
    stub = ModuleType("stub")
    vars(stub).update(items)
    return stub


departures = AsyncMock()
start_chat, report, stt, tts = AsyncMock(), Mock(), AsyncMock(), AsyncMock()
stubs = {
    "core.utils.dialogue": module(Message=SimpleNamespace),
    "core.providers.asr.dto.dto": module(InterfaceType=None),
    "core.handle.receiveAudioHandle": module(startToChat=start_chat),
    "core.handle.reportHandle": module(enqueue_asr_report=report),
    "core.handle.sendAudioHandle": module(send_stt_message=stt, send_tts_message=tts),
    "core.handle.textMessageHandler": module(TextMessageHandler=object),
    "core.handle.textMessageType": module(TextMessageType=None),
    "core.utils.util": module(remove_punctuation_and_length=lambda s: (len(s), s)),
    "core.providers.tts.dto.dto": module(
        ContentType=module(TEXT="text", ACTION="action"),
        TTSMessageDTO=lambda *a, **k: a or k,
        SentenceType=module(FIRST="first", LAST="last")),
    "plugins_func.functions.get_departures": module(get_scheduled_departures=departures),
    "plugins_func.functions.departures_core": module(departure_announcement_row=lambda rows: rows[0]),
}
with patch.dict(sys.modules, stubs):
    handler = load_module("listenMessageHandler")

TAG = "[proactive]menetrend"
ROW = "Deák Ferenc tér: 15 (Boráros tér felé) 4 perc múlva [élő]."
LINE = "A tizenötös busz négy perc múlva jön."


@patch.dict(sys.modules, stubs)
class Detect(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for mock in (departures, start_chat, report, stt, tts):
            mock.reset_mock(side_effect=True, return_value=True)
        self.conn = Mock(close=AsyncMock(), client_abort=False, close_after_chat=False,
                         config={"wakeup_words": []}, common_config=None,
                         headers={"device-id": "test-device"}, session_id="test")
        self.conn.stop_event.is_set.return_value = False
        self.conn.llm.response.return_value = [LINE[:4], LINE[4:]]
        departures.return_value = (False, [ROW, "second departure"])

    async def detect(self, text):
        await handler.ListenTextMessageHandler().handle(
            self.conn, {"type": "listen", "state": "detect", "text": text})
        if text.startswith("[proactive]"):
            for mock in (start_chat, report, stt, self.conn.dialogue.put):
                mock.assert_not_called()

    def silent(self):
        tts.assert_not_called()
        self.conn.tts.tts_one_sentence.assert_not_called()
        self.conn.tts.tts_text_queue.put.assert_not_called()
        self.assertEqual(self.conn.close.await_count, 1)

    async def test_filtered_announcement(self):
        await self.detect(TAG + " stop=Deák Ferenc tér route=15")
        c = self.conn
        departures.assert_awaited_once_with(c.config, "test-device", stop="Deák Ferenc tér", route="15")
        self.assertEqual(c.llm.response.call_args.args[1][-1]["content"], ROW)
        tts.assert_awaited_once_with(c, "start")
        c.tts.store_tts_text.assert_called_once_with(c.sentence_id, LINE)
        c.tts.tts_one_sentence.assert_called_once_with(c, "text", content_detail=LINE)
        self.assertEqual([call.args[0] for call in c.tts.tts_text_queue.put.call_args_list],
                         [(c.sentence_id, phase, "action") for phase in ("first", "last")])
        self.assertTrue(c.close_after_chat)
        c.close.assert_not_called()  # audio worker owns LAST and close

    async def test_unfiltered_now(self):
        departures.return_value = (False, ["Astoria: 7 most [menetrend szerint]."])
        self.conn.llm.response.return_value = ["A hetes most indul."]
        await self.detect(TAG)
        departures.assert_awaited_once_with(self.conn.config, "test-device")
        self.assertTrue(self.conn.close_after_chat)

    def test_filters(self):
        parse = handler._proactive_filters
        self.assertIsNone(parse("menetrend"))
        self.assertEqual(parse(TAG + " route=4-6 stop=Széll Kálmán tér"),
                         {"route": "4-6", "stop": "Széll Kálmán tér"})
        self.assertEqual(parse(TAG + " stop=" + "a"*43), {"stop": "a"*43})
        self.assertIsNone(parse(TAG + " stop=" + "á"*22))

    async def test_malformed(self):
        for text in ("[proactive]", "[proactive]other", TAG + "x", TAG + " stop=",
                     TAG + " route=7 route=8", TAG + " stop=A extra=1", TAG + " stop=A\nB",
                     TAG + ' stop="A"', TAG + " stray", TAG + " route==7"):
            self.conn.close.reset_mock()
            await self.detect(text)
            self.silent()
        departures.assert_not_called()

    async def test_no_matching_fresh_departure(self):
        for result in (None, (False, []), (True, [ROW]), (True, [])):
            self.conn.close.reset_mock()
            departures.return_value = result
            await self.detect(TAG)
            self.silent()
        self.conn.llm.response.assert_not_called()

    async def test_provider_failure(self):
        for mock in (departures, self.conn.llm.response, tts):
            self.conn.close.reset_mock()
            mock.side_effect = TimeoutError()
            await self.detect(TAG)
            mock.side_effect = None
            self.conn.close.assert_awaited_once()
            self.conn.tts.tts_one_sentence.assert_not_called()

    async def test_bad_output(self):
        for reply in ("", LINE + " Szia.", TAG, "Elfogyott a keret.", "A 15-ös 4 perc múlva jön.",
                      "Most nem tudok válaszolni.", "A busz most indul.", "a"*141 + LINE):
            self.conn.close.reset_mock()
            self.conn.llm.response.return_value = [reply]
            await self.detect(TAG)
            self.silent()

    async def test_letter_line_label_ok(self):
        self.assertIsNotNone(handler._announcement(
            SimpleNamespace(llm=SimpleNamespace(response=lambda *_: ["Az M2-es most indul a Déli pályaudvar felé."]),
                            session_id="s", logger=Mock()), "M2 (Déli pályaudvar felé) most [élő]"))

    async def test_unavailable_tts(self):
        self.conn.tts = None
        with patch.object(handler.asyncio, "sleep", new=AsyncMock()):
            await self.detect(TAG)
        tts.assert_not_called()
        self.conn.llm.response.assert_not_called()
        self.conn.close.assert_awaited_once()

    async def test_aborted_before_speech(self):
        self.conn.client_abort = True
        await self.detect(TAG)
        self.silent()

    async def test_normal_paths(self):
        await self.detect("Szia")
        start_chat.assert_awaited_once_with(self.conn, "Szia")
        await self.detect("[device_call]Helló")
        stt.assert_awaited_once_with(self.conn, "Helló")
        self.conn.dialogue.put.assert_called_once()
        departures.assert_not_called()


if __name__ == "__main__":
    unittest.main()
