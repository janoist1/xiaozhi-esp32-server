"""When the model could start before the end of a turn: simulated speech with a fake clock, as in test_patient_listening. No model is called."""
import copy
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from core import early_start
from tests.test_kids_alive import memory
from tests.test_patient_listening import ASKED, LESSON, connection, dog, listen


ASKS_SOMEBODY = type("MemoryProvider", (), {"__module__": "core.providers.memory.mem0ai.mem0ai"})()


def talk(**known):
    return connection(**{"voiceprint_provider": None, "intent_type": "function_call", "memory": None, "client_is_speaking": False, "need_bind": False, "close_after_chat": False, **known})


def line(conn, *speech, **known):
    turn = listen(conn, *speech, **known)
    said = [c.args[0] for c in turn.stream.logger.info.call_args_list if c.args[0].startswith("early start")]
    assert len(said) <= 1 and not any("not watched" in c.args[0] for c in turn.stream.logger.warning.call_args_list)
    return said[0] if said else ""


def test_a_kept_start_says_how_much_earlier_it_was():
    assert line(talk(), (0.2, 1, "Tegnap elestem.")) == "early start (not made): 1 possible, the last one kept, 1.16 s earlier"
    assert line(talk(), (0.2, 1, "Mesélj valamit!")) == "early start (not made): 1 possible, the last one kept, 0.76 s earlier"


def test_a_child_who_goes_on_drops_it():
    assert "2 possible, the last one kept, 1.16 s" in line(talk(), (0.2, 1, "Tegnap elestem."), (2, 2.6, "Láttam egy sünit."))
    assert "2 possible, none kept" in line(talk(), (0.2, 1, "Tegnap elestem."), (2, 2.6, "Láttam egy sünit."), (3.6, 4.2, "A kertben."))  # Never a third.


@pytest.mark.parametrize("text", ["", "Mesélj egy", "Várj!", "Robi,", "Halkabban!"])
def test_no_start_where_the_text_is_not_whole(text):
    assert line(talk(), (0.2, 1, text)) == ""


@pytest.mark.parametrize("why, known", {
    "game": dict(game=dog()), "lesson": dict(lesson=LESSON, said="Szuper!"), "tale": dict(story_active=True), "memory": dict(memory=ASKS_SOMEBODY),
    "question": dict(kids_question=NS(expired=False)), "speaking": dict(client_is_speaking=True), "mode": dict(intent_type="nointent"),
}.items())
def test_what_is_no_plain_talk(why, known):
    assert early_start.plain(talk(**known), "Láttam egy macskát.") == why


def test_voice_identity_stands_in_the_way_only_when_somebody_can_be_recognised():
    voices = NS(profiles=NS(centroids={"other": {"Anna": 1}}))
    conn = talk(config=dict(voiceprint_local=dict(enabled=True)), services=NS(voice=voices), voice_household="home")
    assert early_start.plain(conn, "Láttam egy macskát.") == ""
    conn.voice_enrollment = object()
    assert early_start.plain(conn, "Láttam egy macskát.") == "voice"
    conn.voice_enrollment, voices.profiles.centroids["home"] = None, {"Anna": 1}
    assert early_start.plain(conn, "Láttam egy macskát.") == "voice"
    del conn.voice_household, voices.profiles.centroids["home"]
    assert early_start.plain(conn, "Láttam egy macskát.") == "voice"


def test_goodbye_and_our_own_games_are_not_plain_talk():
    assert early_start.plain(talk(), "Viszlát!") == "closing"
    assert early_start.plain(talk(), "Kérek egy találós kérdést!") == "routed"
    assert early_start.plain(talk(said=ASKED), "Láttam egy macskát.") == ""


def test_looking_changes_nothing():
    for conn in (talk(), talk(game=dog()), talk(game=memory())):
        before = copy.copy(vars(conn))
        with patch("core.kids.lines.Lines.draw", side_effect=AssertionError):
            for text in ("Tegnap elestem.", "Kérek egy találós kérdést!", "Nem tudom."):
                early_start.plain(conn, text)
        assert vars(conn) == before


def test_the_line_has_no_words_and_a_fault_never_blocks_the_turn():
    assert "elestem" not in line(talk(), (0.2, 1, "Tegnap elestem."))
    with patch.object(early_start, "plain", side_effect=RuntimeError("private")):
        turn = listen(talk(), (0.2, 1, "Tegnap elestem."))
    assert turn.text == "Tegnap elestem." and all("private" not in str(c) for c in turn.stream.logger.warning.call_args_list)


def test_what_the_server_answers_itself_needs_no_start():
    for own, said in ((True, "possible, but not plain talk: local"), (False, "the last one kept")):
        with patch.object(early_start, "_local", return_value=own), patch.object(early_start, "start") as start:
            conn = talk()
            assert said in line(conn, (0.2, 1, "Tegnap elestem.")).replace("the last one kept, 1.16 s earlier, but", "possible, but")
            watch = early_start.Watch(on=True)
            watch.tick(conn, "Hány óra van?", True, "complete", 0, 1)
            assert (watch.why, start.called) == (("local", False) if own else ("", True))
            assert early_start.plain(conn, "Hány óra van?") == ""  # The repair joins it like any other talk.
