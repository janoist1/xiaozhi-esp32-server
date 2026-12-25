"""What a family without an open board hears about it. No provider, robot or network; the clock is set by the test."""
import asyncio
import json
import re
import time
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import pytest

from core import board
from core.board import assignment
from core.board.links import Links
from core.kids import MODES, board_offer, boards, chess, entry, games, group, lines, quiz, routines
from core.utils import follow_up, humor, spoken_history, textUtils
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import talk  # noqa: F401 (fixture)
from tests.test_kids_chess import service, table  # noqa: F401 (fixtures)
from tests.test_kids_modes import HOME, conn, live, shown  # noqa: F401 (fixtures)

DAY = 24 * 3600
NOON = datetime(2027, 3, 9, 12).timestamp()


REFUSALS = ("Nem akarok már játszani.", "Már nem akarok memóriázni.", "Mégse kérem a memóriát.", "Hagyjuk a memóriát!", "Nem kell a memória.", "Ne játsszunk!", "Most nem játszunk.",
            "Mindegy, hagyjuk.", "Nem érdekes, hagyjuk.", "Már nem kell.", "Mégse, inkább rajzolok.", "Nem kell, köszi, megyek vacsorázni.", "Unom.")
SOMETHING_ELSE = ("Játsszunk mást!", "Valami mást szeretnék.", "Jó, akkor mást csinálok.", "Tablet nélkül játsszunk!", "Rajzolj egy cicát!", "Játssz zenét!", "Megyek aludni.",
                  "Megyek vacsorázni.", "Elmegyek a nagyihoz.", "Elfáradtam.", "Álmos vagyok.", "Sziasztok, megyünk!", "Nem működik, akkor ne.", "Nem találom, nem baj.",
                  "Nincs tablet.", "Nincs tabletünk.", "Ne várj!", "Ne kezdd el!", "Még nem akarok játszani.", "Nem megy, nem akarom.", "Nem memóriát, valami mást!", "Nem memóriát szeretnék!",
                  "Nem tudom, hogy kell, hagyjuk!", "Nem, a memóriát hagyjuk!", "Nem. Amőbát!", "Nem. Memóriát se!")
KEEPS = ("Hol van a tablet?", "Nem találom a tabletet!", "Nem találom, keresem!", "Nem tudom, hol van a telefon.", "Mindjárt jövök!", "Mindjárt!", "Kérjük a táblát!", "Még nem nyílt ki.",
         "Nem látom a táblát.", "Nem megy.", "Nem működik.", "Itt a tablet!", "Várj, hozom!", "Várj egy kicsit!", "Várj!", "Várj, még nem!", "Még nem.", "Ne kezdd el nélkülem!", "Ne menj el!",
         "Nem tudom, hogy kell megnyitni.", "Nem tölt be.", "Nem jön be.", "Megyek a tabletért!", "Megyek, hozom!", "A másik szobában van a tablet.",
         "Nem, memóriát!", "Nem szókitalálót, memóriát!", "Nem, én memóriát szeretnék!", "Nem szókitalálót szeretnék, hanem memóriát!", "Nem, inkább memóriát játsszunk!",
         "Nem. Memóriát!", "Nem! Memóriát szeretnék!", "Nem, a memóriát!", "Nem azt, a memóriát!", "Bence vagyok, öt éves.", "Bence vagyok.")


def is_line(text, *keys):
    return any(text == line for key in keys for line in lines.catalog()[key])


def has(text, *keys):
    return any(line in text for key in keys for line in lines.catalog()[key])


class Home:
    """One robot in a conversation through chat(). The voice sends every sentence with its sound."""

    def __init__(self, talk, folder, clock):  # noqa: F811
        self.real, self.board, self._say = talk
        self.folder, self.clock, self.viewer = folder, clock, None
        self.real.config, self.real.kids_asked = {}, True
        self.real._history_turn, self.real.client_have_voice, self.real.client_is_speaking = None, False, False

    def say(self, text, *answers, heard=None):
        """heard: how many sentences start before the button is pressed, None: all of them."""
        self._say(text, *answers)
        said = " ".join(self.real.said) or " ".join(m.content_detail for m in self.real.queued if getattr(m, "content_detail", None))
        self.voice(said, heard)
        return said

    def voice(self, said, heard=None):
        real, sentences = self.real, re.findall(r"[^.!?:]+[.!?:]*", said)

        async def play():
            for sentence in sentences[:heard]:
                spoken_history.spoken(real, textUtils.get_string_no_punctuation_or_emoji(sentence))
                board_offer.spoken(real)
                real._finish_riddle_start(real.sentence_id, heard=True)
                boards.heard(real, real.sentence_id)
                board_offer.heard(real)
            if heard is None:
                spoken_history.finished(real, real.sentence_id)
                board_offer.spoken(real, ended=True)
            await asyncio.get_running_loop().shutdown_default_executor()  # What is written has been written.
        asyncio.run(play())

    def listen(self, *, sound=True, have_voice=False):
        """One microphone frame. What the robot says by itself, or None."""
        said, real = [], self.real

        async def speak(_, text, prepare):
            said.append(text)
            real.sentence_id = f"own{self.clock.t}"
            real.client_abort = False
            prepare(real.sentence_id)
        with patch.object(follow_up, "speak", speak):
            asyncio.run(board_offer.check(real, have_voice))
        if said and sound:
            self.voice(said[0])
        return said[0] if said else None

    def open(self):
        self.viewer = self.board.subscribe()

    def close(self):
        self.board.disconnect(self.viewer)

    @property
    def game(self):
        return self.real.active_riddle

    @property
    def stored(self):
        path = self.folder / "kids_board.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def new_conversation(self):
        self.real.kids_board = self.real.kids_lines = self.real.active_riddle = self.real.kids_left = self.real.last_humor = None

    def quiz(self):
        """A quiz up to its first question."""
        return self.say("Kérek egy kvízkérdést!")

    def solve(self):
        return self.say(self.game.item["answer"] + "!")

    def wrong(self):
        return next(o for i, o in enumerate(self.game.options) if o != self.game.item["answer"] and i != self.game.gone) + "!"


