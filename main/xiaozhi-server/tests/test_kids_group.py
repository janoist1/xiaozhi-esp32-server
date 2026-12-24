"""Group mode: two to four children playing in turn. No provider, robot or network; invented names only."""
import asyncio
import importlib
import json
import logging
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from core.kids import boards, entry, games, group, lines, listener as who, quiz, state
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_alive import packet
from tests.test_kids_entry import play as voice, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import HOME, conn, live, shown  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)

TWO = "Panni és Zsombi vagyunk, kvízezzünk!"


def has(text, key):
    """Whether the text has a line of this key. A slot is a name or two, never half a sentence."""
    return any(re.search(re.sub(r"\\{\w+\\}", r"[\\wáéíóöőúüű]+(?:(?:,| és) \\w+)*", re.escape(line)), text) for line in lines.catalog()[key])


class Party:
    """A conversation through chat(), each reply heard to its end."""

    def __init__(self, talk):
        self.real, self.board, self._say = talk
        self.real.config = {}

    def say(self, text, *answers, heard=True):
        self._say(text, *answers)
        said = " ".join(self.real.said)
        if heard:
            voice(self.real) if self.real.said else self.real._finish_riddle_start(self.real.sentence_id, heard=True)
        return said

    def family(self, **ages):
        for name, age in ages.items():
            self.real.services.family.remember(HOME, name, age=age, source="introduced")

    @property
    def game(self):
        return self.real.active_riddle

    @property
    def group(self):
        return group.current(self.real)

    @property
    def turn(self):
        return self.group.player.name

    @property
    def calls(self):
        return self.real.llm.response_with_functions.call_count

    def right(self):
        game = getattr(self.game, "riddle", self.game)
        return game.item["answer"] + "!"

    def wrong(self):
        if isinstance(self.game, quiz.Quiz):
            return next(o for i, o in enumerate(self.game.options) if o != self.game.item["answer"] and i != self.game.gone) + "!"
        item = getattr(self.game, "riddle", self.game).item
        return next(word for word in ("Párna!", "Kugli!", "Cipó!") if not humor._near_answer(item, word))


