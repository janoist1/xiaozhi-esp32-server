"""Offline tests for core/utils/spoken_history.py: after an abort the LLM history keeps what was said."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.utils import spoken_history
from core.utils.dialogue import Dialogue, Message
from core.utils.spoken_history import INTERRUPTED

STORY = ("🙂 Egyszer volt, hol nem volt, élt egy kis csillag, Pici. Minden este ő ragyogott a legfényesebben. "
         "Egy nap leesett az égből. A rét virágai segítettek neki. Végül hazarepült. "
         "Itt a vége, fuss el véle!")


def make_conn(*messages, sid="s1", speaking=True):
    dialogue = Dialogue()
    dialogue.put(Message(role="system", content="prompt"))
    for m in messages:
        dialogue.put(m)
    return SimpleNamespace(dialogue=dialogue, sentence_id=sid, client_is_speaking=speaking)


def say(conn, *texts):
    for text in texts:
        spoken_history.spoken(conn, text)


def contents(conn):
    return [(m.role, m.content) for m in conn.dialogue.dialogue]


class SpokenHistoryTests(unittest.TestCase):
    def test_story_cut_after_played_sentences(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.",
            "Minden este ő ragyogott a legfényesebben.")
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content,
                         "Egyszer volt, hol nem volt, élt egy kis csillag, Pici. "
                         "Minden este ő ragyogott a legfényesebben. " + INTERRUPTED)

    def test_fully_played_reply_is_kept(self):
        c = make_conn(Message(role="user", content="Hány óra?"), Message(role="assistant", content="😊 Három óra van."))
        say(c, "Három óra van.")
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content, "😊 Három óra van.")

    def test_not_speaking_leaves_history_alone(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY),
                      speaking=False)
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content, STORY)

    def test_tool_turn_keeps_preamble_and_tool_messages(self):
        c = make_conn(
            Message(role="user", content="Milyen idő lesz holnap?"),
            Message(role="assistant", content="Megnézem."),
            Message(role="assistant", tool_calls=[{"id": "t1", "function": {"name": "weather"}}]),
            Message(role="tool", content='{"temp": 20}', tool_call_id="t1"),
            Message(role="assistant", content="Holnap napos idő lesz. Délután húsz fok."),
        )
        say(c, "Megnézem.", "Holnap napos idő lesz.")
        spoken_history.on_abort(c)
        self.assertEqual(contents(c)[2:], [
            ("assistant", "Megnézem."),
            ("assistant", None),
            ("tool", '{"temp": 20}'),
            ("assistant", "Holnap napos idő lesz. " + INTERRUPTED),
        ])

    def test_tool_turn_cut_during_preamble(self):
        c = make_conn(
            Message(role="user", content="Milyen idő lesz?"),
            Message(role="assistant", content="Mindjárt megnézem. Egy pillanat."),
            Message(role="assistant", tool_calls=[{"id": "t1"}]),
            Message(role="tool", content="x", tool_call_id="t1"),
            Message(role="assistant", content="Napos lesz."),
        )
        say(c, "Mindjárt megnézem.")
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[2].content, "Mindjárt megnézem. " + INTERRUPTED)
        self.assertEqual(c.dialogue.dialogue[5].content, INTERRUPTED)
        self.assertEqual(c.dialogue.dialogue[3].tool_calls, [{"id": "t1"}])

    def test_reply_stored_after_the_abort(self):
        # The LLM was still streaming: the cancelled branch stores the generated text later.
        c = make_conn(Message(role="user", content="Mesélj!"))
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        spoken_history.on_abort(c)
        c.dialogue.put(Message(role="assistant", content=STORY))
        spoken_history.after_put(c, "s1")
        self.assertEqual(c.dialogue.dialogue[-1].content,
                         "Egyszer volt, hol nem volt, élt egy kis csillag, Pici. " + INTERRUPTED)

    def test_after_put_without_abort_does_nothing(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        spoken_history.after_put(c, "s1")
        self.assertEqual(c.dialogue.dialogue[-1].content, STORY)

    def test_filler_not_in_history_is_skipped(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        say(c, "Hmm, várj egy kicsit.", "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content,
                         "Egyszer volt, hol nem volt, élt egy kis csillag, Pici. " + INTERRUPTED)

    def test_nothing_said_yet(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content, INTERRUPTED)

    def test_old_turn_sentences_do_not_count(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        c.sentence_id = "s2"  # a new turn started, nothing of it was said
        spoken_history.on_abort(c)
        self.assertEqual(c.dialogue.dialogue[-1].content, INTERRUPTED)

    def test_earlier_turns_and_repeated_aborts(self):
        c = make_conn(Message(role="user", content="Szia"), Message(role="assistant", content="Szia! Mi újság?"),
                      Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        spoken_history.on_abort(c)
        spoken_history.on_abort(c)
        spoken_history.after_put(c, "s1")
        self.assertEqual(c.dialogue.dialogue[2].content, "Szia! Mi újság?")
        self.assertEqual(c.dialogue.dialogue[-1].content.count(INTERRUPTED), 1)

    def test_llm_messages_carry_the_cut_text(self):
        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        spoken_history.on_abort(c)
        sent = c.dialogue.get_llm_dialogue()
        self.assertTrue(sent[-1]["content"].endswith(INTERRUPTED))
        self.assertNotIn("fuss el véle", str(sent))


class AbortHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_abort_message_cuts_history(self):
        from core.handle.abortHandle import handleAbortMessage

        c = make_conn(Message(role="user", content="Mesélj!"), Message(role="assistant", content=STORY))
        c.__dict__.update(logger=Mock(), session_id="x", websocket=SimpleNamespace(send=AsyncMock()),
                          clear_queues=Mock(), clearSpeakStatus=Mock(), close_after_chat=False)
        say(c, "Egyszer volt, hol nem volt, élt egy kis csillag, Pici.")
        await handleAbortMessage(c)
        self.assertEqual(c.dialogue.dialogue[-1].content,
                         "Egyszer volt, hol nem volt, élt egy kis csillag, Pici. " + INTERRUPTED)
        c.clearSpeakStatus.assert_called_once()


if __name__ == "__main__":
    unittest.main()