@pytest.fixture
def clock(monkeypatch):
    clock = NS(t=NOON)
    for module in (board_offer, routines):
        monkeypatch.setattr(module, "now", lambda: clock.t)
    monkeypatch.setattr(routines, "_desks", {})
    return clock


@pytest.fixture
def home(talk, tmp_path, monkeypatch, clock):  # noqa: F811
    monkeypatch.setattr(humor, "_identity", lambda conn, name="humor.json": (conn.device_id, tmp_path / name))
    links = Links(tmp_path / "board.json")
    links._tokens = {name: dict(token="t" * 32, binding=list(assignment(None)), generation=1) for name in ("robot", "a")}
    monkeypatch.setattr(board_offer, "links", links)
    humor._history.cache_clear()
    return Home(talk, tmp_path, clock)


# --- The table -----------------------------------------------------------------------------------------------------------

def test_every_mode_says_how_much_it_needs_the_board():
    """A new mode without an entry fails here."""
    kinds = {entry.RIDDLE: "riddle", entry.QUIZ: "quiz", entry.TALE: "story", entry.LESSON: "learning", entry.TIMER: "timer", "language": "language"}
    known = {**kinds, **entry._GAMES, **{kind: "routine" for kind in entry._ROUTINES}}
    assert set(entry.KINDS) - set(known) <= {entry.STOP, entry.MOVE, entry.MENU}
    assert {*known.values(), *MODES, *games.NAMES, "joke"} - {"game"} <= set(board_offer.NEEDS)
    assert {mode for mode in board_offer.NEEDS if board_offer.required(mode)} == {games.MEMORY, games.TICTACTOE, board_offer.LONG_TIMER, board_offer.CHESS, "bag"}
    assert all(need == board_offer.OPTIONAL or not when for need, when in board_offer.NEEDS.values())


# --- The offer -----------------------------------------------------------------------------------------------------------

def test_a_quiz_offers_the_board_when_a_question_is_solved(home):
    assert not has(home.quiz(), "board.offer")
    assert not has(home.say(home.wrong()), "board.offer") and not has(home.say("Mit mondtál?"), "board.offer")  # The question is still open.
    item, said = home.game.item, home.solve()
    offer = next(line for line in lines.catalog()["board.offer"] if line in said)
    before, after = said.split(offer)
    assert before.endswith(item["explanation"] + " ") and is_line(after.strip(), "quiz.next")
    assert home.stored == {"robot": {"offered": ["2027-03-09"]}}
    home.say("Igen!")
    assert not has(home.solve(), "board.offer")


def test_a_riddle_that_was_solved(home):
    home.say("Kérek egy találós kérdést!")
    assert not has(home.say("Kérek egy tippet!"), "board.offer") and not has(home.say(home.game.item["question"]), "board.offer")
    said = home.say("Feladom!")
    assert any(said.endswith(line) for line in lines.catalog()["board.offer"])
    assert has(home.say("Igen!"), "board.open") and not home.game


def test_a_yes_to_the_model_after_a_riddle_is_not_for_the_board(home):
    home.say("Kérek egy találós kérdést!")
    home.say("Feladom!")
    home.say("Láttam ma egy kutyát.", "Tetszett?")
    assert home.say("Igen!", "De jó!") == "De jó!"


def test_a_word_that_was_given_up(home):
    home.say("Játsszunk szókitalálót!")
    for text in ("Kérek egy tippet!", "Van benne X betű?"):
        assert not has(home.say(text), "board.offer")
    said = home.say("Feladom!")
    assert has(said, "board.offer") and any(said.endswith(line) for line in lines.catalog()["game.again"])


def test_a_new_word_of_a_language_round_and_the_bare_yes(home):
    home.real.config = {"TTS": {}}
    with patch.object(board_offer.languages, "speakable", return_value=True):
        home.say("Tanuljunk angolul!")
        assert not has(home.say("Mit mondtál?"), "board.offer")
        said, question = home.say(home.game.asked.item["answer"] + "!"), board_offer.languages._question(home.game)
        assert has(said, "board.offer") and said.endswith(question) and not has(question, "board.offer")
        said = home.say("Igen!")
        assert has(said, "board.open") and said.endswith(question)


def test_a_new_question_of_the_same_mode(home):
    home.quiz()
    said = home.quiz()
    assert has(said, "board.offer") and said.endswith(quiz.spoken(home.game))
    assert has(home.say("Igen!"), "board.open") and home.game
    assert not has(home.say("Igen!", "Jó."), "board.open")


def test_a_group_hears_it_between_two_children(home):
    for name, age in (("Panni", 5), ("Zsombi", 8)):
        home.real.services.family.remember(HOME, name, age=age, source="introduced")
    home.say("Panni és Zsombi vagyunk, kvízezzünk!")
    said = home.solve()
    assert has(said, "board.offer") and said.endswith(quiz.spoken(home.game))


def test_once_a_day_also_in_a_new_conversation(home):
    home.quiz()
    assert has(home.solve(), "board.offer")
    home.new_conversation()
    home.quiz()
    assert not has(home.solve(), "board.offer")
    home.new_conversation()
    home.clock.t += DAY
    home.quiz()
    assert has(home.solve(), "board.offer") and home.stored["robot"]["offered"] == ["2027-03-10"]


def test_an_offer_that_was_cut_off_does_not_count(home):
    home.quiz()
    before = home.quiz().partition(next(o for o in lines.catalog()["board.offer"] if o in " ".join(home.real.said)))
    assert not before[0] and home.stored
    home.new_conversation()
    home.clock.t += DAY
    home.quiz()
    home.real.kids_board.reply = None
    home._say("Kérek egy kvízkérdést!")
    home.voice(" ".join(home.real.said), heard=2)  # Its last sentence has only started.
    home.real.client_abort = True
    assert home.stored["robot"]["offered"] == ["2027-03-09"]
    home.real.client_abort = False
    assert has(home.quiz(), "board.offer") and home.stored["robot"]["offered"] == ["2027-03-10"]


