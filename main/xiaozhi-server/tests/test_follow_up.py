"""Offline tests for the silence follow-up question (core/utils/follow_up.py)."""

import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module

fu = load_module("follow_up", "ai_follow_up")


def conn(**kw):
    c = SimpleNamespace(client_is_speaking=False, close_after_chat=False, last_activity_time=0.0,
                        ai_follow_up=None, logger=Mock())
    c.__dict__.update(kw)
    return c


class DueTests(unittest.TestCase):
    def armed(self, **kw):
        c = conn(**kw)
        with patch.object(fu, "_now_ms", return_value=1000.0):
            self.assertTrue(fu.arm(c, "  Hány   éves vagy? ", 4000))
        return c

    def test_fires_once_after_quiet_period(self):
        c = self.armed(last_activity_time=2000.0)  # reply audio sent until t=2000
        self.assertIsNone(fu.due(c, False, now=5999.0))
        self.assertEqual(fu.due(c, False, now=6000.0), "Hány éves vagy?")
        self.assertIsNone(fu.due(c, False, now=7000.0))

    def test_waits_while_speaking(self):
        c = self.armed(client_is_speaking=True)
        self.assertIsNone(fu.due(c, False, now=9000.0))
        self.assertIsNotNone(c.ai_follow_up)
        c.client_is_speaking = False
        self.assertEqual(fu.due(c, False, now=9000.0), "Hány éves vagy?")

    def test_voice_exit_and_expiry_drop_it(self):
        c = self.armed()
        self.assertIsNone(fu.due(c, True, now=1100.0))
        self.assertIsNone(c.ai_follow_up)
        c = self.armed(close_after_chat=True)
        self.assertIsNone(fu.due(c, False, now=9000.0))
        self.assertIsNone(c.ai_follow_up)
        c = self.armed(client_is_speaking=True)
        self.assertIsNone(fu.due(c, False, now=1000.0 + fu.EXPIRE_MS + 1))
        self.assertIsNone(c.ai_follow_up)

    def test_empty_question_disarms(self):
        c = self.armed()
        self.assertFalse(fu.arm(c, "   "))
        self.assertIsNone(c.ai_follow_up)
        self.assertIsNone(fu.due(conn(), False, now=1.0))


class Msg:
    def __init__(self, role, content=None, tool_calls=None, **_):
        self.role, self.content, self.tool_calls = role, content, tool_calls


class CheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_speaks_and_extends_dialogue(self):
        send = AsyncMock()
        dto = SimpleNamespace(ContentType=SimpleNamespace(ACTION="a", TEXT="t"),
                              SentenceType=SimpleNamespace(FIRST="f", LAST="l"),
                              TTSMessageDTO=lambda *a: a)
        modules = {
            "core.handle.sendAudioHandle": SimpleNamespace(send_tts_message=send),
            "core.providers.tts.dto.dto": dto,
            "core.utils.dialogue": SimpleNamespace(Message=Msg),
        }
        turns = [Msg("user", "Én Peti vagyok."), Msg("assistant", "Szia, Peti!")]
        c = conn(tts=Mock(), dialogue=SimpleNamespace(dialogue=turns, put=turns.append), client_abort=True)
        with patch.object(fu, "_now_ms", return_value=0.0):
            fu.arm(c, "Hány éves vagy?", 1000)
        with patch.dict(sys.modules, modules), patch.object(fu, "_now_ms", return_value=5000.0):
            await fu.check(c, False)
            await fu.check(c, False)  # only once
        send.assert_awaited_once_with(c, "start")
        self.assertTrue(c.client_is_speaking)
        self.assertFalse(c.client_abort)
        c.tts.tts_one_sentence.assert_called_once_with(c, "t", content_detail="Hány éves vagy?")
        self.assertEqual(turns[-1].content, "Szia, Peti! Hány éves vagy?")
        self.assertEqual(len(turns), 2)


if __name__ == "__main__":
    unittest.main()