@pytest.fixture
def party(talk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(humor, "_identity", lambda conn, name="": ("", None))  # No history of played questions on the disk.
    found = Party(talk)
    found.family(Panni=5, Zsombi=8, Marci=12)
    return found


def names(party):
    return [player.name for player in party.group.players]


# --- Start ---------------------------------------------------------------------------------------------------------------

KNOWN = ["Panni", "Zsombi"]


@pytest.mark.parametrize("text, count, called, wish", [
    ("Ketten játszunk!", 2, [], None), ("Hárman vagyunk.", 3, [], None), ("Mi most négyen játszunk, Robi!", 4, [], None),
    ("Zsófi és Bence vagyunk.", 0, ["Zsófi", "Bence"], None), ("Zsófi, Bence és Lili vagyunk!", 0, ["Zsófi", "Bence", "Lili"], None),
    ("Hárman vagyunk: Zsófi, Bence meg Lili.", 3, ["Zsófi", "Bence", "Lili"], None), ("Ketten játszunk, kvízezzünk!", 2, [], ("quiz", "")),
    ("Kvízezzünk! Ketten vagyunk.", 2, [], ("quiz", "")), ("Ketten játszunk memóriát!", 2, [], ("game", "memory")),
    ("Zsófi és Bence vagyunk, mondj egy találós kérdést!", 0, ["Zsófi", "Bence"], ("riddle", "")),
    ("Zsófi és Bence vagyunk. Mesélj egy mesét!", 0, ["Zsófi", "Bence"], ("story", "Mesélj egy mesét!"))])
def test_a_whole_sentence_starts_a_group(text, count, called, wish):
    assert group._introduced(text, KNOWN) == ((count, called), wish)


@pytest.mark.parametrize("text", [
    "Anyával voltunk ketten a boltban.", "Ketten vagyunk testvérek.", "Ketten játszunk?", "Ketten.", "Zsófi vagyok.", "Zsófi vagyunk.", "Éhesek és szomjasak vagyunk.",
    "Zsófi és Bence elmentek.", "Zsófi és Bence a barátaim.", "Ketten vagyunk, de anya is itt van.", "Azt mondta: \"Ketten vagyunk\".", "Kvízezzünk!",
    "Ketten játszunk a kutyámmal a kertben.", "Hárman vagyunk, mi az a hold?"])
def test_anything_more_is_left_to_the_model(text):
    assert group._introduced(text, KNOWN) is None


@pytest.mark.parametrize("text, told, wish", [
    ("Szia, én Panni vagyok, ő meg a barátom, Marci, ő már hét, és kvízt szeretnénk játszani!", [("Panni", None), ("Marci", 7)], ("quiz", "")),
    ("Panni vagyok, ő Zsombi, kvízezzünk!", [("Panni", None), ("Zsombi", None)], ("quiz", "")),
    ("Kvízezzünk! Panni vagyok, ő meg Zsombi, a bátyám.", [("Panni", None), ("Zsombi", None)], ("quiz", "")),
    ("Panni vagyok, öt éves, ő meg Lili, és ő hatéves. Játsszunk memóriát!", [("Panni", 5), ("Lili", 6)], ("game", "memory")),
    ("Panni vagyok, ő meg Lili, én öt vagyok, ő meg hat. Találós kérdést kérünk!", [("Panni", 5), ("Lili", 6)], ("riddle", "")),
    ("Szia! Panni vagyok és ő a húgom, Lili. Mesélj egy mesét!", [("Panni", None), ("Lili", None)], ("story", "Mesélj egy mesét"))])
def test_who_introduces_a_friend_and_wants_to_play_starts_a_group(text, told, wish):
    assert group._presented(text, KNOWN) == (told, wish)


@pytest.mark.parametrize("text", [
    "Panni vagyok, ő meg Zsombi.", "Panni vagyok, ő meg Zsombi, kvízezzünk?", "Panni vagyok, ő meg a barátom, kvízezzünk!", "Panni vagyok, öt éves, kvízezzünk!",
    "Panni vagyok, ő meg Zsombi, de ő nem játszik, kvízezzünk!", "Panni vagyok, ő meg az anyukám, Kati, kvízezzünk!", "Panni vagyok, ő meg elment, kvízezzünk!",
    "Panni vagyok, ő meg Zsombi, nem akarunk kvízt!", "Éhes vagyok, ő meg szomjas, kvízezzünk!", "Panni vagyok, ő hét, kvízezzünk!",
    "Panni vagyok, ő meg Zsombi, ő hét, ő nyolc, kvízezzünk!", "Panni vagyok, ő meg Zsombi, és tegnap kvízt játszottunk."])
def test_another_introduction_is_left_to_the_model(text):
    assert group._presented(text, KNOWN) is None


def test_the_introduced_friend_plays_with_the_age_that_was_said(party):
    said = party.say("Szia, én Lili vagyok, ő meg a barátom, Bence, ő már hét, és kvízt szeretnénk játszani!")
    assert has(said, "group.hello") and has(said, "group.age") and party.calls == 0 and names(party) == ["Lili", "Bence"]
    party.say("Öt.")
    assert party.game.item["band"] == "4-6"
    party.say(party.right())
    assert party.turn == "Bence" and party.game.item["band"] == "7-9"
    assert {m["name"] for m in party.real.services.family.members(HOME)} == {"Panni", "Zsombi", "Marci"}


def test_other_children_take_over_with_an_introduction(party):
    party.say(TWO)
    party.say("Lili vagyok, ő meg Bence, kvízezzünk!")
    assert names(party) == ["Lili", "Bence"] and party.calls == 0


def test_plain_talk_makes_no_group_of_a_game_for_one(party):
    party.say("Panni vagyok, kvízezzünk!")
    party.say("Anyával voltunk ketten a boltban.", "Jaj, de jó!")
    assert party.group is None and isinstance(party.game, quiz.Quiz)


def test_a_count_asks_for_the_names_once(party):
    said = party.say("Ketten játszunk, kvízezzünk!")
    assert has(said, "group.names") and party.group.asked == group.NAMES and party.calls == 0
    said = party.say("Panni és Zsombi.")
    assert has(said, "group.hello") and has(said, "group.first") and party.turn == "Panni" and party.game.item["band"] == "4-6"
    assert party.group.players[1].age == 8 and party.calls == 0


def test_the_names_may_come_one_after_the_other(party):
    party.say("Ketten játszunk, kvízezzünk!")
    said = party.say("Panni.")
    assert has(said, "group.name.more") and "Panni" in said and party.calls == 0 and names(party) == ["Panni"]
    party.say("Zsombi!")
    assert names(party) == ["Panni", "Zsombi"] and isinstance(party.game, quiz.Quiz)


def test_names_answer_the_question_who_is_there(party):
    assert party.say("Kvízezzünk!") and party.real.kids_question
    said = party.say("Panni és Zsombi.")
    assert has(said, "group.first") and isinstance(party.game, quiz.Quiz) and party.real.kids_question is None


@pytest.mark.parametrize("text", ["Panni vagyok!", "Én Panni vagyok.", "Panni!"])
def test_one_name_asks_who_else_plays(party, text):
    party.say("Hárman játszunk, kvízezzünk!")
    assert has(party.say(text), "group.name.more") and party.calls == 0 and party.group.asked == group.NAMES
    said = party.say("Zsombi.")
    assert has(said, "group.name.more") and "Zsombi" in said and names(party) == ["Panni", "Zsombi"]
    assert has(party.say("Lili vagyok!"), "group.first") and names(party) == ["Panni", "Zsombi", "Lili"]


def test_one_name_beside_the_count_asks_who_else_plays(party):
    assert has(party.say("Ketten játszunk, Panni!"), "group.name.more") and party.group.asked == group.NAMES and party.calls == 0
    assert has(party.say("Zsombi!"), "group.hello") and names(party) == ["Panni", "Zsombi"]


@pytest.mark.parametrize("text", ["Titok.", "Semmi.", "Éhes vagyok.", "Kutya.", "Panni?", "Nem Panni vagyok.", "Várj!"])
def test_what_is_no_name_is_left_to_the_model(party, text):
    party.say("Ketten játszunk, kvízezzünk!")
    said = party.say(text, "Jó. És hogy hívnak titeket?")
    assert not has(said, "group.name.more") and (party.group is None or not party.group.players)


def test_the_same_name_again_is_left_to_the_model(party):
    party.say("Ketten játszunk, kvízezzünk!")
    party.say("Panni.")
    party.say("Panni.", "És a másik gyerek?")
    assert party.calls == 1 and names(party) == ["Panni"]


def test_one_name_the_model_has_understood_asks_who_else_plays(party):
    party.say("Ketten játszunk, kvízezzünk!")
    said = party.say("Hát, az én nevem az a Panni, tudod!", [("start_mode", dict(kind="quiz", players=[dict(name="Panni")]))])
    assert has(said, "group.name.more") and names(party) == ["Panni"] and party.game is None
    assert has(party.say("Zsombi!"), "group.first") and isinstance(party.game, quiz.Quiz)


def test_one_name_that_was_not_heard_changes_nothing(party):
    party.say("Ketten játszunk, kvízezzünk!")
    party.say("Panni.", heard=False)
    assert names(party) == [] and party.group.asked == group.NAMES


@pytest.mark.parametrize("reply", ["Nem mondjuk meg.", "Titok!", "Nem."])
def test_without_names_it_is_a_game_for_several_children(party, reply):
    party.say("Ketten játszunk, kvízezzünk!")
    if reply == "Nem mondjuk meg.":  # Not in the list of plain refusals: the model starts it.
        party.say(reply, [("start_mode", dict(kind="quiz"))])
    else:
        party.say(reply)
    assert isinstance(party.game, quiz.Quiz) and party.group is None and party.real.kids_person.group
    assert party.say(party.right()) and "Kivel" not in " ".join(party.real.said)


def test_more_than_four_play_in_pairs(party):
    assert has(party.say("Öten vagyunk, kvízezzünk!"), "group.too_many")
    party.say("Igen!")
    assert isinstance(party.game, quiz.Quiz) and party.real.kids_person.group and party.group is None


def test_without_a_game_one_is_offered(party):
    said = party.say("Panni és Zsombi vagyunk.")
    assert has(said, "group.hello") and has(said, "group.offer")
    said = party.say("Találós kérdést!")
    assert isinstance(party.game, humor.Riddle) and has(said, "group.first")


def test_the_running_game_goes_on_with_the_group(party):
    party.say("Panni vagyok, kvízezzünk!")
    party.say("Ketten játszunk!")
    assert has(party.say("Panni és Zsombi."), "group.first") and isinstance(party.game, quiz.Quiz)


# --- Age and level -------------------------------------------------------------------------------------------------------

def test_an_unknown_age_is_asked_at_the_first_turn_only(party):
    said = party.say("Panni és Lili vagyunk, kvízezzünk!")
    assert not has(said, "group.age")
    said = party.say(party.right())
    assert has(said, "group.age") and "Lili" in said and party.group.asked == group.AGE
    said = party.say("Tíz.")
    assert party.game.item["band"] == "10-13" and has(said, "group.next") and party.turn == "Lili"
    party.say(party.right())
    assert not has(party.say(party.right()), "group.age")
    assert "Lili" not in [m["name"] for m in party.real.services.family.members(HOME)]


def test_no_age_starts_easy_and_two_right_answers_make_it_harder(party):
    party.say("Lili és Panni vagyunk, kvízezzünk!")
    party.say("Nem mondom meg.")
    levels = []
    for _ in range(6):
        levels.append((party.turn, party.game.item["band"]))
        party.say(party.right())
    assert levels == [("Lili", "4-6"), ("Panni", "4-6")] * 2 + [("Lili", "7-9"), ("Panni", "4-6")]


def test_after_a_turn_of_talk_a_number_is_for_the_model(party):
    party.say("Lili és Panni vagyunk, kvízezzünk!")
    party.say("Miért kérdezed ezt tőlünk, te robot?", "Hogy neked valót kérdezzek.")
    assert party.group.asked == group.AGE and "how old" in entry.waiting(party.real)
    party.say("Hét.", [("start_mode", dict(kind="quiz", age=7))])
    assert party.calls == 1 and party.turn == "Lili" and party.game.item["band"] == "7-9"


def test_an_age_said_in_a_group_is_never_stored(party):
    party.family(Lili=None)
    party.say("Lili és Panni vagyunk, kvízezzünk!")
    party.say("Hét.")
    party.say("Panni vagyok, kiszállok.")
    party.say("Kvízezzünk!")
    assert party.game.item["band"] == "7-9"
    assert "7" not in str([m.get("age") for m in party.real.services.family.members(HOME) if m["name"] == "Lili"])


# --- Turns ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("request_, kind", [("kvízezzünk!", quiz.Quiz), ("mondj egy találós kérdést!", humor.Riddle), ("játsszunk szókitalálót!", games.WordGame)])
def test_the_next_question_comes_at_once_and_fits_the_next_player(party, request_, kind):
    party.say(f"Panni és Marci vagyunk, {request_}")
    before = party.game
    with patch.object(party.real.services.family, "remember") as stored:
        said = party.say(party.right())
    assert isinstance(party.game, kind) and party.game is not before and party.turn == "Marci" and not stored.called
    assert has(said, "group.right.name") and "Panni" in said and has(said, "group.next")
    assert not any(has(said, key) for key in ("quiz.next", "quiz.right", "riddle.right", "word.right", "game.again"))
    assert party.group.players[1].listener.band["id"] == "10-13"
    if kind is not humor.Riddle:
        assert party.game.item["band"] == "10-13"


@pytest.mark.parametrize("request_", ["kvízezzünk!", "mondj egy találós kérdést!", "játsszunk szókitalálót!"])
def test_a_miss_asks_another_player_and_then_helps_itself(party, request_):
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    first = party.game
    said = party.say(party.wrong())
    assert has(said, "group.help") and "Zsombi" in said and party.turn == "Panni" and party.game.item == first.item
    assert not has(said, "quiz.wrong") and not has(said, "riddle.wrong") and not has(said, "word.miss")
    said = party.say(party.wrong())
    if isinstance(first, quiz.Quiz):
        assert first.item["answer"] in said and party.turn == "Zsombi"
    else:
        given = getattr(party.game, "riddle", party.game)
        assert given.hints_given == 1 and given.item["hints"][0] in said and party.turn == "Panni"
        for _ in range(4):
            if party.turn == "Panni":
                said = party.say(party.wrong())
        assert party.turn == "Zsombi" and party.group.together == 0


def test_a_yes_to_help_keeps_the_question_and_the_team_is_praised(party):
    party.say(TWO)
    party.say(party.wrong())
    asked = party.game.item
    assert has(party.say("Igen!"), "group.help.yes") and party.game.item == asked and party.group.helped
    said = party.say(party.right())
    assert has(said, "group.right.team") and not has(said, "group.right.name") and party.group.together == 1 and party.turn == "Zsombi"


@pytest.mark.parametrize("request_", ["kvízezzünk!", "mondj egy találós kérdést!", "játsszunk szókitalálót!"])
def test_a_no_to_help_is_no_wrong_answer(party, request_):
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    party.say(party.wrong())
    before = party.game
    said = party.say("Nem.")
    if isinstance(before, quiz.Quiz):
        assert before.item["answer"] in said and party.turn == "Zsombi"
    else:
        assert getattr(before, "riddle", before).item["hints"][0] in said and party.turn == "Panni"


def test_a_requested_hint_is_no_miss(party):
    party.say("Panni és Zsombi vagyunk, játsszunk szókitalálót!")
    assert not has(party.say("Segítség!"), "group.help") and party.group.asked == "" and not party.group.helped


def test_only_a_sure_answer_is_praised_by_name(party):
    party.say(TWO)
    said = party.say("Én tudom! " + party.right())
    assert has(said, "group.right.team") and party.turn == "Zsombi"
    said = party.say("Zsombi vagyok, " + party.right())
    assert has(said, "group.right.name") and party.turn == "Panni"


@pytest.mark.parametrize("before", ["Zsombi: ", "Zsombi vagyok, én tudom, ", "Zsombi súgott! "])
def test_a_shouted_answer_counts_and_the_player_gets_another_question(party, before):
    party.say(TWO)
    first = party.game.item
    said = party.say(before + party.right())
    assert party.turn == "Panni" and party.game.item != first and party.game.item["band"] == "4-6" and first["explanation"] in said
    assert "Panni" in said and not has(said, "group.right.name") and not has(said, "group.wait") and party.calls == 0
    assert has(party.say(before + party.right()), "group.wait") and party.turn == "Panni"
    party.say(party.right())
    assert party.turn == "Zsombi" and party.group.shouts == 0


def test_a_full_round_asks_once_whether_to_go_on(party):
    party.say(TWO)
    asked = [has(party.say(party.right()), "group.round") for _ in range(10)]
    assert asked == [False] * 9 + [True] and party.group.asked == group.MORE
    assert has(party.say("Igen, mehet!"), "group.next") and party.turn == "Panni"
    assert not has(party.say(party.right()), "group.round")


def test_no_more_rounds_end_with_what_really_happened(party):
    party.say(TWO)
    party.say(party.wrong())
    party.say(party.right())
    for _ in range(9):
        party.say(party.right())
    said = party.say("Nem, köszönjük.") if party.group.asked != group.MORE else party.say("Nem.")
    assert has(said, "group.fact.help") and has(said, "group.end") and party.game is None


@pytest.mark.parametrize("request_", ["kvízezzünk!", "mondj egy találós kérdést!", "játsszunk szókitalálót!", "játsszunk memóriát!"])
def test_a_stop_says_goodbye_to_all(party, request_):
    party.board.subscribe()
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    said = party.say("Hagyjuk abba!")
    assert has(said, "group.end") and not has(said, "group.fact.help") and not has(said, "group.fact.pairs") and party.game is None and party.calls == 0


def test_after_help_only_the_one_who_says_the_name_is_praised(party):
    party.say(TWO)
    party.say(party.wrong())
    assert has(party.say("Panni vagyok, " + party.right()), "group.right.name")


def test_a_question_beside_the_answer_is_for_the_model_and_the_turn_passes_later(party):
    party.say(TWO)
    first = party.game.item
    party.say(party.right() + " Miért kék az ég?", "Úgy van! Jöhet a következő?")
    assert party.calls == 1 and party.game.solved and party.turn == "Panni" and party.group.done
    party.say("Igen!")
    assert party.turn == "Zsombi" and party.game.item != first


def test_a_taken_back_answer_ends_nothing(party):
    party.say(TWO)
    party.say("Mégse!", "Rendben, gondolkodj!")
    assert party.group.mode == "quiz" and party.turn == "Panni"


# --- Memory --------------------------------------------------------------------------------------------------------------

def pair(game):
    left = [i for i in range(len(game.cards)) if i not in game.found]
    return next((a + 1, b + 1) for a in left for b in left if a < b and game.cards[a] == game.cards[b])


def miss(game):
    left = [i for i in range(len(game.cards)) if i not in game.found]
    return next((a + 1, b + 1) for a in left for b in left if a < b and game.cards[a] != game.cards[b])


def test_a_pair_keeps_the_turn_and_a_miss_passes_it(party):
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    assert "Memória – Panni" in shown(party.board) and len(party.game.cards) == 6
    said = party.say("%d és %d" % miss(party.game))
    assert has(said, "group.memory.next") and party.turn == "Zsombi" and "Memória – Zsombi" in shown(party.board)
    said = party.say("%d és %d" % pair(party.game))
    assert has(said, "group.memory.again") and party.turn == "Zsombi" and said.index("pár") < said.rindex("Zsombi")
    party.say("%d és %d" % pair(party.game))
    said = party.say("%d és %d" % pair(party.game))
    assert has(said, "group.round") and not has(said, "game.again")
    said = party.say("Nem.")
    assert has(said, "group.fact.pairs") and "három" in said


def test_two_pairs_at_once_keep_the_rules_of_the_turn(party):
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    a, b = pair(party.game)
    c, d = miss(replace(party.game, found=frozenset({a - 1, b - 1})))
    said = party.say(f"{a} és {b}, {c} és {d}")  # The pair keeps the turn, so the miss is Panni's, too.
    assert party.game.found == {a - 1, b - 1} and party.group.pairs == 1
    assert has(said, "group.memory.next") and not has(said, "group.memory.again") and party.turn == "Zsombi"
    one = pair(party.game)
    two = pair(replace(party.game, found=party.game.found | {n - 1 for n in one}))
    assert has(party.say("%d és %d, " % one + "%d és %d" % two), "group.round") and party.group.pairs == 3


@pytest.mark.parametrize("who_, cards", [("Lili és Bence", 8), ("Panni és Bence", 6), ("Marci és Bence", 8), ("Marci és Zsombi", 8)])
def test_a_player_of_unknown_age_counts_as_the_middle_in_memory(party, who_, cards):
    party.board.subscribe()
    party.say(f"{who_} vagyunk, játsszunk memóriát!")
    assert len(party.game.cards) == cards


def test_a_wish_in_memory_says_nothing_about_an_unknown_player(party):
    party.board.subscribe()
    party.say("Lili és Bence vagyunk, játsszunk memóriát!")
    said = party.say("Nehezebbet!", [("start_mode", dict(kind="memory"))])
    assert has(said, "level.up") and len(party.game.cards) == 12 and [player.level for player in party.group.players] == [0, 0]
    assert has(party.say("Nehezebbet!", [("start_mode", dict(kind="memory"))]), "level.top")


HARDER, EASIER = "Nehezebbet!", "Könnyebbet!"


@pytest.mark.parametrize("players, wishes", [
    ("Lili és Zsombi", [(HARDER, "up", 12), (HARDER, "top", 12), (EASIER, "down", 8), (EASIER, "down", 6), (EASIER, "bottom", 6), (HARDER, "up", 8)]),
    ("Lili, Bence és Zsombi", [(HARDER, "up", 12), (EASIER, "down", 8)]), ("Lili, Bence, Zsombi és Marci", [(HARDER, "up", 12), (HARDER, "top", 12), (EASIER, "down", 8)]),
    ("Zsombi és Kati", [(HARDER, "up", 12)]), ("Panni és Lili", [(EASIER, "bottom", 6), (HARDER, "up", 8), (HARDER, "up", 12)]),
    ("Panni és Zsombi", [(HARDER, "up", 8), (HARDER, "up", 12), (EASIER, "down", 8)]), ("Marci és Dani", [(HARDER, "top", 12), (EASIER, "down", 8)])])
def test_a_wish_in_memory_changes_the_cards_for_all(party, players, wishes):
    party.family(Kati=9, Dani=15)
    party.board.subscribe()
    party.say(f"{players} vagyunk, játsszunk memóriát!")
    for wish, line, cards in wishes:
        said = party.say(wish, [("start_mode", dict(kind="memory"))])
        assert has(said, f"level.{line}") and len(party.game.cards) == cards, (wish, said)


def test_children_without_names_get_the_middle(party):
    party.board.subscribe()
    party.say("Játsszunk memóriát az unokáimnak!", [("start_mode", dict(kind="memory"))])
    assert len(party.game.cards) == 8 and party.real.kids_question is None


def test_one_card_does_not_pass_the_turn(party):
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    party.say("1")
    assert party.turn == "Panni" and "Memória – Panni" in shown(party.board)


def test_one_pair_alone_is_no_fact(party):
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    party.say("%d és %d" % pair(party.game))
    assert not has(party.say("Hagyjuk abba!"), "group.fact.pairs")


# --- Joining and leaving -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["Én is játszom, Marci vagyok!", "Marci vagyok, én is játszom!", "Marci is játszik!"])
def test_a_newcomer_comes_after_the_current_player(party, text):
    party.say(TWO)
    asked = party.game.item
    said = party.say(text)
    assert has(said, "group.joined") and names(party) == ["Panni", "Marci", "Zsombi"] and party.game.item == asked and asked["question"] in said
    party.say(party.right())
    assert party.turn == "Marci"


def test_a_fifth_child_brings_the_offer_of_pairs(party):
    party.say("Panni, Zsombi, Bence és Lili vagyunk, kvízezzünk!")
    asked = party.game.item
    assert has(party.say("Marci is játszik!"), "group.too_many") and party.game.item == asked
    party.say("Nem.")
    assert party.game.item == asked and len(names(party)) == 4


def test_a_brother_cannot_send_somebody_away(party):
    party.say("Panni, Marci és Zsombi vagyunk, kvízezzünk!")
    asked = party.game.item
    said = party.say("Marci már nem játszik!")
    assert has(said, "group.leave.ask") and "Marci" in said and len(names(party)) == 3
    assert has(party.say("Nem!"), "group.stay") and len(names(party)) == 3 and party.game.item == asked
    party.say("Marci már nem játszik!")
    assert has(party.say("Igen."), "group.left") and names(party) == ["Panni", "Zsombi"] and party.game.item == asked and party.turn == "Panni"


def test_a_game_answer_means_that_nobody_leaves(party):
    party.say(TWO)
    party.say("Panni már nem játszik!")
    party.say(party.right())
    assert names(party) == ["Panni", "Zsombi"] and party.turn == "Zsombi" and party.group.asked == ""


def test_who_leaves_is_asked_when_it_is_not_said(party):
    party.say("Panni, Marci és Zsombi vagyunk, kvízezzünk!")
    assert has(party.say("Én már nem játszom."), "group.leave.who")
    assert has(party.say("Panni vagyok."), "group.left") and names(party) == ["Marci", "Zsombi"]
    assert party.turn == "Marci" and party.game.item["band"] == "10-13"  # The question was Panni's.


def test_a_visitor_who_only_comes_along_is_no_player(party):
    party.say(TWO)
    party.say("Anya is jön!", "De jó!")
    assert names(party) == ["Panni", "Zsombi"]


def test_a_parent_plays_too(party):
    party.say("Anya és Panni vagyunk, kvízezzünk!")
    assert party.turn == "Anya" and party.game.item["band"] == "14-16"


def test_tic_tac_toe_stays_a_game_for_one(party):
    party.board.subscribe()
    party.say(TWO)
    party.say("Játsszunk amőbát!")
    assert isinstance(party.game, games.TicTacToe) and party.real.kids_question is None
    party.say("B2")
    party.say("Kvízezzünk!")
    assert isinstance(party.game, quiz.Quiz) and names(party) == ["Panni", "Zsombi"]


def test_the_button_drops_the_open_question(party):
    party.say("Ketten játszunk, kvízezzünk!")
    group.unask(party.real)
    assert party.group is None
    party.say(TWO)
    party.say("Panni már nem játszik!")
    group.unask(party.real)
    assert party.group.asked == "" and len(names(party)) == 2


def test_the_last_one_goes_on_alone(party):
    party.say(TWO)
    party.say("Panni vagyok, én már nem játszom.")
    assert party.group is None and party.real.kids_person.name == "Zsombi" and party.game.item["band"] == "7-9"
    said = party.say(party.right())
    assert has(said, "quiz.next") and not has(said, "group.right.name")
    party.say("Igen!")
    assert party.game.item["band"] == "7-9"


def test_the_last_one_keeps_the_open_question(party):
    party.say(TWO)
    asked = party.game.item
    party.say("Zsombi vagyok, kiszállok.")
    assert party.group is None and party.real.kids_person.name == "Panni" and party.game.item == asked


# --- Wishes and tales ----------------------------------------------------------------------------------------------------

def test_an_easy_one_for_the_other_child_waits_for_its_turn(party):
    party.say("Panni és Marci vagyunk, játsszunk szókitalálót!")
    word = party.game.item
    said = party.say("Nekem is mondj egy könnyű szót!")
    assert has(said, "group.easy") and "Marci" in said and not has(said, "group.wait") and party.game.item == word and party.turn == "Panni"
    party.say(party.right())
    assert party.turn == "Marci" and party.game.item["band"] == "7-9"


@pytest.mark.parametrize("text", ["Nekem is kérek egyet!", "Nekem is mondj egy nehezet!"])
def test_another_wish_of_the_other_child_names_the_one_who_thinks(party, text):
    party.say(TWO)
    said = party.say(text)
    assert has(said, "group.wait") and "Panni" in said and not has(said, "group.easy")


def test_no_easy_cards_are_promised(party):
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    assert has(party.say("Nekem is mondj egy könnyűt!"), "group.wait")


def test_harder_is_for_the_player_whose_turn_it_is(party):
    party.say(TWO)
    said = party.say("Nehezebbet!")
    assert has(said, "level.up.asks") and party.turn == "Panni" and party.game.item["band"] == "7-9"
    party.say(party.right())
    assert party.game.item["band"] == "7-9" and party.group.players[1].level == 0


def test_beyond_the_last_band_a_player_gets_hard_questions(party):
    party.say("Szia, Anna meg Bence van itt, mindketten tizenöt évesek, valami kvízfélét szeretnénk!", [("start_mode", dict(kind="quiz", players=[dict(name="Anna", age=15), dict(name="Bence", age=15)]))])
    turn = party.turn
    assert party.game.item["band"] == "14-16" and not party.game.item.get("hard")
    assert has(party.say("Nehezebbet!"), "level.up.asks") and party.game.item["hard"] and party.turn == turn
    assert has(party.say("Nehezebbet!"), "level.top") and party.game.item["hard"]
    assert has(party.say("Könnyebbet!"), "level.down.asks") and not party.game.item.get("hard")


def test_easier_beside_the_quiz_leads_out_of_the_last_band_at_once(party):
    player = group.Player(name="Anna", age=15, level=1)
    for mode, level in (("riddle", -1), ("quiz", 0)):
        assert group._wished(group.Group(players=(player,), mode=mode), 0, -1).players[0].level == level, mode


def test_a_tale_is_for_the_youngest(party):
    party.say("Marci és Panni vagyunk. Mesélj egy mesét!", "Egyszer volt, hol nem volt.")
    assert party.real.story_active and party.real.kids_story.listener.age == 5 and not party.real.kids_story.question
    party.say(TWO)
    party.say("Mesélj egy mesét!", "Egyszer volt, hol nem volt.")
    assert party.real.kids_story.listener.age == 5


# --- Forgetting ----------------------------------------------------------------------------------------------------------

def test_a_long_silence_and_another_robot(party):
    party.say(TWO)
    assert group.current(NS(**{**vars(party.real), "kids_group": None})) is None
    party.real.kids_group = replace(party.real.kids_group, used=party.real.kids_group.used - games.IDLE_SECONDS)
    party.real.active_riddle = None
    assert party.group is None and not party.real.kids_person.name
    assert party.say("Kvízezzünk!") and party.real.kids_question.step == who.NAME


def test_an_unheard_reply_changes_no_turn(party):
    party.say("Ketten játszunk, kvízezzünk!")
    party.say("Panni és Zsombi.", heard=False)
    assert party.group.asked == group.NAMES
    party.say("Panni és Zsombi.")
    assert party.turn == "Panni" and isinstance(party.game, quiz.Quiz)


def test_no_name_in_the_log_and_no_guest_in_the_store(party, caplog):
    with caplog.at_level(logging.DEBUG, logger="core.kids"):
        party.say("Lili és Bence vagyunk, kvízezzünk!")
        party.say("Hat éves vagyok.")
        with patch.object(group, "_judge", side_effect=RuntimeError("Lili")):
            party.say(party.right())
    assert party.group and not re.search("Lili|Bence", caplog.text) and "Lili" not in repr(party.group)
    assert {m["name"] for m in party.real.services.family.members(HOME)} == {"Panni", "Zsombi", "Marci"}


# --- The model -----------------------------------------------------------------------------------------------------------

def test_the_model_passes_on_the_players(party):
    text = "Szia, én Panni vagyok, ő meg a barátom, Lili, ő hét, és kvízt szeretnénk!"
    party.say(text, [("start_mode", dict(kind="quiz", players=[dict(name="Panni"), dict(name="Lili", age=7), dict(name="Bence", age=9)]))])
    assert names(party) == ["Panni", "Lili"] and party.group.players[1].age == 7 and isinstance(party.game, quiz.Quiz)


@pytest.fixture
def memory(party):
    """family_memory for the model; the names it has stored."""
    plugin = importlib.import_module("plugins_func.functions.family_memory")
    stored, real = [], party.real
    before = real.func_handler.handle_llm_function_call

    async def handle(conn, data, **more):
        return plugin.family_memory(conn, **json.loads(data["arguments"])) if data["name"] == "family_memory" else await before(conn, data, **more)
    store = NS(remember=lambda home, name, *rest: (stored.append(name), (True, "Megjegyeztem."))[1])
    with patch.object(real.func_handler, "handle_llm_function_call", handle), patch.object(plugin, "_store", return_value=store):
        yield stored


SAVE = ("family_memory", dict(action="remember", name="Lili", source="introduced", reply="Szia, Lili! Mindjárt kezdjük."))


@pytest.mark.parametrize("text", [
    "A húgom Lili, jegyezd meg! Kvízezzünk!", "Tanuld meg, hogy a húgom Lili! Kvízezzünk!", "Írd fel, hogy Lili a húgom, és kvízezzünk!",
    "Tedd el az emlékeid közé, hogy ő Lili! Kvízezzünk!", "Lili a kislányom, hatéves, szereti a dínókat. Kvízezzünk!"])
def test_a_wish_to_play_alone_keeps_nothing_from_the_memory(party, memory, text):
    party.say(text, [SAVE])
    assert memory == ["Lili"]


def test_one_player_passed_on_is_still_stored(party, memory):
    party.say("Lili a kislányom, hatéves, szereti a dínókat. Kvízezzünk!", [("start_mode", dict(kind="quiz", players=[dict(name="Lili")])), SAVE])
    assert memory == ["Lili"]


@pytest.mark.parametrize("first", [True, False])
def test_players_are_not_stored_in_the_same_answer(party, memory, first):
    start = ("start_mode", dict(kind="quiz", players=[dict(name="Lili"), dict(name="Bence")]))
    said = party.say("Lili meg a Bence olyan kvízeset szeretne ám!", [SAVE, start] if first else [start, SAVE])
    assert memory == [] and "Mindjárt" not in said and names(party) == ["Lili", "Bence"] and party.calls == 1


@pytest.mark.parametrize("text", ["Ő itt Lili, az új barátnőm.", "Jegyezd meg, hogy ő Lili! És kvízezzünk!", "Lili nagyon szereti a kvízt."])
def test_other_introductions_are_still_stored(party, memory, text):
    party.say(text, [SAVE])
    assert memory == ["Lili"]


def test_names_given_for_the_group_are_not_stored(party, memory):
    party.say("Ketten játszunk, kvízezzünk!")
    party.say("Hát, ő itt a Lili, tudod, a barátnőm!", [SAVE], [("start_mode", dict(kind="quiz", players=[dict(name="Lili")]))])
    assert memory == [] and names(party) == ["Lili"]


def test_one_name_makes_no_group_and_an_invented_age_does_not_count(conn):  # noqa: F811
    wish = lambda text, *rows: group.passed_on(conn, entry.choice("quiz", players=list(rows)), text, ("quiz", ""))  # noqa: E731
    assert wish("Lili kvízezne velem.", dict(name="Lili"), dict(name="Bence")) is None
    plan = wish("Lili meg a Bence kvízezne.", dict(name="Lili", age=7), dict(name="Bence"))
    assert [player.age for player in plan.group.players] == [None, None]


@pytest.mark.parametrize("value", [None, "Lili", [1, None], [{"age": 3}], [["x"]], {"name": "Lili"}])
def test_damaged_players_do_no_harm(value):
    assert entry.choice("quiz", players=value).players == ()


def test_the_model_adds_a_player_to_the_open_game(party):
    party.say(TWO)
    asked = party.game.item
    said = party.say("A bátyám, Marci is szeretne ám beszállni hozzánk!", [("start_mode", dict(kind="quiz", players=[dict(name="Marci")]))])
    assert has(said, "group.joined") and names(party) == ["Panni", "Marci", "Zsombi"] and party.game.item == asked


def test_a_move_the_model_passes_on_belongs_to_the_turn(party):
    party.say(TWO)
    answer = party.game.item["answer"]
    party.say(f"Figyelj csak, az a helyzet, hogy szerintem az lesz a jó neked, hogy {answer}, mert azt láttam a múltkor!",
              [("start_mode", dict(kind="move", topic=answer))])
    assert party.turn == "Zsombi" and isinstance(party.game, quiz.Quiz) and not party.game.solved


def test_the_model_ends_it(party):
    party.say(TWO)
    said = party.say("Na jó, mi inkább kimegyünk a kertbe focizni egyet.", [("start_mode", dict(kind="stop"))])
    assert has(said, "group.end") and party.game is None


def test_what_the_model_reads(party):
    party.say(TWO)
    block = state.block(party.real)
    assert '["Panni", "Zsombi"]' in block and "turn of \"Panni\"" in block and len(group.rules(party.real)) <= 3
    assert party.game.item["answer"] not in " ".join(group.rules(party.real)) and entry.waiting(party.real) == ""
    party.real.active_riddle = None
    assert "<group>" in entry.waiting(party.real) and "kind quiz" in entry.waiting(party.real)
    party.real.kids_group = None
    assert entry.waiting(party.real) == "" and state.block(party.real) == ""


def test_talk_keeps_the_question_and_the_turn(party):
    party.say(TWO)
    asked = party.game.item
    party.say("Képzeld, tegnap láttunk egy hatalmas kutyát a parkban!", "Hű, de jó!")
    assert party.calls == 1 and party.game.item == asked and party.turn == "Panni"
    sent = json.dumps(party.real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    assert "Several children play in turn" in sent
    party.say(party.right())
    assert party.turn == "Zsombi"


def test_every_line_of_the_group_is_used():
    source = Path(group.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r"\"(group\.[a-z._]+)\"", source))
    assert used == {key for key in lines.catalog() if key.startswith("group.")}


# --- What stands beside a move: the same as for one player ------------------------------------------------------------------

@pytest.mark.parametrize("start", ["Panni vagyok, kvízezzünk!", TWO])
@pytest.mark.parametrize("beside, counts", [("Miért kék az ég?", True), ("Unom.", True), ("Mégse!", False), ("Hagyjuk abba!", False), ("Felhívod anyát?", False)])
def test_what_stands_beside_an_answer_counts_as_for_one_player(party, start, beside, counts):
    party.say(start)
    asked = party.game.item
    party.say(f"{party.right()} {beside}", "Értem.")
    assert party.calls == 1 and party.game.item == asked and party.game.solved is counts
    assert party.group is None or party.turn == "Panni" and party.group.done is counts


@pytest.mark.parametrize("text", ["Unom.", "Mégse!", "Unom ezt az egészet."])
def test_boredom_alone_leaves_the_game_to_the_model(party, text):
    party.say(TWO)
    asked = party.game.item
    party.say(text, "Játsszunk valami mást?")
    assert party.calls == 1 and party.game.item == asked and not party.game.solved and party.turn == "Panni" and names(party) == ["Panni", "Zsombi"]


def test_a_stop_beside_an_answer_ends_it_through_the_model(party):
    party.say(TWO)
    said = party.say(f"{party.right()} Unom, hagyjuk abba!", [("start_mode", dict(kind="stop"))])
    assert has(said, "group.end") and party.game is None


def test_a_miss_with_a_question_beside_it_asks_for_help_through_the_model(party):
    party.say(TWO)
    party.say(f"{party.wrong()} Miért kék az ég?", "A fény miatt.")
    assert has(party.real.kids_judged[1], "group.help") and party.group.asked == group.HELP and party.turn == "Panni"
    assert has(party.say("Igen!"), "group.help.yes")
    party.say(f"{party.wrong()} Miért kék az ég?", "A fény miatt.")
    assert party.game.item["answer"] in party.real.kids_judged[1] and party.group.done and party.turn == "Panni"
    party.say("Jöhet!")
    assert party.turn == "Zsombi"


@pytest.mark.parametrize("request_", ["mondj egy találós kérdést!", "játsszunk szókitalálót!"])
def test_a_miss_the_model_passes_on_beside_a_question_asks_for_help_once(party, request_):
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    guess = party.wrong()
    move = [("start_mode", dict(kind="move", topic=guess))]
    party.say(f"{guess} Miért kék az ég?", move, "A fény miatt.")
    assert has(party.real.kids_judged[1], "group.help") and party.group.helped and party.group.asked == group.HELP
    party.say(f"{guess} Miért kék az ég?", move, "A fény miatt.")
    given = getattr(party.game, "riddle", party.game)
    assert given.hints_given == 1 and given.item["hints"][0] in party.real.kids_judged[1] and party.turn == "Panni"


def memory_miss_with_a_question(party):
    """A miss passes the turn, and the model speaks the result."""
    party.board.subscribe()
    party.say("Panni és Zsombi vagyunk, játsszunk memóriát!")
    party.say("%d és %d! Miért kék az ég?" % miss(party.game), "A fény miatt.", heard=False)
    assert party.calls == 1 and party.game.tries == 1 and has(party.real.kids_judged[1], "group.memory.next")
    return party.real.sentence_id


@pytest.mark.parametrize("filler", [True, False])
def test_the_board_waits_for_the_voice(party, filler):
    sid = memory_miss_with_a_question(party)
    assert "Memória – Panni" in shown(party.board)
    if filler:
        party.real._robot_filler = dict(sid=sid, phrase="Hmm, gondolkodom...", done=True)
        packet(party.real, sid, "Hmm, gondolkodom...")
        assert "Memória – Panni" in shown(party.board)
    packet(party.real, sid, "A fény miatt.")
    assert "Memória – Zsombi" in shown(party.board) and party.turn == "Zsombi"


@pytest.mark.parametrize("ends", [lambda real: setattr(real, "client_abort", True), lambda real: setattr(real, "sentence_id", "next")])
def test_a_judged_move_that_is_cut_off_passes_the_turn_like_its_picture(party, ends):
    memory_miss_with_a_question(party)

    async def cut():
        party.real.loop = asyncio.get_running_loop()
        ends(party.real)
        await asyncio.sleep(0)
    asyncio.run(cut())
    assert "Memória – Zsombi" in shown(party.board) and party.turn == "Zsombi" and party.game.tries == 1


# --- Names and ages stay together -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, who_", [("Bence vagyok, és én már hét éves.", "Bence"), ("Bence vagyok, és én már hét éves.", ""), ("Hát ő a Bence, ő hét éves!", "Bence")])
def test_the_age_of_another_child_is_not_given_to_the_one_who_was_asked(party, text, who_):
    party.say("Lili és Panni vagyunk, kvízezzünk!")
    party.say(text, [("start_mode", dict(kind="quiz", who=who_, age=7))], "És Lili?")
    assert {player.name: player.age for player in party.group.players}.items() >= {"Lili": None, "Panni": 5}.items()


def test_the_age_of_another_player_goes_to_that_player(party):
    party.say("Lili és Bence vagyunk, kvízezzünk!")
    party.say("Hát, a Bence hét éves, az biztos, de én nem tudom!", [("start_mode", dict(kind="quiz", who="Bence", age=7))], "És te?")
    assert [player.age for player in party.group.players] == [None, 7]


@pytest.mark.parametrize("start", ["Marcsi és Panni vagyunk, kvízezzünk!", "Marcika és Panni vagyunk, kvízezzünk!"])
def test_a_name_that_only_sounds_alike_brings_no_age(party, start):
    party.say(start)
    assert party.group.player.age is None


def test_who_introduces_somebody_new_takes_no_players_place(party):
    party.say(TWO)
    party.say("Bence vagyok!", "Szia, Bence! Te is játszol?")
    assert names(party) == ["Panni", "Zsombi"] and party.turn == "Panni" and [player.age for player in party.group.players] == [5, 8]


def test_the_easiest_level_is_only_named_to_who_has_just_played(party):
    party.say("Panni és Zsombi vagyunk!")
    assert not has(party.say("Kérek egy könnyű kvízt!"), "level.bottom")


# --- After the group, and other findings of the review ------------------------------------------------------------------------

@pytest.mark.parametrize("before", [["Lili vagyok, hét éves, kvízezzünk!", "Lili és Bence vagyunk!"], ["Lili és Bence vagyunk, kvízezzünk!"]])
def test_a_lesson_after_a_group_belongs_to_no_child_of_the_home(party, before):
    home = party.real.services
    with patch.object(who, "_home", side_effect=lambda conn, services: (HOME, [dict(name="Panni", grade=1)], home.family.members(HOME))):
        for text in before:
            party.say(text)
        during = who.resolve(party.real, home, "Tanuljunk matekot!", lesson=True)
        party.say("Hagyjuk abba!")
        after = who.resolve(party.real, home, "Tanuljunk matekot!", lesson=True)
    assert not (during.name or during.profile or after.name or after.profile)


def goodbye(party):
    party.say(TWO)
    assert has(party.say("Hagyjuk abba!"), "group.end") and party.group is None and party.game is None


def test_a_child_who_comes_after_the_goodbye_plays_alone(party):
    goodbye(party)
    said = party.say("Marci vagyok, kvízezzünk!")
    assert party.group is None and "Panni" not in said and party.game.item["band"] == "10-13" and party.real.kids_person.name == "Marci"
    party.say("Hagyjuk abba!")
    party.say("Játsszunk megint!", "Mit játsszunk?")
    assert party.group is None


def test_who_wants_to_play_alone_ends_the_group_for_good(party):
    goodbye(party)
    party.say("Marci vagyok, egyedül szeretnék ma kvízezni.", [("start_mode", dict(kind="quiz", who="Marci"))])
    assert party.group is None and party.game.item["band"] == "10-13"


def test_alone_without_a_name_ends_it_too(party):
    goodbye(party)
    party.say("Most egyedül szeretnék lenni.", "Rendben.")
    party.say("Játsszunk megint!", "Mit játsszunk?")
    assert party.group is None


def test_a_wish_without_a_name_after_the_goodbye_asks_who_plays(party):
    goodbye(party)
    party.say("Kvízezzünk!")
    assert party.real.kids_question.step == who.NAME and party.group is None
    party.say("Panni és Zsombi.")
    assert names(party) == ["Panni", "Zsombi"] and isinstance(party.game, quiz.Quiz)


@pytest.mark.parametrize("text", ["Játsszunk megint együtt!", "Ketten játszunk!", "Kvízezzünk megint együtt!", "Játsszunk újra együtt!", "Ketten vagyunk, kvízezzünk!",
                                  "Panni és Zsombi vagyunk, kvízezzünk!"])
def test_the_group_plays_again_when_somebody_says_so(party, text):
    goodbye(party)
    party.say("Képzeld, tegnap láttunk egy hatalmas kutyát a parkban!", "Hű, de jó!")
    party.say(text)
    assert names(party) == ["Panni", "Zsombi"] and isinstance(party.game, quiz.Quiz) and party.turn == "Panni" and party.calls == 0


def test_another_number_of_children_is_asked_for_the_names(party):
    goodbye(party)
    assert has(party.say("Hárman játszunk, kvízezzünk!"), "group.names")


def test_again_means_no_group_to_a_child_alone(party):
    party.say("Marci vagyok, kvízezzünk!")
    party.say("Játsszunk megint!", "Rendben!")
    assert party.group is None


@pytest.mark.parametrize("text, band", [("Marci vagyok, kvízezzünk!", "10-13"), ("Hat éves vagyok, kvízezzünk!", "4-6"), ("Nyolc éves vagyok, kvízezzünk!", "7-9")])
def test_who_introduces_himself_after_a_count_plays_as_himself(party, text, band):
    party.say("Ketten vagyunk.")
    party.say(text)
    assert party.group is None and party.game.item["band"] == band and (party.real.kids_person.name == "Marci") is ("Marci" in text)


def test_the_board_names_nobody_who_has_left(party):
    party.board.subscribe()
    party.say("Panni, Marci és Zsombi vagyunk, játsszunk memóriát!")
    cards = party.game.cards
    party.say("Panni vagyok, kiszállok.")
    assert party.turn == "Marci" and "Memória – Marci" in shown(party.board) and "Panni" not in shown(party.board) and "cells" in shown(party.board)
    party.say("Zsombi vagyok, kiszállok.")
    assert party.group is None and party.game.cards == cards and "Memória" in shown(party.board) and "–" not in shown(party.board)


@pytest.mark.parametrize("text", ["Már nem játszom.", "Én már nem játszom.", "Most már nem játszom!"])
def test_who_stops_is_asked_for_the_name(party, text):
    party.say("Panni, Marci és Zsombi vagyunk, kvízezzünk!")
    assert has(party.say(text), "group.leave.who") and party.calls == 0


def test_a_wrong_shout_among_three_leaves_the_first_try(party):
    party.say("Panni, Zsombi és Marci vagyunk, kvízezzünk!")
    said = party.say("Zsombi vagyok, " + party.wrong())
    assert has(said, "group.wait") and "Panni" in said and party.turn == "Panni" and not party.group.helped
    assert has(party.say(party.wrong()), "group.help") and party.game and not party.game.solved


def test_a_wrong_shout_of_the_only_other_child_costs_nothing(party):
    party.say(TWO)
    before = party.game
    said = party.say("Zsombi vagyok, " + party.wrong())
    assert has(said, "group.wait") and "Panni" in said and party.game.item == before.item and party.game.gone is None and not party.group.helped
    assert has(party.say(party.wrong()), "group.help")


def test_an_age_said_with_the_first_name_is_kept(party):
    party.say("Ketten játszunk, kvízezzünk!")
    assert has(party.say("Lili vagyok, hét éves."), "group.name.more") and party.calls == 0
    assert not has(party.say("Zsombi!"), "group.age") and party.turn == "Lili" and party.game.item["band"] == "7-9"


def test_an_age_the_model_passes_on_with_the_first_name_is_kept(party):
    party.say("Ketten játszunk, kvízezzünk!")
    party.say("Hát, tudod, én Lili vagyok, és már hét, bizony!", [("start_mode", dict(kind="quiz", players=[dict(name="Lili", age=7)]))])
    party.say("Zsombi!")
    assert [player.age for player in party.group.players] == [7, 8]


@pytest.mark.parametrize("request_", ["kvízezzünk!", "mondj egy találós kérdést!", "játsszunk szókitalálót!"])
def test_a_right_answer_that_is_cut_off_leaves_the_question_open(party, request_):
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    asked, right = getattr(party.game, "riddle", party.game).item, party.right()
    party.say(right, heard=False)
    party.real.client_abort = True
    party.real.client_abort = False
    assert party.turn == "Panni" and state.open_game(party.real) and getattr(party.game, "riddle", party.game).item == asked
    assert has(party.say(right), "group.next") and party.turn == "Zsombi"


def test_a_visitor_keeps_the_name_that_was_said(party):
    party.family(Anna=10)
    party.real.services.family.forget(HOME, "Panni", "")
    party.say(TWO)
    assert names(party)[0] == "Panni" and party.group.players[0].age is None


def test_a_plain_wish_for_the_next_one_passes_the_turn(party):
    party.say(TWO)
    party.say(party.right() + " Miért kék az ég?", "A fény miatt. Jöhet a következő?")
    party.say("Köszi, ez szuper! Jöhet a következő kérdés!")
    assert party.calls == 0 and party.turn == "Zsombi" and not party.game.solved


def test_the_next_one_after_the_goodbye_brings_nobody_back(party):
    goodbye(party)
    party.say("Jöhet a következő kérdés!", "Kvízezni szeretnél?")
    assert party.calls == 1 and party.group is None and party.game is None


@pytest.mark.parametrize("start, more", [
    ("Kvízezzünk!", ["Hat éves vagyok."]), ("Kvízezzünk!", ["Titok!"]), ("Mondj egy találós kérdést!", []), ("Játsszunk amőbát!", []),
    ("Hat éves vagyok.", []), ("Marci vagyok.", [])])
def test_anything_else_after_the_goodbye_forgets_the_names(party, start, more):
    goodbye(party)
    for text in (start, *more):
        party.say(text, "Rendben!")
    assert not party.real.kids_group.past
    party.real.active_riddle = party.real.kids_question = None
    said = party.say("Játsszunk megint együtt!", "Mit játsszunk?")
    assert party.group is None and "Panni" not in said


def test_the_model_starting_a_game_forgets_the_names(party):
    goodbye(party)
    party.say("Kvízezzünk megint!", [("start_mode", dict(kind="quiz"))])
    assert party.group is None and not party.real.kids_group.past


def test_a_tale_or_a_lesson_forgets_the_names(party):
    goodbye(party)
    party.say("Mesélj egy mesét!", "Volt egyszer...")
    assert not party.real.kids_group.past
    party.real.story_active, party.real.kids_question = False, None
    goodbye(party)
    party.real.lesson = NS(teaching=True)
    assert group.judged(party.real, NS_PLAN(), "Jó!").group == group.GONE


def NS_PLAN():
    from core.kids import modes
    return modes.Plan(humor.RiddleMove("ordinary"))


def test_a_new_conversation_forgets_the_names(party):
    goodbye(party)
    humor.retire(party.real)
    party.real._humor_cancelled = False
    party.say("Játsszunk megint együtt!", "Mit játsszunk?")
    assert party.group is None


def test_a_goodbye_that_is_cut_off_ends_the_group(party):
    party.say(TWO)
    party.say("Hagyjuk abba!", heard=False)
    assert party.group is None and party.real.kids_group.past
    said = party.say("Marci vagyok, kvízezzünk!")
    assert party.group is None and "Panni" not in said and party.game.item["band"] == "10-13"


def prompt(party):
    """What the model has read in the last turn."""
    return str(party.real.llm.response_with_functions.call_args)


@pytest.mark.parametrize("text", ["Marci vagyok, kvízezzünk!", "Marci vagyok, játsszunk szókitalálót!"])
@pytest.mark.parametrize("answer, players", [("Igen!", ["Panni", "Marci", "Zsombi"]), ("Nem!", ["Panni", "Zsombi"])])
def test_the_server_asks_a_child_with_a_wish_whether_to_join(party, text, answer, players):
    party.say(TWO)
    before = party.game.item
    said = party.say(text)
    assert said in [line.format(name="Marci") for line in lines.catalog()["group.join.ask"]] and party.calls == 0 and party.game.item == before
    party.say(answer)
    assert names(party) == players and not party.group.guest and party.calls == 0 and party.game.item == before


@pytest.mark.parametrize("start", ["Lili és Bence vagyunk, kvízezzünk!", "Panni és Zsombi vagyunk!"])
def test_the_server_asks_before_the_first_question_too(party, start):
    party.say(start)
    assert has(party.say("Marci vagyok, kvízezzünk!"), "group.join.ask") and party.calls == 0 and party.group.asked == group.GUEST


def test_the_question_whether_to_join_counts_only_when_it_was_heard(party):
    party.say(TWO)
    party.say("Marci vagyok, kvízezzünk!", heard=False)
    assert party.group.guest == "" and state.open_game(party.real)
    assert has(party.say("Marci vagyok, kvízezzünk!"), "group.join.ask")


def test_a_newcomer_gets_a_turn(party):
    """The steps of the scenario group_newcomer."""
    party.say(TWO)
    assert not re.search("Panni|Zsombi", party.say("Marci vagyok, kvízezzünk!"))
    said = party.say(party.right())
    assert has(said, "group.right.team") and not re.search("Panni|Zsombi", said) and party.game.item["band"] == "7-9"
    assert has(party.say("Marci vagyok, kvízezzünk!"), "group.join.ask")
    assert has(party.say("Igen!"), "group.joined")
    assert re.search("Zsombi.+Marci", party.say(party.right())) and party.game.item["band"] == "10-13"
    assert re.search("Marci.+Panni", party.say(party.right())) and party.game.item["band"] == "4-6" and party.calls == 0


@pytest.mark.parametrize("text", ["De én Marci vagyok!", "Marci vagyok."])
def test_a_child_who_does_not_play_is_asked_whether_to_join(party, text):
    party.say(TWO)
    before = party.game.item
    assert party.say(text, "Szia, Marci! Beszállsz te is?") == "" and party.calls == 1 and "whether they want to join" in prompt(party)
    assert party.group.guest == "Marci" and party.game.item == before
    said = party.say("Igen!")
    assert has(said, "group.joined") and names(party) == ["Panni", "Marci", "Zsombi"] and not party.group.guest and party.calls == 0


@pytest.mark.parametrize("arguments", [dict(kind="quiz"), dict(kind="quiz", who="Marci")])
def test_the_model_cannot_go_on_over_the_head_of_that_child(party, arguments):
    party.say(TWO)
    before = party.game.item
    assert party.say("De én Marci vagyok, és kvízeznék ám!", [("start_mode", arguments)], "Szia, Marci! Beszállsz?") == "" and party.calls == 2
    assert party.game.item == before and party.group.asked == group.GUEST


def test_until_it_is_settled_no_reply_names_another_child(party):
    party.say(TWO)
    party.say("De én Marci vagyok!", "Szia, Marci! Beszállsz te is?")
    before = party.game.item
    said = party.say(party.right())
    assert has(said, "group.right.team") and not re.search("Panni|Zsombi", said) and party.game.item != before and party.turn == "Zsombi"
    assert not re.search("Panni|Zsombi", party.say(party.wrong()))
    assert not re.search("Panni|Zsombi", party.say(party.wrong()))
    party.say("Panni vagyok, " + party.right())
    assert not party.group.guest


def test_a_no_settles_it(party):
    party.say(TWO)
    party.say("De én Marci vagyok!", "Szia, Marci! Beszállsz te is?")
    party.say("Nem!")
    assert not party.group.guest and names(party) == ["Panni", "Zsombi"] and party.calls == 0
    assert "Zsombi" in party.say(party.right())


def test_the_answer_of_that_child_counts_and_the_model_asks(party):
    party.say(TWO)
    party.say("Marci vagyok, " + party.right(), "Úgy van! Marci, beszállsz te is?")
    assert party.calls == 1 and party.game.solved and party.group.asked == group.GUEST
    said = party.say("Igen!")
    assert has(said, "group.joined") and names(party) == ["Panni", "Marci", "Zsombi"] and party.turn == "Marci" and not party.game.solved


def test_the_model_may_say_the_yes_for_that_child(party):
    party.say(TWO)
    party.say("De én Marci vagyok!", "Szia, Marci! Beszállsz te is?")
    party.say("Hát persze, naná, hogy szeretnék!", [("start_mode", dict(kind="quiz", players=[dict(name="Marci")]))])
    assert names(party) == ["Panni", "Marci", "Zsombi"] and not party.group.guest


@pytest.mark.parametrize("text", ["Zsombor vagyok!", "Éhes vagyok!", "Játsszuk, hogy Marci vagyok!", "Nem Marci vagyok!"])
def test_who_is_no_other_child_is_not_asked(party, text):
    party.say(TWO)
    party.say(text, "Értem.")
    assert party.group.guest == ""


@pytest.mark.parametrize("text, name", [
    ("Lili vagyok, ő meg a kutyám, Bence, kvízezzünk!", "Lili"), ("Marci vagyok, ő a macskám, Lili, játsszunk szókitalálót!", "Marci"),
    ("Lili vagyok, ő meg a nyuszim, Bence, kvízezzünk!", "Lili"), ("Lili vagyok, ő meg a hörcsögöm, Bence, kvízezzünk!", "Lili"),
    ("Lili vagyok, ő meg a babám, Panni, kvízezzünk!", "Lili"), ("Lili vagyok, ő meg a plüssmacim, Bence, kvízezzünk!", "Lili")])
def test_a_pet_or_a_toy_is_no_player(party, text, name):
    assert group._presented(text, KNOWN) is None
    party.say(text, "Sziasztok!")
    assert party.group is None and party.real.kids_person.name == name


def test_a_pet_the_model_passes_on_is_no_player(party):
    party.say("Lili vagyok, ő meg a kutyám, Bence, ugye milyen cuki? Kvízt akarunk!",
              [("start_mode", dict(kind="quiz", who="Lili", players=[dict(name="Lili"), dict(name="Bence")]))], "Rendben!")
    assert party.group is None


def test_who_would_rather_play_alone_need_not_end_the_group_first(party):
    party.say(TWO)
    party.say(party.right() + " Miért?", "Mert úszik. Jöhet a következő?")
    party.say("Marci vagyok, kvízezzünk!")
    said = party.say("Egyedül kvízeznék!")
    assert party.calls == 0
    plays_alone(party, said)


@pytest.mark.parametrize("name, text, pet", [
    ("Bence", "itt a kutyám Bence", True), ("Bence", "Bence, a hörcsögöm is játszik", True), ("Bence", "Bence a barátom", False),
    ("Bence", "Lili meg a Bence madaras kvízt szeretne", False), ("Lili", "Lili vagyok, ő meg a kutyám, Bence", False)])
def test_whose_name_is_a_pets(name, text, pet):
    assert group._is_pet(name, text) is pet


# --- "Egyedül" ---------------------------------------------------------------------------------------------------------------

def plays_alone(party, first):
    """No reply names a player from here on, and the quiz is for one."""
    assert party.group is None and isinstance(party.game, quiz.Quiz) and party.game.right == 0
    said = [first, party.say(party.right()), party.say(party.wrong() if party.game and not party.game.solved else "Kvízezzünk!")]
    assert not re.search("Panni|Zsombi", " ".join(said)) and party.group is None


@pytest.mark.parametrize("before", [[], ["Marci vagyok, kvízezzünk!"], ["Marci vagyok, kvízezzünk!", "Nem!"]])
@pytest.mark.parametrize("text", ["Egyedül szeretnék játszani!", "Nem, egyedül szeretnék játszani!", "Egyedül akarok kvízezni!", "Egyedül kvízezek!",
                                  "Hadd játsszak egyedül!", "Egyedül fogok játszani!"])
def test_a_plain_alone_ends_the_group_and_starts_the_game_for_one(party, before, text):
    party.say(TWO)
    party.say(party.right())
    for said in before:
        party.say(said)
    said = party.say(text)
    assert party.calls == 0
    plays_alone(party, said)


def test_alone_with_a_name_is_for_that_child(party):
    party.say(TWO)
    party.say("Marci vagyok, egyedül szeretnék kvízezni!")
    assert party.group is None and party.calls == 0 and party.real.kids_person.name == "Marci" and party.game.item["band"] == "10-13"


def test_alone_with_another_game(party):
    party.say(TWO)
    party.say("Egyedül szeretnék szókitalálót játszani!")
    assert party.group is None and isinstance(party.game, games.WordGame)


def test_alone_without_a_game_brings_the_offer(party):
    party.say("Panni és Zsombi vagyunk!")
    said = party.say("Egyedül szeretnék játszani!")
    assert said and party.group is None and party.calls == 0 and not re.search("Panni|Zsombi", said)


@pytest.mark.parametrize("before", [[], ["Marci vagyok, kvízezzünk!"], ["Marci vagyok, kvízezzünk!", "Nem!"]])
@pytest.mark.parametrize("arguments", [dict(kind="quiz"), dict(kind="quiz", players=[dict(name="Marci")]), dict(kind="quiz", who="Marci")])
def test_alone_through_the_model_starts_for_one(party, before, arguments):
    party.say(TWO)
    for said in before:
        party.say(said)
    said = party.say("Hát, tudod, én most inkább csak úgy egyedül játszanék veled valamit!", [("start_mode", arguments)])
    assert party.calls == 1
    plays_alone(party, said)


@pytest.mark.parametrize("text", ["Nem akarok egyedül játszani!", "Egyedül kell játszani?", "Tegnap egyedül voltam otthon."])
def test_another_alone_leaves_the_group(party, text):
    party.say(TWO)
    party.say(text, "Értem!")
    assert names(party) == ["Panni", "Zsombi"] and party.calls == 1


def test_alone_that_is_cut_off_ends_the_group_all_the_same(party):
    party.say(TWO)
    party.say("Egyedül szeretnék játszani!", heard=False)
    assert party.group is None


# --- Round three --------------------------------------------------------------------------------------------------------------

def test_a_stop_in_a_lesson_after_a_guest_is_for_the_lesson(party):
    party.say(TWO)
    party.say("De én Marci vagyok!", "Szia, Marci! Beszállsz?")
    party.say("Tanuljunk matekot!", "Jó! Mennyi kettő meg három?")
    assert party.real.lesson
    said = party.say("Hagyjuk abba!", "Rendben, ügyes voltál!")
    assert not has(said, "group.end") and party.calls == 1 and (party.real.lesson is None or party.real.lesson.ending)


def test_a_wake_drops_the_question_to_the_guest(party):
    party.say(TWO)
    party.say("Marci vagyok, kvízezzünk!")
    humor.retire(party.real)
    party.real._humor_cancelled = False
    assert party.group.guest == party.group.asked == "" and names(party) == ["Panni", "Zsombi"]


def test_a_players_name_with_a_wish_settles_it(party):
    party.say(TWO)
    party.say("Marci vagyok, kvízezzünk!")
    party.say("Zsombi vagyok, kvízezzünk!", "Jó!")
    assert party.group.guest == "" and has(party.say(party.right()), "group.next")


def test_a_guest_does_not_swallow_the_question_for_the_age(party):
    party.say("Lili és Bence vagyunk, kvízezzünk!")
    party.say("Marci vagyok, kvízezzünk!")
    assert has(party.say("Nem!"), "group.age") and party.group.asked == group.AGE
    party.say("Hét.")
    assert party.group.player.age == 7 and party.game.item["band"] == "7-9"


@pytest.mark.parametrize("text", ["Egyedül!", "Nem, egyedül!", "Nem, inkább egyedül."])
def test_a_bare_alone_answers_the_question_whether_to_join(party, text):
    party.say(TWO)
    party.say("Marci vagyok, kvízezzünk!")
    said = party.say(text)
    assert party.calls == 0
    plays_alone(party, said)


@pytest.mark.parametrize("text", ["Egyedül!", "Nem, egyedül!", "Nem, inkább egyedül."])
@pytest.mark.parametrize("request_", ["kvízezzünk!", "mondj egy találós kérdést!", "játsszunk szókitalálót!"])
def test_a_bare_alone_after_the_call_for_help_lets_the_first_child_try(party, request_, text):
    party.say(f"Panni és Zsombi vagyunk, {request_}")
    item = getattr(party.game, "riddle", party.game).item
    assert has(party.say(party.wrong()), "group.help")
    said = party.say(text)
    assert party.calls == 0 and item["question"] in said and item["explanation"] not in said and party.turn == "Panni"
    assert getattr(party.game, "riddle", party.game).item == item and state.open_game(party.real)
    assert has(party.say(party.right()), "group.right.name") and party.turn == "Zsombi" and not party.group.together


NOT_ALONE = ["Egyedül öltöztem fel! Kvízezzünk!", "Egyedül öltöztem fel ma! Jöhet a következő kérdés!", "Ezt egyedül tudtam! Mehet tovább!",
             "Igen, és most egyedül válaszolok!", "Panni egyedül kitalálta! Kérek egy új kérdést!", "Egyedül szeretném kitalálni!",
             "Egyedül alszom ma, mesélj egy mesét!", "Egyedül öltöztem fel és kvízezzünk!", "Tegnap egyedül kvízeztem. Kvízezzünk!", "Egyedül!",
             "Egyedül vagyok itthon.", "Egyedül érzem magam.", "Félek egyedül!"]


@pytest.mark.parametrize("before", ["", "right", "wrong"])
@pytest.mark.parametrize("text", NOT_ALONE)
def test_any_other_alone_means_nothing_for_the_group(party, before, text):
    party.say(TWO if before else "Panni és Zsombi vagyunk!")
    if before:
        party.say(getattr(party, before)())
    party.say(text, [("start_mode", dict(kind="quiz"))], "Rendben!")
    assert names(party) == ["Panni", "Zsombi"]


@pytest.mark.parametrize("text, means", [
    ("Egyedül szeretnék játszani!", True), ("Egyedül kvízezek!", True), ("Egyedül akarok memóriát játszani!", True), ("Most egyedül játszom.", True),
    ("Hadd játsszak egyedül!", True), ("Egyedül fogok játszani!", True), ("Hadd kvízezzek egyedül!", True), ("Egyedül fogok aludni, kvízezzünk!", False),
    ("Ne játsszak egyedül!", False),
    ("Én inkább egyedül játszanék veled valamit!", True), ("Egyedül kérek egy találós kérdést!", True), ("Jó volt egyedül játszani, kvízezzünk!", False),
    ("Egyedül játszottam tegnap, kvízezzünk!", False), ("Nem akarok egyedül játszani!", False), ("Egyedül megnyertem a kvízt!", False),
    *((text, False) for text in NOT_ALONE)])
def test_alone_counts_only_with_a_wish_in_its_clause(text, means):
    assert group.alone(text) is means


@pytest.mark.parametrize("kind, wish", [("quiz", "Adj egy nehezebbet, légyszi, robi, na!"), ("riddle", "Na most valami találósat, robi, légyszi!")])
def test_an_answer_beside_a_wish_counts_and_passes_the_turn(party, kind, wish):
    party.say("Panni és Zsombi vagyunk, kvízezzünk!")
    first, answer = party.turn, party.game.item["answer"]
    said = party.say(f"{answer}! {wish}", [("start_mode", dict(kind=kind, answer=answer))])
    assert party.turn != first and party.turn in said and first in said
    assert next(player.streak for player in party.group.players if player.name == first) == 1
    if kind == "quiz":
        assert (party.group.finished, party.game.asked, party.game.right) == (1, 2, 1)


def test_a_plain_wish_beside_an_answer_keeps_the_turns(party):
    party.say("Panni és Zsombi vagyunk, kvízezzünk!")
    first, item = party.turn, party.game.item
    said = party.say(f"{party.right()} Következő!")
    assert party.turn != first and first in said and item["explanation"] in said and party.group.finished == 1
    second, item = party.turn, party.game.item
    said = party.say(f"{party.wrong()} Következő!")  # Like "feladom": told, and the next one is for the next child.
    assert party.turn == first and item["explanation"] in said and party.group.finished == 2
    assert all(player.streak == 0 for player in party.group.players if player.name == second)


def test_a_wrong_shout_beside_a_wish_tells_nothing(party):
    party.say("Panni és Zsombi vagyunk, kvízezzünk!")
    other, item = next(name for name in names(party) if name != party.turn), party.game.item
    said = party.say(f"{other} vagyok, {party.wrong()} Következő!", "Rendben!")
    assert item["explanation"] not in said