@pytest.mark.parametrize("why", ["open board", "kids off", "no link", "other home", "revoked", "no grant", "demo"])
def test_no_offer(home, why):
    if why == "open board":
        home.open()
    elif why == "no link":
        board_offer.links._tokens = {}
    elif why == "other home":
        board_offer.links._tokens["robot"]["binding"] = ["other", "home", "own"]
    elif why == "revoked":
        board_offer.links._pending_revocations.add("robot")
    home.quiz()
    if why == "kids off":
        home.real.config = {"kids": {"enabled": False}}
        text, made = board_offer.reply(home.real, "x", humor.RiddleMove("quiz_repeat", "Mi?", home.game), None, "Mi?", False)
        assert (text, made) == ("Mi?", None)
        return
    if why == "demo":
        home.real.scope = NS(policy=NS(demo=True))
        assert board_offer.reply(home.real, "x", humor.RiddleMove("quiz_repeat", "Mi?", home.game), None, "Mi?", False) == ("Mi?", None)
        return
    with patch.object(board_offer, "allowed", return_value=why != "no grant"):
        assert not has(home.solve(), "board.offer") and home.stored == {}


def test_no_offer_after_the_board_was_lost(home):
    home.open()
    home.quiz()
    home.close()
    assert not has(home.solve(), "board.offer") and not has(home.quiz(), "board.offer")


def test_a_joke_and_the_board_games_offer_nothing(home):
    for text in ("Mondj egy viccet!", "Mondj egy viccet!", "Állíts be kétperces időzítőt!", "Mennyi van hátra?"):
        assert not has(home.say(text, "Jó."), "board.offer")
    assert home.stored == {}


# --- What the child says ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["Jöhet a tábla!", "Kérjük a táblát!", "Mutasd a táblán!", "Kérem a táblát!", "Igen, kérem a táblát!", "Kérek táblát!", "Kérjük szépen a táblát!", "Kérném a táblát!",
                                  "Mutasd meg nekünk a táblán!", "Kérjük a táblát! Kérjük a táblát!", "Nyissuk meg a táblát!"])
def test_asking_for_the_board(home, text):
    home.quiz()
    game = home.game
    said = home.say(text)
    line = next(line for line in lines.catalog()["board.open"] if said.startswith(line))
    assert said == f"{line} {quiz.spoken(game)}" and home.game.item == game.item and home.game.gone == game.gone
    assert not home.real.llm.response_with_functions.called and "t" * 32 not in said


@pytest.mark.parametrize("text", ["Játsszunk egy táblás játékot!", "A tábla közepe.", "Kérek egy tábla csokit!", "Mi az a táblázat?", "A tanító néni a táblán ír.", "Nem.", "Szeretem a táblát.", "Kérek még táblát!", "Nincs tábla.", "Mutasd a táblát!"])
def test_a_mention_is_no_request(home, text):
    assert board_offer.hear(home.real, None, text, humor.RiddleMove("ordinary")) is None


def test_a_yes_that_the_game_has_asked_for_belongs_to_the_game(home):
    home.say("Kérek egy találós kérdést!")
    home.real.active_riddle = board_offer.replace(home.game, asked_hint=True)
    home.real.kids_board.offered = home.real.sentence_id
    said = home.say("Igen!")
    assert not has(said, "board.open") and home.game.hints_given == 1


def test_no_more_offers_until_somebody_asks_for_the_board(home):
    home.quiz()
    game = home.game
    assert is_line(home.say("Ne ajánlgasd a táblát!"), "board.off") and home.game.item == game.item and home.stored["robot"]["off"] == ["off"]
    home.new_conversation()
    home.quiz()
    assert not has(home.solve(), "board.offer")
    home.say("Kérjük a táblát!")
    assert home.stored["robot"]["off"] == []
    home.new_conversation()
    home.quiz()
    assert has(home.solve(), "board.offer")


@pytest.mark.parametrize("text", ["Kösz, nem kell tábla.", "Nem, nem kell tábla!", "Nem, köszi, nem kell a tábla.", "Nem kell nekünk tábla!", "Nem kell most tábla.", "Ne ajánlgasd többet a táblát!"])
def test_no_board_in_other_words(home, text):
    home.quiz()
    assert is_line(home.say(text), "board.off") and home.stored["robot"]["off"]


def test_do_not_offer_it_right_after_the_offer(home):
    home.quiz()
    assert not is_line(home.say("Ne ajánlgasd!", "Mit?"), "board.off")
    assert has(home.quiz(), "board.offer")
    assert is_line(home.say("Ne ajánlgasd!"), "board.off")


def test_nothing_is_stored_for_a_reply_that_nobody_heard(home):
    home.quiz()
    home.say("Nem kell tábla!", heard=0)
    assert home.stored == {}


def test_without_a_link_an_adult_can_help(home):
    board_offer.links._tokens = {}
    assert has(home.say("Kérjük a táblát!"), "board.unset")


def test_with_an_open_board(home):
    home.open()
    home.quiz()
    with patch.object(boards.log, "warning") as warning:
        assert has(home.say("Kérjük a táblát!"), "board.already") and not warning.called
    assert board_offer.hear(home.real, None, "Mutasd a táblán!", humor.RiddleMove("ordinary")) is None


def test_in_a_lesson_the_question_of_the_model_comes_again(home):
    home.real.lesson = NS(teaching=True, ending=False, turns=2)
    home.real.dialogue.dialogue.append(NS(role="assistant", content="Nagyon jó! Mennyi 6-szor 7?"))
    plan = board_offer.hear(home.real, None, "Kérjük a táblát!", humor.RiddleMove("ordinary"))
    assert plan.move.text.endswith("! Mennyi 6-szor 7?") or plan.move.text.endswith(". Mennyi 6-szor 7?")


# --- The board opens in the middle -------------------------------------------------------------------------------------------

