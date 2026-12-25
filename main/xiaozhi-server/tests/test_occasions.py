"""Special days are brought up once and remembered as done: core/occasions.py in the real chat(), with a set clock and a file of its own."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from core.kids import listener as who
from core.utils import humor, spoken_history
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import talk  # noqa: F401 (fixture)
from tests.test_kids_modes import conn, live  # noqa: F401 (fixtures)
from tests.test_learning_lesson import HOME, heard as voice

WISH = "Boldog új évet kívánok!"
NOTE = "do this once"


class Home:
    """One robot on a set day. wake(): a new connection; restart(): the server has forgotten everything but its files."""

    def __init__(self, talk, monkeypatch, path):  # noqa: F811
        self.real, self.board, self._say = talk
        self.module = type(self.real).chat.__globals__["occasions"]
        self.path, self.now, self.speaker = path, datetime(2027, 1, 1, 10), None
        home = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return home.now
        monkeypatch.setattr(self.module, "datetime", Clock)
        monkeypatch.setattr(self.module, "time", NS(time=lambda: home.now.timestamp()))
        monkeypatch.setattr(humor, "_identity", lambda conn_, name="humor.json": ("robot", path.parent / name))
        self.restart()

    def wake(self):
        self.module.cut(self.real)
        self.flush()
        self.real.dialogue.dialogue.clear()
        self.real.occasion, self.real.occasion_unsaid, self.real._spoken_turn = None, 0, None
        self.real.kids_person = self.real.kids_group = self.real.kids_question = None

    def restart(self):
        self.wake()
        self.module._files.clear()

    def flush(self):
        self.module._writer.submit(int).result()

    def chat(self, text, *answers, cut=False, spoken=None):
        """One turn. spoken: the captions that went out, else the whole answer. Returns the changing part of the first request."""
        self.real.client_abort = False
        self._say(text, *(answers or ("Jó!",)))
        for caption in spoken if spoken is not None else [a for a in answers if isinstance(a, str)] or ["Jó!"]:
            spoken_history.spoken(self.real, caption)
        if cut:
            self.module.cut(self.real)
        else:
            self.module.finished(self.real, self.real.sentence_id)
        self.flush()
        return self.asked()

    def asked(self, call=0):
        calls = self.real.llm.response_with_functions.call_args_list
        if not calls:
            return ""
        messages = calls[call].args[1]
        assert messages[0]["content"] == "static"  # The cached part never changes.
        return messages[-1]["content"]

    def records(self):
        return next(iter(json.loads(self.path.read_text()).values()), {}) if self.path.exists() else {}

    def member(self, name, *facts, source="introduced"):
        for fact in facts or ("",):
            self.real.services.family.remember(HOME, name, "", None, fact, source)


@pytest.fixture
def home(talk, monkeypatch, tmp_path):  # noqa: F811
    return Home(talk, monkeypatch, tmp_path / "occasions.json")


# --- Once ----------------------------------------------------------------------------------------------------------------

def test_said_once_whatever_comes_after(home):
    assert NOTE in home.chat("Szia!", f"Szia! {WISH}")
    assert home.records()["new_year"]["done"] is True
    later = home.chat("Mi újság?")
    assert NOTE not in later and "already wished" in later
    home.wake()
    assert NOTE not in home.chat("Szia, Robi!")
    home.restart()
    assert NOTE not in home.chat("Szia, Robi!")
    assert "already wished" in home.chat("Ma van újév napja?")


def test_the_next_day_and_the_next_year(home):
    home.chat("Szia!", WISH)
    home.now = datetime(2027, 1, 2, 9)
    home.wake()
    assert "occasion" not in home.chat("Szia!")
    home.now = datetime(2028, 1, 1, 9)
    home.restart()
    assert NOTE in home.chat("Szia!", WISH)
    assert home.records()["new_year"]["day"] == "2028-01-01"


def test_an_ordinary_day_touches_no_file(home):
    home.now = datetime(2027, 3, 9, 16)
    assert "occasion" not in home.chat("Szia!") and not home.path.exists()


def test_offered_is_not_said(home):
    for _ in range(3):
        assert NOTE in home.chat("Szia!", "Szia!")
        assert not home.records()["new_year"]["done"]
    assert NOTE not in home.chat("Szia!", "Szia!")  # The model does not want to: no nagging in this conversation.
    home.wake()
    assert NOTE in home.chat("Szia!", f"Szia! {WISH}") and home.records()["new_year"]["done"]


def test_a_model_that_greets_without_the_note(home, monkeypatch):
    monkeypatch.setattr(home.module, "_suitable", lambda *_: False)
    assert NOTE not in home.chat("Boldog új évet!", "Neked is boldog új évet!")
    monkeypatch.undo()
    assert home.records()["new_year"]["done"]
    monkeypatch.setattr(home.module, "_suitable", lambda *_: True)
    assert NOTE not in home.chat("Szia!")


# --- Cut off -------------------------------------------------------------------------------------------------------------

def test_cut_off_at_its_start_gets_one_more_try(home):
    assert NOTE in home.chat("Szia!", f"Szia! {WISH}", cut=True, spoken=["Szia!", WISH])
    home.restart()
    assert NOTE in home.chat("Szia!", f"Szia! {WISH}", cut=True, spoken=["Szia!", WISH])
    home.restart()
    assert NOTE not in home.chat("Szia!") and NOTE not in home.chat("Itt vagy?")


def test_cut_off_after_it_was_said(home):
    home.chat("Szia!", f"{WISH} Mit játsszunk ma?", cut=True, spoken=[WISH, "Mit játsszunk ma?"])
    assert home.records()["new_year"]["done"]


def test_cut_off_before_it_began_is_no_try(home):
    for _ in range(4):
        assert NOTE in home.chat("Miért kék az ég?", f"A fény miatt. {WISH}", cut=True, spoken=["A fény miatt."])
        home.wake()


def test_the_server_dies_in_the_middle(home):
    for expected in (True, True, False):
        home.real.client_abort = False
        home._say("Szia!", WISH)
        assert (NOTE in home.asked()) is expected
        home.real.occasion = None  # Nobody could write down how it ended.
        home.restart()


# --- Not in front of anything else ---------------------------------------------------------------------------------------

def test_the_request_comes_first(home):
    asked = home.chat("Miért kék az ég?")
    assert asked.index("First answer what was said") < asked.index(NOTE)


@pytest.mark.parametrize("text", ["Jó éjszakát!", "Álmos vagyok.", "Hány óra van?", "Mesélj egy mesét!", "Viszlát!"])
def test_not_with_these_sentences(home, text):
    assert NOTE not in home.chat(text)


def test_not_in_a_tale_a_lesson_or_a_question(home):
    for name, value in (("lesson", NS()), ("story_active", True), ("kids_story", NS(request="")), ("kids_question", NS()), ("active_riddle", NS(expired=False, kind="word", over=False))):
        before = getattr(home.real, name, None)
        setattr(home.real, name, value)
        assert not home.module._suitable(home.real, "Szia!"), name
        setattr(home.real, name, before)
    assert home.module._suitable(home.real, "Szia!")


def test_a_mode_that_the_model_starts(home):
    home.chat("Játsszunk valamit, mondjuk amőbát!", [("start_mode", dict(kind="tictactoe"))], spoken=[])
    assert not home.records().get("new_year", {}).get("done")
    assert not home.module.note(home.real, home.real.sentence_id)


def test_not_asked_again_after_a_tool(home):
    message = lambda role, text: NS(role=role, content=text)  # noqa: E731
    home.real.client_abort = False
    home.module.begin(home.real, "s", "Szia!")
    assert NOTE in home.module.note(home.real, "s", [message("user", "Szia!")])
    after = home.module.note(home.real, "s", [message("user", "Szia!"), message("assistant", WISH), message("tool", "{}")])
    assert NOTE not in after and "already wished" in after
    assert home.module.note(home.real, "another") == ""


# --- Birthdays -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fact, found", [
    ("május 3-án van a születésnapja", (5, 3)), ("születésnapja: május 3.", (5, 3)), ("2019. május 3-án született", (5, 3)), ("szülinapja május harmadikán van", (5, 3)),
    ("Peti szülinapja december 21-én van", (12, 21)), ("január elsején született", (1, 1)), ("születésnapja máj. 13", (5, 13)), ("a születésnapja 05.03.", (5, 3)),
    ("február 29-én született", (2, 29)), ("születésnapja november huszonegyedike", (11, 21)),
    ("a húga május 3-án született", None), ("Anna szülinapja május 3.", None), ("májusban született", None), ("névnapja május 3.", None), ("május 3-án kirándultak", None),
    ("február 30-án született", None), ("szereti a szülinapokat", None), ("született 2019-ben", None), ("születésnapja május 3. vagy 4.", None)])
def test_the_day_in_a_fact(home, fact, found):
    assert home.module.birthday(fact, "Peti") == found


def test_the_child_is_known(home):
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án van a születésnapja")
    asked = home.chat("Szia, Peti vagyok!", "Szia, Peti! Boldog születésnapot!")
    assert NOTE in asked and "Boldog születésnapot, Peti!" in asked and "how old" in asked
    assert "Peti" not in home.path.read_text()
    home.restart()
    assert NOTE not in home.chat("Szia!") and NOTE not in home.chat("Peti vagyok!")


def test_nobody_knows_who_is_speaking(home):
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án van a születésnapja")
    asked = home.chat("Szia!", "Szia! Úgy tudom, ma van Peti születésnapja, boldog születésnapot neki!")
    assert NOTE in asked and "You do not know who is speaking" in asked
    assert NOTE not in home.chat("Mi újság?")
    home.wake()
    assert "who is speaking with you" in home.chat("Szia, Peti vagyok!", "Szia, Peti! Boldog születésnapot!")
    home.wake()
    assert NOTE not in home.chat("Szia!") and NOTE not in home.chat("Szia, Peti vagyok!")


def test_two_children(home):
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án született")
    home.member("Anna", "május 3-án született")
    home.member("Zsófi", "június 1-jén született")
    assert '"Boldog születésnapot, Anna!"' in home.chat("Szia, Anna vagyok!", "Boldog születésnapot, Anna!")
    home.wake()
    assert '"Boldog születésnapot, Peti!"' in home.chat("Szia, Peti vagyok!", "Boldog születésnapot, Peti!")
    home.wake()
    asked = home.chat("Szia, Zsófi vagyok!")
    assert NOTE not in asked and "Zsófi" not in asked


def test_another_child_is_not_congratulated(home):
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án született")
    home.member("Zsófi")
    asked = home.chat("Szia, Zsófi vagyok!", "Szia, Zsófi!")
    assert "You do not know who is speaking" in asked and '"Boldog születésnapot' not in asked


def test_who_speaks(home):
    known, group = who.Person("Peti", introduced=True, sure=True), NS()
    home.real.config["voiceprint_local"] = {"enabled": True}
    for person, speaker, several, expected in (
            (None, None, None, ""), (known, None, None, "Peti"), (known, None, group, ""), (known, voice("Anna"), None, ""), (known, voice("Peti"), None, "Peti"),
            (None, voice("Anna"), None, "Anna"), (None, voice("Anna", "probable"), None, ""), (who.Person("Peti"), None, None, ""),
            (who.Person("Peti", introduced=True, sure=True, other=True), None, None, "")):
        home.real.kids_person, home.real.kids_group = person, several
        assert home.module._speaker(home.real, home.real.services, speaker) == expected, (person, speaker, several)


def test_hearsay_is_no_birthday(home):
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án született", source="heard")
    home.member("Anna")
    home.member("Anna", "május 3-án született", source="heard")
    assert "occasion" not in home.chat("Szia!")


# --- Steps ---------------------------------------------------------------------------------------------------------------

@pytest.fixture
def show(home, monkeypatch):
    m = home.module
    monkeypatch.setitem(m.FIXED, (1, 1), (m.Occasion("show", "the day of the show", (m.Step("FIRST", (r"\bhozzatok",)), m.Step("SECOND", (r"\bvilagit",))), "The show is over."),))
    return home


def test_a_second_wake_up_goes_on(show):
    asked = show.chat("Szia!", "Hozzátok ide a táskákat!")
    assert "FIRST" in asked and "already begun" not in asked
    show.restart()
    asked = show.chat("Itt vannak!", "Nézzétek, világít!")
    assert "SECOND" in asked and "FIRST" not in asked and "already begun" in asked
    show.wake()
    assert NOTE not in show.chat("Szia!") and show.records()["show"]["done"]


def test_a_step_does_not_wait_for_ever(show):
    show.chat("Szia!", "Hozzátok ide a táskákat!")
    show.now += timedelta(seconds=show.module.KEEP + 60)
    show.wake()
    assert NOTE not in show.chat("Szia!")


# --- Files ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["{", "[]", '{"robot|home": {"new_year": {"day": "2027-01-01"}}}', '{"a": 1}'])
def test_an_unreadable_file_means_silence(home, raw):
    home.path.write_text(raw)
    asked = home.chat("Szia!", WISH)
    assert NOTE not in asked and "Do not begin with it" in asked
    assert home.path.read_text() == raw


def test_a_file_that_cannot_be_written_means_silence(home, monkeypatch):
    def full(*_):
        raise OSError("disk")
    monkeypatch.setattr(humor, "atomic_json", full)
    assert NOTE not in home.chat("Szia!")
    monkeypatch.undo()


def test_the_public_demo_has_none(home, monkeypatch):
    monkeypatch.setattr(humor, "_identity", lambda *_: ("demo:1", None))
    assert "occasion" not in home.chat("Szia!") and not home.path.exists()


def test_nothing_personal_in_the_log(home, caplog):
    caplog.set_level("DEBUG")
    home.now = datetime(2027, 5, 3, 15)
    home.member("Peti", "május 3-án született")
    home.chat("Szia, Peti vagyok!", "Boldog születésnapot, Peti!")
    lines = [r.getMessage() for r in caplog.records if "ccasion" in r.getMessage() or r.name == "core.occasions"]
    assert lines and not any("Peti" in line or "boldog" in line.lower() for line in lines)