def test_a_board_that_opens_later_shows_the_open_question(home):
    home.quiz()
    home.open()
    assert home.listen() is None and home.game.item["question"] in shown(home.board) and "Megfejtés" not in shown(home.board)
    home.close()
    home.say("Kérek egy találós kérdést!")
    home.say("Kérek egy tippet!")
    home.open()
    home.listen()
    assert home.game.item["question"] in shown(home.board) and home.game.item["hints"][0] in shown(home.board) and home.game.item["hints"][1] not in shown(home.board)


@pytest.mark.parametrize("known", [True, False])
def test_a_fresh_drawing_stays(home, known):
    """The board opens while the model answers, and something is drawn on it before the reply is over."""
    home.quiz()
    if not known:
        home.real.kids_board.behind = board_offer._NO_BOARD
    home.open()
    boards.publish(home.real, [{"op": "clear"}, {"op": "text", "id": "dog", "text": "Kutya"}])
    home.listen()
    assert "Kutya" in shown(home.board) and home.listen() is None and "Kutya" in shown(home.board)


def test_an_empty_board_after_a_reset_shows_the_open_question(home):
    home.open()
    home.close()
    home.quiz()
    home.board.reset()
    home.open()
    home.listen()
    assert home.game.item["question"] in shown(home.board)


def test_nothing_is_drawn_while_the_child_speaks_or_when_nothing_is_open(home):
    home.quiz()
    home.open()
    home.listen(have_voice=True)
    assert "Kvíz" not in shown(home.board)
    home.real.active_riddle = None
    home.listen()
    assert shown(home.board) == "[]"


# --- Games and timers that need the board --------------------------------------------------------------------------------------

def test_memory_waits_for_the_board_and_begins_by_itself(home):
    said = home.say("Játsszunk memóriát!")
    assert has(said, "board.need.memory") and has(said, "board.open") and has(said, "board.instead.word") and isinstance(home.game, games.Offer)
    home.clock.t += 60
    home.real.last_activity_time = 0
    with patch.object(textUtils, "get_emotion", AsyncMock()) as message:
        assert home.listen() is None and home.listen() is None and home.real.last_activity_time == home.clock.t * 1000  # Still awake,
        assert message.await_count == 1  # and the robot does not hang up after 120 s without a message.
    home.open()
    said = home.listen()
    assert has(said, "board.here") and isinstance(home.game, games.Memory) and "Memória" in shown(home.board) and home.listen() is None
    assert board_offer.waiting(home.real) is None


def test_the_same_wish_again_is_short_and_waits_anew(home):
    home.say("Játsszunk amőbát!")
    home.clock.t += 170
    assert is_line(home.say("Játsszunk amőbát!"), "board.need.again")
    assert not isinstance(home.say("Igen!", "Jó.") and home.game, games.WordGame)  # It has offered nothing this time.
    home.clock.t += 170
    home.open()
    assert has(home.listen(), "board.here") and isinstance(home.game, games.TicTacToe)


@pytest.mark.parametrize("then", ["Igen!", "Hagyjuk!", "Mégse!", "Kérek egy kvízkérdést!", "Kérek egy találós kérdést!", "Mossunk fogat!", "Állíts be kétperces időzítőt!", "Mondj egy viccet!", "stop",
                                  "Nem kell tábla!", "Nem!", "Nem kell!", "Nem, köszönöm.", "Nem kérem!", *REFUSALS, *SOMETHING_ELSE, "time", "button", "wake", "close"])
def test_a_game_nobody_waits_for_never_begins(home, then):
    home.say("Játsszunk memóriát!")
    assert board_offer.waiting(home.real)
    if then == "time":
        home.clock.t += board_offer.WAIT + 1
    elif then == "button":
        board_offer.unask(home.real)
    elif then in ("wake", "close"):
        humor.retire(home.real)
    else:
        home.say(then, "Jó.")
    home.open()
    assert home.listen() is None and not isinstance(home.game, games.Memory)


@pytest.mark.parametrize("text", KEEPS)
def test_other_talk_keeps_the_wish(home, text):
    home.say("Játsszunk memóriát!")
    home.say(text, "Talán a polcon.")
    home.open()
    assert has(home.listen(), "board.here") and isinstance(home.game, games.Memory)


@pytest.mark.parametrize("text", ["Nem!", "Nem kell!", "Nem akarok már játszani.", "Hagyjuk a memóriát!", "Mindegy, hagyjuk.", "Mégse!", "Hagyjuk!"])
def test_a_refusal_gets_the_goodbye_of_the_games(home, text):
    home.say("Játsszunk memóriát!")
    assert home.say(text) == games.ANOTHER_TIME and not home.real.llm.response_with_functions.called and not home.game


def test_a_refusal_with_another_wish_does_not_lose_it(home):
    home.say("Játsszunk memóriát!")
    assert home.say("Mégse, inkább rajzolok.", "Rajzolj valami szépet!") == "Rajzolj valami szépet!"
    home.say("Játsszunk memóriát!")
    home.say("Nem kell, inkább kvízezzünk!", [("start_mode", dict(kind="quiz"))])
    assert isinstance(home.game, quiz.Quiz) and not board_offer.waiting(home.real)


def test_a_no_to_another_question_is_not_answered_with_a_goodbye(home):
    home.say("Játsszunk memóriát!")
    home.say("Töröld a cicás rajzot!", "Biztosan töröljem?")
    assert home.say("Mégse!", "Rendben, megmarad a rajz.") == "Rendben, megmarad a rajz." and not board_offer.waiting(home.real)


@pytest.mark.parametrize("text", ["Nem!", "Már nem kell az időzítő.", "Mégse kérem az időzítőt.", "Mégse!"])
def test_a_refused_timer_does_not_start(home, text):
    home.say("Állíts be tízperces időzítőt!")
    assert home.say(text, "Jó.") != games.ANOTHER_TIME
    home.open()
    assert home.listen() is None and routines.desk_of(home.real) is None


@pytest.mark.parametrize("wish", ["Játsszunk memóriát!", "Állíts be tízperces időzítőt!"])
@pytest.mark.parametrize("then", ["Marci és Zsófi vagyunk, játsszunk kvízt!", "Ketten vagyunk, játsszunk kvízt!"])
def test_the_question_before_another_game_ends_the_wish(home, wish, then):
    home.say(wish)
    home.say(then)
    home.open()
    assert group.current(home.real).asked and home.listen() is None


def test_the_question_before_the_same_game_keeps_it(home):
    home.say("Játsszunk memóriát!")
    asks = board_offer.group.Group(count=2, mode="game", request=games.MEMORY, asked=group.NAMES)
    board_offer.settle(home.real, NS(unwish=False, routine=None, question=None, overheard=None, group=asks, move=humor.RiddleMove("game_ask", "Hogy hívnak?")))
    assert board_offer.waiting(home.real)


def test_the_model_can_end_the_waiting(home):
    home.say("Játsszunk memóriát!")
    home.say("Lefekszem.", [("start_mode", dict(kind="stop"))], "Jó éjt!")
    assert not board_offer.waiting(home.real)


def test_the_robot_is_left_alone_while_it_thinks(home):
    home.say("Játsszunk memóriát!")
    home.clock.t += 60
    with patch.object(textUtils, "get_emotion", AsyncMock()) as message:
        for busy in ("_history_turn", "client_is_speaking"):
            setattr(home.real, busy, True)
            home.listen()
            setattr(home.real, busy, None)
        assert not message.await_count


def test_it_waits_for_a_sentence_that_is_still_being_recognised(home):
    home.say("Játsszunk memóriát!")
    home.open()
    home.real.asr = NS(_turn=NS(finishing=True))
    assert home.listen() is None
    home.real.asr._turn = None
    assert home.listen()


def test_a_yes_after_asking_for_the_board_starts_no_other_game(home):
    home.say("Játsszunk memóriát!")
    assert is_line(home.say("Kérjük a táblát!"), "board.open")
    home.say("Igen!", "Jó.")
    home.open()
    assert has(home.listen(), "board.here") and isinstance(home.game, games.Memory)


def test_it_never_speaks_into_something(home):
    home.say("Játsszunk memóriát!")
    home.open()
    assert home.listen(have_voice=True) is None
    for busy in ("client_is_speaking", "client_have_voice", "_history_turn"):
        setattr(home.real, busy, True)
        assert home.listen() is None
        setattr(home.real, busy, None)
    assert home.listen()


def test_an_announcement_without_a_sound_comes_once_more(home):
    home.say("Játsszunk memóriát!")
    home.open()
    assert home.listen(sound=False)
    home.real._pending_riddle = None
    assert home.listen() is None and not isinstance(home.game, games.Memory)
    home.clock.t += 11
    assert home.listen() and isinstance(home.game, games.Memory)


def test_a_cut_off_explanation_leaves_no_wish(home):
    home.say("Játsszunk memóriát!", heard=0)
    assert board_offer.waiting(home.real) is None


def test_a_long_timer_starts_with_its_full_time(home):
    said = home.say("Állíts be tízperces időzítőt!")
    assert has(said, "board.need.timer") and has(said, "board.instead.timer") and routines.desk_of(home.real) is None
    home.clock.t += 100
    home.open()
    said = home.listen()
    assert has(said, "board.here") and "tíz perc" in said
    assert routines.desk_of(home.real).timer.ends == home.clock.t + 600 and "clock" in shown(home.board)


@pytest.mark.parametrize("yes", ["Igen!", "Jó, indítsd!", "Rendben!", "Három percet!"])
def test_three_minutes_instead(home, yes):
    home.say("Állíts be tízperces időzítőt!")
    home.say(yes, "Jó.")
    assert routines.desk_of(home.real).timer.seconds == 180 and board_offer.waiting(home.real) is None


def test_a_yes_after_the_short_reply_starts_no_timer(home):
    home.say("Állíts be tízperces időzítőt!")
    assert is_line(home.say("Állíts be tízperces időzítőt!"), "board.need.again")
    home.say("Igen!", "Jó.")
    assert routines.desk_of(home.real) is None and board_offer.waiting(home.real)


def test_a_required_game_without_a_link(home):
    board_offer.links._tokens = {}
    said = home.say("Játsszunk memóriát!")
    assert has(said, "board.unset") and has(said, "board.instead.word") and not has(said, "board.open") and not board_offer.waiting(home.real)
    home.say("Igen!")
    assert isinstance(home.game, games.WordGame)


def test_the_demo_keeps_its_words(home):
    demo = NS(scope=NS(policy=NS(demo=True)), device_id="demo:1", config={})
    with patch.object(boards, "connected", return_value=False):
        assert games.start(demo, games.Request(wanted=games.MEMORY), False)[0].text == "A memória csak nyitott táblával megy. Játsszunk inkább szókitalálót?"
        assert games.start(demo, games.Request(wanted=games.TICTACTOE), False)[0].text == "Az amőba csak nyitott táblával megy. Játsszunk inkább szókitalálót?"
        step = routines.set_timer(demo, routines.Timer(600))
        assert step.apply is None and step.text == "Három percnél hosszabb időt csak nyitott táblával tudok mérni, mert közben elalszom."
        assert board_offer.hear(demo, None, "Kérjük a táblát!", humor.RiddleMove("ordinary")) is None


def test_an_open_board_changes_nothing(home):
    home.open()
    assert has(home.say("Játsszunk amőbát!"), "ttt.start.small") and isinstance(home.game, games.TicTacToe)
    assert "tíz perc" in home.say("Állíts be tízperces időzítőt!") and routines.desk_of(home.real).timer


def test_a_group_keeps_its_players(home):
    for name, age in (("Panni", 5), ("Zsombi", 8)):
        home.real.services.family.remember(HOME, name, age=age, source="introduced")
    home.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    assert group.current(home.real).ready and board_offer.waiting(home.real)
    home.open()
    said = home.listen()
    assert isinstance(home.game, games.Memory) and group.current(home.real).ready and re.search("Panni|Zsombi", said) and re.search("Memória – (Panni|Zsombi)", shown(home.board))


def test_two_robots_know_nothing_of_each_other(home, monkeypatch):
    home.quiz()
    assert has(home.solve(), "board.offer")
    other = NS(device_id="a", config={}, scope=None)
    assert board_offer.may_offer(other) and not board_offer.may_offer(NS(device_id="robot", config={}, scope=None))
    home.say("Játsszunk memóriát!")
    assert board_offer.waiting(home.real) and not board_offer.waiting(other)


# --- Lessons and tales, spoken by the model ------------------------------------------------------------------------------------

def test_a_lesson_offers_in_its_second_reply(home):
    real = home.real
    real.lesson, real.sentence_id = NS(teaching=True, ending=False, turns=1), "one"
    assert board_offer.instruction(real, "one") == ""
    home.voice("Mennyi 6-szor 7?")
    real.lesson.turns, real.sentence_id = 2, "two"
    prompt = board_offer.instruction(real, "two")
    offer = next(line for line in lines.catalog()["board.offer"] if line in prompt)
    assert board_offer.instruction(real, "two") == prompt  # The second model call of the turn.
    home.voice("Ügyes vagy! Mennyi 5-ször 5?")
    assert home.stored == {}  # The model has left it out.
    real.lesson.turns, real.sentence_id = 3, "three"
    offer = next(line for line in lines.catalog()["board.offer"] if line in board_offer.instruction(real, "three"))
    home.voice(f"Ügyes vagy! {offer} Mennyi 5-ször 5?")
    assert home.stored["robot"]["offered"] == ["2027-03-09"]
    real.lesson.turns, real.sentence_id = 4, "four"
    assert board_offer.instruction(real, "four") == ""


@pytest.mark.parametrize("quiz_first", [False, True])
def test_the_turn_after_an_offer_knows_what_was_offered(home, monkeypatch, quiz_first):
    monkeypatch.setitem(lines.catalog(), "board.offer.tale", lines.catalog()["board.offer.tale"][:1])
    noted = lambda: "You have just offered the board" in json.dumps(home.real.llm.response_with_functions.call_args[0][1], ensure_ascii=False)  # noqa: E731
    if quiz_first:
        home.quiz()
        assert has(home.solve(), "board.offer")
    else:
        home.say("Mesélj egy mesét!", f'Volt egyszer egy róka. Vége. {lines.catalog()["board.offer.tale"][0]}')
    assert home.stored["robot"]["offered"]
    home.say("De milyen tábla?", "Egy oldal képekkel.")
    assert noted()
    home.say("És miért kék az ég?", "Mert szórja a fényt.")
    assert not noted()


@pytest.mark.parametrize("request_, hour, offers", [
    ("Mesélj egy mesét!", 12, True), ("Mesélj egy mesét!", 18, True), ("Mesélj egy mesét!", 19, False), ("Mesélj egy mesét!", 5, False), ("Kérek egy esti mesét!", 12, False),
    ("Mesélj valamit elalváshoz!", 12, False), ("Mesélj egyet alvás előtt!", 12, False), ("Mesélj egy mesét!", "evening routine", False), ("Mesélj egy mesét!", "no pictures", False)])
def test_a_tale_offers_pictures_for_the_next_one_but_not_at_bedtime(home, request_, hour, offers):
    real = home.real
    real.story_active = real.kids_tale = True
    real.dialogue.dialogue.append(NS(role="user", content=request_))
    if isinstance(hour, int):
        home.clock.t = datetime(2027, 3, 9, hour).timestamp()
    elif hour == "no pictures":
        real.intent_type = "nointent"
    else:
        routines._desks[routines._key(real)] = routines.Desk(item=dict(kind="evening"), touched=home.clock.t)
    with patch.object(boards, "telling", return_value=True):
        assert bool(board_offer.instruction(real, real.sentence_id)) == offers


def test_what_it_costs_before_the_first_sound(home):
    """Two calls run before the voice. They take well under a millisecond once the small file was read; the limit is loose for a busy machine."""
    home.quiz()
    move, began = humor.RiddleMove("quiz_repeat", "Mi?", home.game), time.perf_counter()
    for _ in range(100):
        board_offer.hear(home.real, None, "A gepárd!", move)
        board_offer.reply(home.real, "x", move, None, quiz.spoken(home.game), False, before=home.game)
    assert (time.perf_counter() - began) / 100 < 0.01


def test_a_late_worker_leaves_the_newer_turn_alone(home):
    real = home.real
    real.lesson, real.sentence_id = NS(teaching=True, ending=False, turns=2), "new"
    assert board_offer.instruction(real, "old") == "" and board_offer.of(real).reply is None


def test_the_offer_reaches_the_model(home):
    real = home.real
    home.say("Mesélj egy mesét!", "Volt egyszer egy róka. Vége.")
    messages = real.llm.response_with_functions.call_args[0][1]
    assert has(json.dumps(messages, ensure_ascii=False), "board.offer.tale") and home.stored == {}


# --- Age and level while a game waits ------------------------------------------------------------------------------------------

def begun(home):
    home.open()
    assert has(home.listen(), "board.here") and isinstance(home.game, games.Memory)
    return len(home.game.cards)


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize("told, cards", [(["Bence vagyok, öt éves."], 6), (["Öt éves vagyok."], 6), (["Bence vagyok.", "Tizenegy éves vagyok."], 12), (["Bence vagyok."], 8),
                                         (["Nehezebbet!"], 12), (["Könnyebbet!"], 6), (["Bence vagyok.", "Nehezebbet!"], 12), (["Nehezebbet!", "Bence vagyok, öt éves."], 6),
                                         (["Bence vagyok, öt éves.", "Nehezebbet!"], 8)])
def test_what_is_told_while_a_game_waits_counts_when_it_begins(home, asked, told, cards):
    home.real.kids_asked = asked
    home.say("Játsszunk memóriát!")
    for text in told:
        home.say(text, "Szia!")
        assert not isinstance(home.game, games.WordGame) and board_offer.waiting(home.real)
    assert begun(home) == cards and home.game.age_unknown == (not any("éves" in text for text in told))


@pytest.mark.parametrize("text", ["Igen!", "Jöhet!", "Mehet!", "Persze!"])
def test_a_yes_still_starts_word_guessing(home, text):
    home.say("Játsszunk memóriát!")
    home.say(text)
    assert isinstance(home.game, games.WordGame) and not board_offer.waiting(home.real)


@pytest.mark.parametrize("ages, wishes, cards", [((None, None), ["Nehéz memóriát kérünk!"], 12), ((None, None), ["Könnyű memóriát kérünk!"], 6), ((None, None), ["Nehezebbet!"], 12),
                                                 ((None, None), ["Nehéz memóriát kérünk!", "Könnyebb memóriát kérünk!"], 8), ((None, None), ["Nehéz memóriát kérünk!"] * 2, 12),
                                                 ((5, 6), ["Nehéz memóriát kérünk!"], 8), ((5, 9), [], 6)])
def test_the_level_a_group_wishes_for_while_memory_waits(home, ages, wishes, cards):
    for name, age in zip(("Marci", "Zsófi"), ages):
        if age:
            home.real.services.family.remember(HOME, name, age=age, source="introduced")
    home.say("Marci és Zsófi vagyunk!")
    home.say("Játsszunk memóriát!")
    for text in wishes:
        home.say(text, [("start_mode", dict(kind="memory"))])
        assert board_offer.waiting(home.real)
    assert begun(home) == cards and group.current(home.real).ready


def test_a_wish_to_play_memory_alone_is_not_that_of_the_group(home):
    home.say("Marci és Zsófi vagyunk!")
    home.say("Egyedül szeretnék játszani, nehéz memóriát kérek!", [("start_mode", dict(kind="memory"))])
    assert not group.current(home.real) and begun(home) == 12


def test_a_level_of_the_group_outlives_a_lost_board(home):
    home.open()
    home.say("Marci és Zsófi vagyunk!")
    home.say("Nehéz memóriát kérünk!", [("start_mode", dict(kind="memory"))])
    assert len(home.game.cards) == 12
    home.close()
    home.say("Játsszunk memóriát!")
    assert board_offer.waiting(home.real) and begun(home) == 12


# --- A page out of sight ---------------------------------------------------------------------------------------------------

@pytest.fixture
def eyes(monkeypatch):
    """The clock of the pages."""
    now = NS(t=1000.0)
    monkeypatch.setattr(board, "time", NS(monotonic=lambda: now.t, time=time.time))
    return now


def test_a_short_hide_does_not_close_the_board(home, eyes):
    home.open()
    eyes.t += 60
    assert boards.connected(home.real) and home.viewer.in_sight(0)
    eyes.t += 2.9
    assert boards.connected(home.real)
    home.viewer.in_sight(0)  # Said once more, it does not begin anew.
    eyes.t += 0.2
    assert not boards.connected(home.real) and boards.attached(home.real)
    home.viewer.in_sight(1)
    assert boards.connected(home.real)


def test_a_page_that_opens_out_of_sight_was_never_open(home, eyes):
    home.open()
    home.viewer.in_sight(0)
    assert not boards.connected(home.real)
    other = home.board.subscribe()  # A tablet beside the hidden phone.
    assert boards.connected(home.real)
    home.board.disconnect(other)
    assert not boards.connected(home.real)


def test_memory_waits_for_a_page_that_comes_back(home, eyes):
    home.open()
    home.viewer.in_sight(0)
    assert has(home.say("Játsszunk memóriát!"), "board.need.memory") and home.listen() is None
    home.viewer.in_sight(1)
    assert has(home.listen(), "board.here") and isinstance(home.game, games.Memory)


def test_a_hidden_page_gets_every_picture_and_none_twice(home, eyes):
    home.quiz()
    home.open()
    home.listen()
    home.viewer.in_sight(0)
    eyes.t += 60
    home.solve()
    assert "Megfejtés" in shown(home.board)
    home.say("Igen!")
    question, seq = home.game.item["question"], home.board.seq
    assert question in shown(home.board)
    home.viewer.in_sight(1)
    assert home.listen() is None and home.board.seq == seq


def test_a_page_opened_out_of_sight_shows_the_open_question_when_it_is_seen(home, eyes):
    home.quiz()
    home.open()
    home.viewer.in_sight(0)
    home.say(home.wrong())  # No new picture.
    assert home.listen() is None and shown(home.board) == "[]"
    home.viewer.in_sight(1)
    home.listen()
    assert home.game.item["question"] in shown(home.board)


# --- What the model knows ----------------------------------------------------------------------------------------------------

def asked(home, text="Szia!"):
    home.say(text, "Szia!")
    return [m["content"] for m in home.real.llm.response_with_functions.call_args.args[1] if m["role"] == "system"]


def test_the_model_knows_that_the_board_is_closed_and_when_it_is_open(home, eyes):
    first, second = asked(home), asked(home, "Mizu?")
    closed = first[1]
    assert "not open now" in closed and any(line in closed for line in lines.catalog()["board.open"]) and "/board/" not in closed
    assert len(first) == 3 and second[1] == closed and "board" not in first[0] + first[2]  # Between Character and Moment, always the same.
    home.open()
    assert "is open right now" in asked(home)[1] and closed not in asked(home)
    home.viewer.in_sight(0)
    eyes.t += 5
    assert asked(home)[1] == closed


@pytest.mark.parametrize("why", ["no link", "modes off", "demo"])
def test_a_robot_without_a_board_is_told_nothing(home, monkeypatch, why):
    if why == "no link":
        board_offer.links._tokens = {}
    elif why == "modes off":
        monkeypatch.setattr(board_offer.kids, "enabled", lambda conn: False)
    else:
        monkeypatch.setattr(board_offer, "_public", lambda conn: True)
    assert not any("board" in part for part in asked(home))


# --- Chess, and any other view -------------------------------------------------------------------------------------------------

@pytest.fixture
def chessroom(home, table):  # noqa: F811
    home.chess = table.service
    yield home
    home.real.executor.submit(lambda: None).result()


def opens(home):
    """The board opens: what the robot says by itself. The game is on the board and in the file afterwards."""
    home.open()
    said = home.listen()
    home.real.executor.submit(lambda: None).result()
    return said


def match(home):
    return home.game.match if isinstance(home.game, chess.Chess) else None


def test_chess_waits_for_the_board_and_begins_by_itself(chessroom):
    said = chessroom.say("Sakkozzunk!")
    assert has(said, "board.need.chess") and has(said, "board.open") and has(said, "board.instead.chess") and not chessroom.game
    assert is_line(chessroom.say("Sakkozzunk!"), "board.need.again") and chessroom.listen() is None
    asked_before = len(chessroom.chess.asked)
    said = opens(chessroom)
    assert has(said, "board.here") and has(said, "chess.start.white") and match(chessroom).moves == () and len(chessroom.chess.asked) == asked_before
    assert not board_offer.waiting(chessroom.real) and chessroom.listen() is None
    chessroom.close()
    chessroom.chess.plays[:] = ["e7e5"]
    assert "e5-re" in chessroom.say("Gyalog e négy!", "-")  # An open game goes on.


def test_the_robots_first_move_waits_too(chessroom):
    chessroom.chess.plays[:] = ["e2e4"]
    assert "e4" not in chessroom.say("Sakkozzunk, én leszek a fekete!")
    assert "e4-re" in opens(chessroom) and match(chessroom).moves == ("e2e4",) and match(chessroom).heard


@pytest.mark.parametrize("text", ["Tábla nélkül!", "Játsszunk fejben!", "Nem kell tábla!", "Nem baj, akkor játsszunk tábla nélkül!", "Nincs tabletünk, sakkozzunk fejben!"])
def test_chess_by_voice_for_whoever_wants_it(chessroom, text):
    chessroom.say("Sakkozzunk!")
    assert has(chessroom.say(text), "chess.start.white") and match(chessroom) and not board_offer.waiting(chessroom.real)
    chessroom.open()
    assert chessroom.listen() is None
    chessroom.close()
    assert has(chessroom.say("Kezdjünk új játszmát, sakkozzunk megint!") or "", "chess.start.white")  # It is not asked for again.


def test_chess_by_voice_at_once(chessroom):
    assert has(chessroom.say("Sakkozzunk tábla nélkül!"), "chess.start.white") and match(chessroom)


@pytest.mark.parametrize("text, wants", [("Nem tudok fejben játszani.", False), ("Ne tábla nélkül!", False), ("Nem, fejben!", True), ("Nem működik, játsszunk fejben!", True), ("Hol a tablet?", False)])
def test_without_the_board_in_words(text, wants):
    assert chess._by_voice(text) is wants


def test_the_model_starts_no_chess_without_the_board_either(chessroom):
    real = chessroom.real
    real.chess_key = chess._key(real)
    step, _ = chess.asked(real, chess.Wish("chess_start", {}), "Na, bábuzzunk egyet!", "one")
    assert step.waits and has(step.text, "board.need.chess") and not step.begins
    step, _ = chess.asked(real, chess.Wish("chess_start", {}), "Na, bábuzzunk fejben!", "one")
    assert step.begins


@pytest.mark.parametrize("then", ["Nem!", "Nem akarok sakkozni.", "Hagyjuk!", "Kérek egy kvízkérdést!", "Játsszunk memóriát!", "button", "close"])
def test_chess_that_nobody_waits_for_never_begins(chessroom, then):
    chessroom.say("Sakkozzunk!")
    if then == "button":
        board_offer.unask(chessroom.real)
    elif then == "close":
        humor.retire(chessroom.real)
    else:
        chessroom.say(then, "Jó.")
    chessroom.open()
    chessroom.listen()
    assert not match(chessroom)


def test_a_bare_no_to_chess_gets_the_goodbye_of_the_games(chessroom):
    chessroom.say("Sakkozzunk!")
    assert chessroom.say("Nem!") == games.ANOTHER_TIME


def test_an_unfinished_game_waits_too_and_is_not_played_meanwhile(chessroom):
    chessroom.chess.plays[:] = ["e7e5"]
    chessroom.say("Sakkozzunk tábla nélkül!")
    chessroom.say("Gyalog e négy!", "-")
    chessroom.say("Hagyjuk abba!")
    chessroom.new_conversation()
    assert has(chessroom.say("Sakkozzunk!"), "chess.unfinished")
    assert has(chessroom.say("Folytassuk!"), "board.need.chess") and not chessroom.game
    chessroom.say("Huszár f három!", "Mindjárt!")
    assert chess.store.peek(chessroom.real.chess_key).moves == ("e2e4", "e7e5")
    assert has(opens(chessroom), "chess.resume") and match(chessroom).moves == ("e2e4", "e7e5")


def test_a_cut_off_request_for_the_board_leaves_no_wish_for_chess(chessroom):
    chessroom.say("Sakkozzunk!", heard=0)
    chessroom.open()
    assert chessroom.listen() is None and not match(chessroom)


def test_without_a_link_chess_goes_by_voice(chessroom):
    board_offer.links._tokens = {}
    assert has(chessroom.say("Sakkozzunk!"), "chess.start.white") and match(chessroom)


def test_another_view_says_that_it_needs_the_board_and_opens_with_it(home, monkeypatch):
    """What a tool with a view of its own has to do: a View, a line, and view_needs()."""
    monkeypatch.setitem(lines.catalog(), "board.need.bag", ["Ezt csak a táblán látni."])
    begun = []

    class Bag(board_offer.View):
        mode = "bag"

        def begin(self, conn):
            return "Itt vannak a táskák.", lambda: begun.append(conn), [{"op": "clear"}, {"op": "text", "id": "title", "text": "Táskák"}]
    step = board_offer.view_needs(home.real, Bag())
    assert step.text.startswith("Ezt csak a táblán látni.") and has(step.text, "board.open") and not board_offer.waiting(home.real)
    step.apply()
    assert home.listen() is None
    home.open()
    assert "Itt vannak a táskák." in home.listen() and begun == [home.real] and "Táskák" in shown(home.board) and home.listen() is None
