"""Games that sound alive: many wordings, rules only while they are new, and talk about an open game. No provider, robot or network."""
import asyncio
import json
import random
import re
import string
import sys
import time
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import kids
from core.kids import boards, games, languages, level, library, lines, listener, passed_on, quiz, remarks, state
from core.utils import humor, spoken_history, variety
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import play, shown, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import LEGS, conn, live  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)

SMALL, TEEN = kids.band_for(5), kids.band_for(15)
WORD = dict(id="w1", band="4-6", category="állat", word="kacsa", syllables=["ka", "csa"], accept=["ruca"], clues=["Tóban úszik.", "Lapos a csőre.", "Azt mondja: háp-háp!"])
SNAIL = next(r for r in humor._catalog("riddles") if r["id"] == "r0001")
SLOTS = {"who.age": {"name"}, "who.age.other": {"name"}, "who.confirm": {"name"}, "who.hello": {"name"}, "memory.start": {"count", "pairs"}, "memory.won": {"tries"}, "memory.range": {"count"},
         "ttt.put": {"cell"}, "ttt.taken.yours": {"cell"}, "ttt.taken.mine": {"cell"}, "word.letter.no": {"letter"}, "word.letter.yes": {"letter"}, "word.letter.yes.small": {"letter"}}
SLOTS |= {f"group.{key}": {"name"} for key in ("first", "next", "age", "help", "right.name", "shout", "wait", "join.ask", "leave.ask", "left", "stay", "memory.again", "memory.next", "easy", "name.more")}
SLOTS |= {"ttt.put.small": {"cell"}, "ttt.half.corner": {"one", "other"}, "group.hello": {"names"}, "group.joined": {"name", "after"}, "group.fact.pairs": {"count"}}
SLOTS |= {f"chess.{key}": slots for key, slots in {
    **{f"last.{kind}": slots for kind, slots in (("move", {"piece", "to"}), ("takes", {"piece", "to", "victim"}), ("passing", {"piece", "to"}), ("promotes", {"into", "piece", "to"}), ("promotes.takes", {"into", "piece", "to", "victim"}))},
    "move": {"piece", "to"}, "takes": {"piece", "to", "victim"}, "passing": {"piece", "to"}, "promotes": {"into", "piece", "to"}, "promotes.takes": {"into", "piece", "to", "victim"}, "where": {"piece"}, "which": {"choices"}, "which.from": {"choices", "piece"}, "which.to": {"choices", "piece"}, "bad": {"piece", "to"}, "bad.any": {"to"}, "bad.own": {"piece"}, "bad.stuck": {"piece"}, "bad.none": {"piece"}, "review.good": {"move"}, "review.turn": {"move"}, "review.better": {"move"}, "review.mine": {"move"}}.items()}
SLOTS |= {f"chess.{key}": {"piece"} for key in ("hint.piece", "hint.takes", "hint.takes.free", "hint.saves", "hint.attacks", "why.takes", "why.attacks", "why.saves", "praise.saves")}
SLOTS |= {"chess.sure": {"by", "piece"}, "chess.sure.still": {"move"}, "chess.hint.piece.at": {"at", "piece"}, "chess.hint.move": {"move"}}
EXAMPLES = {"ttt.turn.teach.small": {"place", "that"}, "ttt.remind.small": {"place"}, "ttt.turn.teach": {"cell", "other", "place"}, "ttt.remind": {"cell", "place"}, "memory.remind": {"one", "two", "this", "that"}, "memory.picture": {"one", "this"}, "chess.praise.takes": {"piece"}}  # not every line has all


def has(text, key):
    """Whether the text has a line of this key, whatever its slots say."""
    return any(re.search(re.sub(r"\\{\w+\\}", ".+", re.escape(line)), text) for line in lines.catalog()[key])


def memory(cards="🍎🐶🌞🍎🐶🌞", **known):
    return games.Memory(band=SMALL, cards=tuple(cards), **known)


def tictactoe(**known):
    return games.TicTacToe(band=TEEN, **known)


def word(band=SMALL, **known):
    return games.WordGame(band=band, word=WORD, riddle=games._word_riddle(WORD, band, lines.Lines()), **known)


def question(**known):
    return quiz.Quiz(LEGS, ("hat", "nyolc", "négy"), time.monotonic(), **known)


def language(rid="en01"):
    lesson = next(r for r in library.active("language") if r["id"] == rid)
    with patch.object(languages.played, "draw", return_value=(lesson, lambda: None)):
        band = next(b for b in kids.data()["bands"] if b["id"] == lesson["band"])
        return games.start(NS(), games.Request(band=band, wanted=f"language:{lesson['lang']}"), False, rng=random.Random(1))[0].game


def riddle(**known):
    return humor.Riddle(SNAIL, time.monotonic(), **known)


OPEN = dict(memory=memory, tictactoe=tictactoe, word=word, quiz=question, language=language, riddle=riddle)


def player(game, intent="function_call", **config):
    return NS(config=config, active_riddle=game, intent_type=intent)


# --- The lines -----------------------------------------------------------------------------------------------------------

def test_the_file_is_sound():
    for key, options in lines.catalog().items():
        assert options and len(set(options)) == len(options), key
        for line in options:
            slots = {name for _, name, _, _ in string.Formatter().parse(line) if name}
            assert slots <= EXAMPLES[key] if key in EXAMPLES else slots == SLOTS.get(key, set()), line
            assert re.search(r"[.!?:]$", line) and not re.search(r"[\[\]<>*_]", line), line


def test_every_key_in_the_code_exists():
    source = "".join((kids.ASSETS.parents[2] / "core" / name).read_text(encoding="utf-8") for name in (
        "utils/humor.py", "kids/games.py", "kids/quiz.py", "kids/languages.py", "kids/state.py", "kids/entry.py", "kids/listener.py", "kids/modes.py", "kids/boards.py", "kids/board_offer.py", "kids/chess.py", "kids/chess_teach.py"))
    used = set(re.findall(r"[\"']((?:memory|ttt|word|quiz|lang|riddle|game|who|board|level|chess)\.[a-z.]+)[\"']", source))
    assert used and {key for key in used if key != "chess.last"} <= lines.catalog().keys()  # "chess.last" is the beginning of several.


def test_a_bag_gives_everything_once_and_nothing_twice_in_a_row():
    for size in (1, 2, 5):
        bag, options = lines.Lines(), [str(n) for n in range(size)]
        said = [bag.draw("k", options) for _ in range(40 * size)]
        assert all(set(said[i:i + size]) == set(options) for i in range(0, len(said), size))
        assert size == 1 or all(a != b for a, b in zip(said, said[1:]))
    assert [bag.teach("k") for _ in range(3)] == [True, True, False]
    here = NS()
    assert lines.of(here) is lines.of(here) and lines.of(NS()) is not lines.of(here)


# --- When the rules are said ---------------------------------------------------------------------------------------------

TEACHES = re.compile(r"mond|szám|fordít|válassz|melyik|hányas|nézzük|figyel", re.I)


@pytest.mark.parametrize("seed", range(20))
def test_a_long_memory_game_repeats_no_instruction(seed):
    rng = random.Random(seed)
    game = games.start(NS(), games.Request(band=TEEN, wanted=games.MEMORY), True, rng=rng)[0].game
    first = next(i for i, card in enumerate(game.cards) if i and card != game.cards[0])
    said, replies = [], []
    for turn in range(22):  # Many misses first, one card or two at a time.
        moves = (f"{first + 1}", "1") if turn % 3 == 0 else (f"1 és {first + 1}",)
        for text in moves:
            move = games.route(replace(game, last_move=time.monotonic()), text, rng=rng)
            assert move.action == "game_move"
            game = move.game
            replies.append(move.text)
    left = [i for i in range(12)]
    while left:
        one = left.pop(0)
        two = next(i for i in left if game.cards[i] == game.cards[one])
        left.remove(two)
        move = games.route(replace(game, last_move=time.monotonic()), f"{one + 1} és {two + 1}", rng=rng)
        game = move.game
        replies.append(move.text)
    assert game.over and game.tries == 28
    for reply in replies:
        said.append([s for s in re.findall(r"[^.!?]+[.!?]", reply) if not re.match(r"\s*Az? \S+ (?:%s)\." % "|".join(games.PICTURES.values()), s)])
    cards = lambda s: s.strip()  # noqa: E731
    every = [cards(s) for one in said for s in one]
    cues = set(lines.catalog()["memory.first"])
    taught = [s for s in every if TEACHES.search(s) and s not in cues]
    assert taught and len(set(taught)) == len(taught), taught
    assert all(a != b for a, b in zip(every, every[1:]))


def test_memory_reacts_to_what_happened():
    def says(move, key):
        return any(line in move.text for line in lines.catalog()[key])
    game = memory(seen=frozenset({3}))
    for _ in range(2):
        game.lines.teach("memory.miss.teach")
    assert says(games.route(game, "Egy és kettő"), "memory.miss.seen")  # The other apple was open before.
    assert says(games.route(replace(game, seen=frozenset()), "Egy és kettő"), "memory.miss")
    assert says(games.route(replace(game, tries=11), "Egy és kettő"), "memory.miss.long")
    assert says(games.route(replace(game, seen=frozenset({0, 3})), "Egy és négy"), "memory.recall")
    assert says(games.route(game, "Egy és négy"), "memory.pair")  # Only one of them was known: luck.
    assert says(games.route(replace(game, shown=(0,)), "Négy"), "memory.recall")
    pair = games.route(game, "Egy és négy").game
    assert says(games.route(pair, "Kettő és öt"), "memory.streak") and says(games.route(pair, "Kettő és öt"), "memory.last")
    twice = games.route(game, "Kettő és kettő")
    assert twice.action == "game_unclear" and "kutya" in twice.text and twice.game.shown == (1,) and says(twice, "memory.same")
    assert says(games.route(twice.game, "Kettő"), "memory.same") and games.route(twice.game, "Öt").game.found == {1, 4}


def test_the_rules_come_back_after_a_long_silence():
    late = time.monotonic() - 60
    for game, text, key in ((memory(), "Egy", "memory.first.teach"), (memory(), "Egy és kettő", "memory.remind"), (tictactoe(), "B2", "ttt.remind"), (riddle(), "Kavics", "riddle.remind")):
        for _ in range(2):
            for teach in ("memory.first.teach", "memory.miss.teach", "ttt.turn.teach", "riddle.remind"):
                game.lines.teach(teach)
        now, later = (humor._route(replace(game, last_move=t), text, []).text for t in (time.monotonic(), late))
        assert not has(now, key) and has(later, key), later


def test_the_robot_says_that_it_blocked():
    move = games.route(tictactoe(cells=("X", None, None, None, "O", None, None, None, None)), "B1")
    assert move.game.cells[2] == "O" and any(line in move.text for line in lines.catalog()["ttt.block"])


def test_quiz_streak_goes_on_with_the_next_question():
    move = quiz.route(question(streak=1), "nyolc")
    assert move.game.streak == 2 and move.text.startswith(tuple(lines.catalog()["quiz.right.streak"]))
    with patch.object(quiz, "pool", return_value=[LEGS]):
        here = NS()
        quiz.start(here, SMALL, move.game)[1].activate()
    assert here.active_riddle.streak == 2 and here.active_riddle.lines is here.kids_lines
    assert quiz.route(question(streak=2), "hat").game.streak == 0
    assert "A helyes válasz: nyolc." in quiz.route(question(), "Feladom").text


@pytest.mark.parametrize("text", ["Mehetünk!", "Van!", "Persze, van kedvem!", "Kérek még egyet!", "Folytassuk!", "Jöhet!"])
def test_every_offer_can_be_accepted(text):
    assert quiz.route(question(solved=True), text).action == "quiz"
    assert games.route(memory(over=True), text).action == "game"


# --- Hesitation ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, left", [
    ("Öö... két meg négy?", "két meg négy?"), ("Ööö", ""), ("Hmm...", ""), ("Hm, izé, a kettő", "a kettő"), ("kettő, öö, öt", "kettő, öt"), ("Hat", "Hat"), ("Hát, a hat", "Hát, a hat"),
    ("Van benne ö betű?", "Van benne ö betű?"), ("Öt és hét", "Öt és hét"), ("Köröm", "Köröm")])
def test_hesitation_is_no_answer(text, left):
    assert humor.without_hesitation(text) == left


def test_moves_with_hesitation():
    assert humor.current_move(player(memory()), "Öö... két meg négy?").game.shown == (1, 3)
    assert humor.current_move(player(memory()), "Hat").game.shown == (5,) and humor.current_move(player(memory()), "Hát, izé, a hat").game.shown == (5,)
    assert humor.current_move(player(question()), "Öö, nyolc.").action == "quiz_right"
    assert humor.current_move(player(riddle()), "Hmm, a csiga!").action == "correct"


@pytest.mark.parametrize("kind", OPEN)
def test_only_hesitation_gets_patience_then_help(kind):
    first = humor.current_move(player(OPEN[kind]()), "Öööö...")
    assert first.action in ("wait", "quiz_wait", "game_wait") and first.text in lines.catalog()["game.wait"] and first.game.hesitated
    second = humor.current_move(player(first.game), "Hmm.")
    assert second.text not in lines.catalog()["game.wait"] and second.text and not second.game.hesitated
    assert humor.current_move(player(games.Offer()), "Öö").action == "ordinary"


# --- Talk about an open game ---------------------------------------------------------------------------------------------

STRANGE = ("Nem értem.", "Mit kell csinálni?", "Unom.", "Ez nehéz.", "Képzeld, ma láttam egy nagy kutyát!", "Hány óra van?", "Brekeke babakocsi.")


@pytest.mark.parametrize("kind", OPEN)
def test_what_the_game_does_not_understand_goes_to_the_model(kind):
    game = OPEN[kind]()
    for text in STRANGE:
        move = humor.current_move(player(game), text)
        assert (move.action, move.text, move.game) == ("game_talk", "", game), text
        assert humor.current_move(player(game, intent="intent_llm"), text).action != "game_talk"
        assert humor.current_move(player(game, kids=False), text).action != "game_talk"
    for text in ("Stop!", "Szia!", "Abbahagyjuk.", "Kilépek.", "Hagyjuk abba!"):
        assert humor.current_move(player(game), text).action in ("ordinary", "game_end", "quiz_end"), text
    wake = player(game, wakeup_words=["Figyelj Robi"])
    assert humor.current_move(wake, "Figyelj, Robi!").action == "ordinary"
    assert humor.current_move(player(replace(game, last_move=time.monotonic() - 1000)), "Nem értem.").action == "ordinary"


def test_a_remark_about_riddles_does_not_read_the_riddle_again():
    text = "Kavics? Na, ez már jobb, mint a babás találós kérdések."
    assert humor.current_move(player(riddle()), text).action == "game_talk"
    assert humor.current_move(player(riddle(), intent="intent_llm"), text).action == "repeat"
    assert humor.current_move(player(riddle()), "Ismételd meg!").action == "repeat"


def test_finished_games_and_offers_end_silently():
    for game in (memory(over=True), question(solved=True), games.Offer(kinds=("word",))):
        assert humor.current_move(player(game), "Képzeld, ma láttam egy kutyát!").action == "ordinary"


def told(game):
    return state.block(player(game))


def test_the_state_is_the_same_whatever_the_solution_is():
    """What the model gets cannot depend on what only the server knows."""
    shown = memory("🍎🐶🌞🍎🐶🌞", shown=(0,), seen=frozenset({1}))
    assert told(replace(shown, cards=tuple("🍎🐶🐶🌞🍎🌞"))).split("Rules")[0].partition("ask once")[0] == told(shown).partition("ask once")[0]
    secret = lambda game: told(game).partition("ask once")[0]  # noqa: E731  (the rest has a line from the bag)
    for a, b in (("nyolc", "négy"), ("nyolc", "hat")):
        other = replace(question(), item=dict(LEGS, answer=b, wrong=[a, "x"], explanation="Más."))
        assert secret(other) == secret(question())
    assert secret(replace(riddle(), item=dict(SNAIL, answer="kagyló", accept=[], explanation="Más.", hints=["Egy.", "Kettő."]))) == secret(riddle())
    goose = dict(WORD, word="liba", syllables=["li", "ba"], accept=[], clues=[WORD["clues"][0], "a", "b"])
    assert secret(games.WordGame(band=SMALL, word=goose, riddle=games._word_riddle(goose, SMALL, lines.Lines()))) == secret(word())


def test_the_state_never_names_the_solution():
    for item in humor._catalog("riddles"):
        block = told(humor.Riddle(item, time.monotonic()))
        assert item["question"][:20] in block.replace('\\"', '"') and item["explanation"] not in block and not any(hint in block for hint in item["hints"])
    for item in library.active("word"):
        band = next(b for b in kids.data()["bands"] if b["id"] == item["band"])
        block = told(games.WordGame(band=band, word=item, riddle=games._word_riddle(item, band, lines.Lines())))
        assert not humor.names_answer(dict(answer=item["word"], accept=[]), block), item["word"]
    for item in library.active("quiz"):
        options = tuple(sorted([item["answer"], *item["wrong"]]))
        block = told(quiz.Quiz(item, options, time.monotonic()))
        assert item["explanation"] not in block and json.dumps(list(options), ensure_ascii=False) in block


def test_the_state_says_what_the_child_knows():
    block = told(memory(shown=(0,), seen=frozenset({1})))
    assert '"numbers_still_in_play": [2, 3, 4, 5, 6]' in block and '"picture": "alma"' in block and '["kutya"]' in block and "nap" not in block
    assert '"X": ["B2"]' in told(tictactoe(cells=(None,) * 4 + ("X", "O", None, None, None)))
    assert "4 to 6" in block and "4 to 6" not in told(tictactoe())
    assert '"_ A _ A"' in told(word(TEEN, letters=frozenset("a"))) and "Lapos" not in told(word())
    assert '["nyolc", "négy"]' in told(question(gone=0))
    assert all(("kérek egy tippet" in told(OPEN[kind]())) == (kind in ("riddle", "word")) for kind in OPEN)
    game = language()
    assert "azaz" not in told(game) and game.asked.item["question"] in told(game)
    for closed in (None, memory(over=True), question(solved=True), games.Offer(), replace(memory(), last_move=0)):
        assert told(closed) == ""
    assert state.block(player(memory(), kids=False)) == ""


# --- An answer that corrects itself, a yes with a remark, a cell with a remark --------------------------------------------

def asked(question, answer, *wrong, accept=(), **known):
    options = known.pop("options", (answer, *wrong))
    return quiz.Quiz(dict(LEGS, question=question, answer=answer, wrong=list(wrong), accept=list(accept)), options, time.monotonic(), **known)


PEAK = asked("Melyik Magyarország legmagasabb hegycsúcsa?", "a Kékes", "a Gellért-hegy", "a Badacsony")
HEART = asked("Melyik testrészed pumpálja a vért?", "a szíved", "a tüdőd", "a gyomrod", accept=["szív"])
TOWER = asked("Melyik városban áll az Eiffel-torony?", "Párizsban", "Londonban", "Rómában", accept=["Párizs"])
KING = asked("Ki volt az első magyar király?", "Szent István", "Szent László", "Mátyás király", accept=["István"])
FAST = asked("Melyik állat fut a leggyorsabban?", "a gepárd", "a ló", "a csiga")

PLANT = asked("Mire van szüksége a zöld növénynek?", "fényre, vízre és levegőre", "homokra és sóra", "csak sötétségre", accept=["fényre"])
FLAG = asked("Milyen sorrendben állnak a magyar zászló színei?", "piros, fehér, zöld", "zöld, fehér, piros", "fehér, piros, zöld")


@pytest.mark.parametrize("game, text, chosen", [
    (PEAK, "Ez nehéz! Hmm... a Gellért-hegy? Nem, várj, a Badacsony?", "a Badacsony"), (PEAK, "A Badacsony! Nem, várj... a Badacsony, igen, az lesz!", "a Badacsony"),
    (HEART, "Ez nehéz! Hmm... a tüdőd? Nem, várj, a szíved!", "a szíved"), (TOWER, "Ez nehéz... Londonban? Vagy nem, Párizsban! Igen, Párizsban van!", "Párizsban"),
    (TOWER, "Londonban vagy nem, Párizsban", "Párizsban"), (TOWER, "Párizs, vagy inkább Róma!", "Rómában"), (TOWER, "London! Jaj, mégis Párizs!", "Párizsban"),
    (FAST, "Nem a ló, hanem a gepárd!", "a gepárd"), (FAST, "A gepárd, nem a ló!", "a gepárd"), (FAST, "Az első? Nem, várj, a második!", "a ló"),
    (PEAK, "Jaj, nem a Badacsony? Akkor a Kékes! A Kékes lesz, ugye?", "a Kékes"), (KING, "Ez könnyű! Szent István! Ugye ő volt az első király?", "Szent István"),
    (PLANT, "Ez nehéz! Hmm... homokra és sóra? Nem, várj, fényre, vízre és levegőre!", "fényre, vízre és levegőre"), (PLANT, "Csak várj, homokra!", "homokra és sóra"),
    (FLAG, "Piros, fehér, zöld? Nem, várj, zöld, fehér, piros!", None), (PEAK, "Hmm, a Gellért-hegy? Jaj,", None), (PEAK, "A Badacsony vagy", None), (TOWER, "London vagy Párizs?", None), (TOWER, "London, Párizs", None), (TOWER, "A Párizs vagy a London? Nem, várj!", None), (FAST, "A ló nem a gepárd", None),
    (FAST, "Nem a ló.", None), (FAST, "Nem a ló, nem is a gepárd.", None), (TOWER, "London? Nem, várj, Párizs vagy Róma?", None), (FAST, "A gepárd! Nem, nem a gepárd!", None),
    (TOWER, "Londonban lakik a nénikém. Nem, várj, Párizsban voltunk nyáron.", None), (FAST, "Várj, mi az a gepárd?", None), (KING, "A király!", None)])
def test_the_last_option_after_a_correction_counts(game, text, chosen):
    move = quiz.route(game, text)
    if chosen:
        assert game.options[quiz.choice(game, text)] == chosen and move.action == ("quiz_right" if chosen == game.item["answer"] else "quiz_wrong")
        assert passed_on.supported(game, chosen, text)
        assert not any(passed_on.supported(game, other, text) for other in game.options if other != chosen)
    else:
        assert quiz.choice(game, text) is None and move.action in ("quiz_unclear", "ordinary")


@pytest.mark.parametrize("text", [
    "Piros, fehér, zöld? Nem, várj, zöld, fehér, piros!", "Fehér, piros, zöld, vagy inkább zöld, fehér, piros", "Zöld! Jaj, fehér, piros, zöld!",
    "Zöld, fehér, piros!", "Nem piros, fehér, zöld, hanem fehér, piros, zöld!"])
def test_another_order_of_the_flag_colours_is_never_right(text):
    """With the real question: its accepted form holds the same three words."""
    from core.kids import library

    item = next(i for i in library.active("quiz") if "zászló" in i["question"] and i["answer"].startswith("piros"))
    assert item["accept"]
    game = quiz.Quiz(item, (item["answer"], *item["wrong"]), time.monotonic())
    assert quiz.choice(game, text) != 0 and quiz.choice(game, "Piros, fehér, zöld!") == 0


BREAD = asked("Miből készül a palacsinta?", "lisztből, tejből és tojásból", "homokból és vízből", "csak cukorból")


@pytest.mark.parametrize("game, text", [(PLANT, "Nem fényre, vízre és levegőre!"), (BREAD, "Nem lisztből, tejből és tojásból!"), (PLANT, "Nem a fényre, vízre!"), (FAST, "A gepárd! Mégse!")])
def test_a_denied_answer_is_none_even_with_commas(game, text):
    assert quiz.route(game, text).action in ("quiz_unclear", "ordinary") and not passed_on.supported(game, game.item["answer"], text)


def test_every_quiz_answer_can_be_denied_and_confirmed():
    for item in library.active("quiz"):
        game = quiz.Quiz(item, (item["answer"], *item["wrong"]), time.monotonic())
        assert quiz.route(game, f"Nem {item['answer']}!").action != "quiz_right", item["id"]
        assert quiz.route(game, f"{item['answer']}, nem?").action == "quiz_right", item["id"]


def test_a_withdrawn_cell_is_asked_again():
    for text in ("B2! Vissza!", "B2! Jaj, vissza!", "B2! Mégse!", "B2! Visszavonom!", "B2! Bocsi, tévedtem!", "B2! Elrontottam!", "Jó, akkor B2! Jaj, mégsem!"):
        game = tictactoe()
        move = humor.current_move(player(game), text)
        assert (move.action, move.game.cells) == ("game_unclear", game.cells) and has(move.text, "ttt.remind"), text
        assert not passed_on.supported(game, "B2", text), text
    for text in ("B2! Mégse! Inkább C1!", "B2! Bocsi, tévedtem, C1!"):
        assert not passed_on.supported(tictactoe(), "B2", text) and passed_on.supported(tictactoe(), "C1", text), text
    assert humor.current_move(player(tictactoe()), "B2! Bocsi, tévedtem! C1!").game.cells[2] == "X"
    assert humor.current_move(player(tictactoe()), "Mégse B2!").action != "game_move" and not passed_on.supported(tictactoe(), "B2", "Jaj, mégse B2!")


CHATTY = ("Szerintem {} lesz az, mert az a legjobb!", "Jaj, mondtam már, hogy {}, nem érted?", "Hát, na, {}, azt hiszem, mert mást nem tudok!")


def test_the_model_may_pass_on_another_accepted_form():
    """"lámpalázam?", passed on as "lámpaláz", was refused as the child's own thing, like "kutyám"."""
    riddles = {item["id"]: humor.Riddle(item, time.monotonic()) for item in humor._catalog("riddles")}
    text = "lámpalázam? Na, ez már jobb, mint a babás találós kérdések!"
    assert all(passed_on.supported(riddles["r0138"], said, text) for said in ("lámpaláz", "a lámpaláz", "lámpalázam"))
    for sentence in ("Unom ezt.", "Lázam van.", "Nem lámpalázam!", "Lámpalázam? Nem, hagyjuk!"):
        assert not passed_on.supported(riddles["r0138"], "lámpaláz", sentence), sentence
    assert not passed_on.supported(riddles["r0001"], "csiga", "A csigám otthon van.")
    failed = [(key, said, passed) for key, game in riddles.items() for said in game.item["accept"] for passed in game.item["accept"]
              if humor.fold(said) not in humor._QUESTION and humor.fold(passed) not in humor._QUESTION and not passed_on._DENIED.search(said) and not passed_on._ASIDE.search(said)  # "nem füstöl", "öt perc" mostly mean something else.
              and not passed_on.supported(game, passed, CHATTY[2].format(said))]
    assert not failed, (len(failed), failed[:20])


def test_every_solution_is_accepted_in_a_chatty_sentence():
    failed = []
    assert library.active("word") and library.active("quiz")
    for sentence in CHATTY:
        for item in humor._catalog("riddles"):
            for said in {form.strip("?") for form in (item["answer"], *item["accept"][:1])}:
                if said.lower() == "mi" and sentence == CHATTY[0]:
                    continue  # "Szerintem mi lesz az" asks.
                if not passed_on.supported(humor.Riddle(item, time.monotonic()), said, sentence.format(said)):
                    failed.append((item["id"], sentence.format(said)))
        for item in library.active("word"):
            game = games.WordGame(band=SMALL, word=item, riddle=games._word_riddle(item, SMALL, lines.Lines()))
            if not passed_on.supported(game, item["word"], sentence.format(item["word"])):
                failed.append((item["id"], sentence.format(item["word"])))
        for item in library.active("quiz"):
            game = quiz.Quiz(item, (item["answer"], *item["wrong"]), time.monotonic())
            if not passed_on.supported(game, item["answer"], sentence.format(item["answer"])):
                failed.append((item["id"], sentence.format(item["answer"])))
    assert not failed, (len(failed), failed)


def test_a_comparison_names_no_option():
    text = "A gepárd! Az nagyon gyors! Gyorsabb, mint a ló, ugye?"
    assert passed_on.supported(FAST, "a gepárd", text) and not passed_on.supported(FAST, "a ló", text)


def test_the_model_may_pass_on_only_the_corrected_option():
    text = "Mondtam már, hogy a tüdőd! Nem, várj, a szíved mert úgy dobog!"
    assert quiz.choice(HEART, text) is None and passed_on.supported(HEART, "a szíved", text) and not passed_on.supported(HEART, "a tüdőd", text)
    assert not passed_on.supported(TOWER, "Párizs", "London vagy Párizs, na, mondd meg!")
    assert passed_on.supported(KING, "Szent István", "Szent István, mert ugye ő volt az a híres király!")
    assert not passed_on.supported(KING, "Mátyás király", "Hát, valamelyik király, mert az híres!")


GO_ON = ("Igen, kérek szépen!", "Kérünk!", "Kérünk szépen!", "Igen, kérünk még egyet!", "Jee, eltaláltam! Igen, mehet még egy kérdés!", "Jee, eltaláltam! Igen, mehet", "Igen, mehetünk! Jött egy új kérdés? Hihi,", "Igen, kezdjük gyorsan!", "Igen! Nagyon okos vagyok!",
         "Igen! Ügyes vagy, Robi!", "Hihi, de jó! Igen, jöhet!", "Jaj, de izgi! Igen, igen, igen!", "Igen, folytassuk! Jaj, én tudtam, hogy", "Igen, jöhet! Csak ne legyen nagyon nehéz!", "Jöhet! De ez nehéz lesz, ugye? Mondj egy nehezet!", "Igen, kérek még egyet! Csak most nehezebbet, jó?")
AGAIN = {
    "Játsszunk még egyet?": "Játsszunk! / Még egyet!", "Jöhet egy új kör?": "Jöhet! / Jöhet egy új kör! / Új kör!", "Kezdjük újra?": "Kezdjük! / Kezdjük újra! / Újra!",
    "Van kedved még egy játékhoz?": "Van! / Van kedvem! / Még egy játékhoz van!", "Még egyszer?": "Még egyszer! / Még! / Igen! Még egyszer!",
    "Játszanál még velem?": "Játszanék! / Játszom! / Igen, játszanék még veled! / Szívesen!", "Mehet még egy menet?": "Mehet! / Mehet még egy menet! / Még egy menet!",
    "Na, nekifutunk megint?": "Nekifutunk! / Fussunk neki! / Megint! / Nekifutunk megint!",
    "Jöhet a következő?": "Jöhet! / Jöhet a következő!", "Kérsz még egyet?": "Kérek! / Kérek még egyet! / Még egyet!", "Mehetünk tovább?": "Mehetünk! / Tovább! / Mehetünk tovább!",
    "Mondjak egy újabb kérdést?": "Mondj! / Mondjál! / Mondj egy újabbat!", "Van kedved még egyhez?": "Van! / Van kedvem! / Még egyhez van!", "Folytassuk?": "Folytassuk!",
    "Na, nézzünk még egyet?": "Nézzünk! / Nézzünk még egyet!", "Feltehetek még egy kérdést?": "Feltehetsz! / Tegyél fel! / Még egy kérdést!",
    "Jöhet még három?": "Jöhet! / Jöhet még három!", "Tanuljunk még hármat?": "Tanuljunk! / Még hármat!", "Kérsz három új szót?": "Kérek! / Kérek három új szót!",
    "Mehet a következő három?": "Mehet! / Mehet a következő három!", "Van kedved még háromhoz?": "Van! / Még háromhoz van!"}


@pytest.mark.parametrize("key, kinds", [("game.again", ("memory", "tictactoe", "word")), ("quiz.next", ("quiz",)), ("lang.more", ("language",))])
def test_every_offer_of_another_round_understands_its_natural_answers(key, kinds):
    for line in lines.catalog()[key]:
        for kind in kinds:
            game = replace(OPEN[kind](), **{"solved" if kind == "quiz" else "over": True})
            for text in ("Igen!", "Még!", *AGAIN[line].split(" / ")):  # A new line needs its answers here.
                assert humor.current_move(player(game), text).action in ("quiz", "game"), (line, text)
            assert humor.current_move(player(game), "Nem!").action in ("quiz_end", "game_end")


OTHER = ("Jöhet, jöhet! Jaj, várj, tudtad, hogy a dinoszauruszok...", "Igen, dinós kvíz! Jee, a T-rex a kedvencem!", "Igen, és mesélj egy mesét!",
         "Igen! Kapcsold fel a lámpát!", "Igen, de előbb inni kérek!", "Képzeld, van egy kutyám!", "Jó volt! Van egy kutyám!", "Igen! Hány éves vagy?", "Igen! Szia!",
         "Igen... vagy nem, elég volt!", "Jöhet a mese!", "Igen, majd később!", "Igen, elfáradtam.", "Igen, megyek vacsorázni.", "Igen, valami mást!", "Mondj valamit!", "Kérek valamit!",
         "Igen, abbahagyhatjuk!", "Igen, kiszállok.", "Igen, ennyi mára!", "Igen, még egyet! Jaj, ezertizennégy méter, az nagyon magas! Jöhet!",
         "Igen, folytassuk! Jaj, én tudtam, hogy Párizs! Jöhet a következő!")


def test_a_yes_with_a_remark_goes_on():
    over = (question(solved=True), memory(over=True), tictactoe(over=True), word(over=True), replace(language(), over=True))
    for game in over:
        for text in GO_ON:
            assert humor.current_move(player(game), text).action in ("quiz", "game"), text
        for text in OTHER:
            assert humor.current_move(player(game), text).action == "ordinary", text
    assert all(humor.current_move(player(game), "Igen, de inkább amőbázzunk!").game.wanted == "tictactoe" for game in over[1:])
    for text in ("Igen igen, kérdezz még! Jöhet a következő!", "Kérdezz még valamit!"):
        assert humor.current_move(player(question(solved=True)), text).action == "quiz", text
    assert humor.current_move(player(tictactoe(over=True)), GO_ON[0]).game.robot_first
    assert humor.current_move(player(games.Offer(kinds=("word",))), "Hihi, de jó! Igen, jöhet!").game.wanted == "word"
    assert humor.current_move(player(games.Offer(kinds=("word", "memory"))), "Hihi, de jó! Igen, jöhet!").action == "ordinary"


@pytest.mark.parametrize("text, cell", [
    ("Jó, akkor B2! Középre megyek, az a legjobb.", 4), ("Hihi, ez az! A jobb alsóba!", 8), ("C1! Nehogy már te nyerj, te lassú vasdarab!", None),
    ("C1! Vagy B2!", None), ("C1! Az jó lesz?", None), ("C1! Nem, mégsem!", None), ("C1, nem B2!", None), ("C1! Miért te kezdted", None), ("Azt láttam, hogy C1 foglalt!", None),
    ("C1! Kapcsold fel a lámpát!", None), ("C1! Szia!", None), ("Láttam egy kutyát!", None)])
def test_a_clear_cell_with_a_remark_is_a_move(text, cell):
    game = tictactoe()
    move = humor.current_move(player(game), text)
    assert (move.action, move.game.cells[cell]) == ("game_move", "X") if cell is not None else move.action != "game_move"


@pytest.mark.parametrize("kind", OPEN)
def test_talk_keeps_a_game_open_but_not_for_ever(kind):
    def at(second, game, text):
        with patch.object(humor.time, "monotonic", return_value=1000.0 + second):
            return humor.current_move(player(game), text)
    fresh = replace(OPEN[kind](), started=1000.0)
    game = fresh
    for second in (60, 120, 175):
        move = at(second, game, "Képzeld, ma láttam egy nagy kutyát!")
        assert move.action == "game_talk"
        game = move.game
    assert not game.expired_at(1185) and not game.expired_at(1350) and game.expired_at(1000 + 175 + 300)
    if kind == "riddle":
        assert at(185, game, "A csiga!").action == "correct" and at(185, fresh, "A csiga!").action == "ordinary"
    for second in range(200, 2000, 100):
        move = at(second, game, "Képzeld, ma láttam egy nagy kutyát!")
        if move.action != "game_talk":
            break
        game = move.game
    assert 700 < second <= 1000  # Ten minutes after the last move, and then the usual silence.


@pytest.mark.parametrize("kind", ["riddle", "quiz", "word", "language"])
def test_a_give_up_in_other_words_is_supported(kind):
    game = OPEN[kind]()
    for text in ("Mondd meg a megoldást, légyszi, mert ez nehéz!", "Feladjuk, jó?", "Fel akarom adni ezt.", "Jaj, nem tudom, mondd meg!", "Jaj, feladom, túl nehéz ez nekem!"):
        assert passed_on.supported(game, "feladom", text), text
    for text in ("Nem adom fel!", "Ne áruld el!", "Nem akarom feladni!", "Ne mondd meg!", "Ez nehéz.", "Ez egy nehéz feladat."):
        assert not passed_on.supported(game, "feladom", text), text


def test_every_pair_is_called_a_pair():
    for key in ("memory.pair", "memory.recall", "memory.streak"):
        assert all(re.search(r"\bpár(?:ja)?\b", line) for line in lines.catalog()[key]), key
    for _ in range(10):
        first = games.route(memory(), "Egy és négy")
        assert has(first.text, "memory.pair") and has(first.text, "memory.done") and "van hátra" not in first.text
        assert not has(games.route(first.game, "Kettő és öt").text, "memory.done")


# --- Whole turns ---------------------------------------------------------------------------------------------------------

def start(real, say, text="Játsszunk memóriát!"):
    real.kids_asked = True
    say(text)
    play(real)
    return real.active_riddle


def test_talk_keeps_the_game_and_the_history_clean(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    game = start(real, say)
    say("Nem értem.", "Mondj két számot!")
    assert real.active_riddle == game and real.active_riddle.talked and real.said == [] and real._playback_only_sid != real.sentence_id
    sent = real.llm.response_with_functions.call_args.args[1]
    assert "<game>" in sent[-1]["content"] or any("<game>" in m["content"] for m in sent if m["role"] == "system")
    kept = json.dumps([vars(m) for m in real.dialogue.dialogue], ensure_ascii=False, default=str)
    assert "Nem értem" in kept and "Mondj két számot" in kept and "<game>" not in kept and "numbers_still" not in kept
    say("Egy és kettő")
    assert real.active_riddle.tries == 1 and not real.llm.response_with_functions.called
    say("Mesélj egy mesét!", "Egyszer volt.")
    assert real.active_riddle is None and real.story_active
    assert "<game>" not in json.dumps(real.llm.response_with_functions.call_args.args[1])


def test_an_aborted_talk_keeps_the_game(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    game = start(real, say)

    def aborted(*args, **kwargs):
        real.client_abort = True
        return iter([("Mondj", None)])
    with patch.object(real.llm.response_with_functions, "side_effect", aborted):
        real.chat("Nem értem.")
    assert real.active_riddle == game
    real.client_abort = False
    say("Egy és kettő")
    assert real.active_riddle.tries == 1


@pytest.mark.parametrize("ask", ["Játsszunk memóriát!", "Kvízezzünk!", "Mondj egy találós kérdést!", "Játsszunk szókitalálót!"])
def test_the_model_ends_the_game_with_the_servers_words(talk, ask):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    assert start(real, say, ask)
    say("Unom ezt az egészet.", [("start_mode", dict(kind="stop"))])
    assert real.active_riddle is None and real.said[0] in lines.catalog()["game.end"] and real._mode_opening == (real.sentence_id, real.said[0])
    assert real.llm.response_with_functions.call_count == 1
    play(real)
    assert real.active_riddle is None and not real._pending_riddle


def entry_text(name):
    from core.kids import entry

    return getattr(entry, name)


def test_the_model_is_told_to_speak_as_a_playmate():
    """"A száz forintot még nem küldtem be", "a játék most nem fogadta el": it repeated what it had read."""
    for text in (entry_text("NO_MOVE"), entry_text("JUDGED"), entry_text("JUDGED_TALK"), state._RULES):
        assert not re.search(r"server|the game (?:does|did)|Not accepted", text), text
    assert "playmate" in entry_text("NO_MOVE") and "playmate" in state._RULES


def test_the_model_passes_on_a_move_among_other_words(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    assert start(real, say, "Játsszunk amőbát!")
    say("Jó, akkor B2 lesz az, mert az a legjobb.", [("start_mode", dict(kind="move", topic="B2"))])
    game = real.active_riddle  # At once, as for a move without the model: an abort must not lose the game.
    assert game.cells[4] == "X" and "teszek" in real.said[0] and real.llm.response_with_functions.call_count == 1
    play(real)
    assert real.active_riddle is game and '"X"' in shown(b)
    say("Hát, talán a sarok mellé?", [("start_mode", dict(kind="move", topic="valahová"))], "Melyik mezőre?")
    assert real.active_riddle == game and real.said == [] and entry_text("NO_MOVE") in [m.content for m in real.dialogue.dialogue if m.role == "tool"]


def test_a_passed_on_answer_is_judged_and_its_result_kept_from_the_model(talk):  # noqa: F811
    real, b, say = talk
    game = start(real, say, "Kvízezzünk!")
    say(f"Jaj, mondtam már ezerszer, hogy {game.item['answer']}, nem érted?", [("start_mode", dict(kind="move", topic=game.item["answer"]))])
    assert real.active_riddle.solved and game.item["explanation"] in real.said[0]
    kept = json.dumps([vars(m) for m in real.dialogue.dialogue], ensure_ascii=False, default=str)
    assert game.item["explanation"] not in kept and real.said[0] not in kept


MOUSE = dict(WORD, word="egér", syllables=["e", "gér"], accept=["egérke"], clues=["Kicsi, szürke, és szereti a magokat.", "Fürgén beszalad a lyukba.", "A cica kergeti."])


@pytest.mark.parametrize("kind", ["word", "riddle"])
@pytest.mark.parametrize("text, guess, local", [
    ("Cinege!", "cinege", False), ("Cinege! Azt mondtam, hogy cinege!", "cinege", False), ("Cinege! C-I-N-E-G-E! Miért nem érted?", "cinege", False),
    ("Kacsa! Azt mondtam, hogy kacsa!", "kacsa", True), ("Eper! Miért nem érted?", "eper", False), ("Jaj, hát a vakond az, na, mert az ás!", "a vakond", False)])
def test_a_clear_guess_is_judged(talk, kind, text, guess, local):  # noqa: F811
    real, b, say = talk
    mouse = games.WordGame(band=SMALL, word=MOUSE, riddle=games._word_riddle(MOUSE, SMALL, lines.Lines()))
    real.active_riddle = mouse if kind == "word" else riddle(hints_given=1)
    if kind == "riddle":
        real.active_riddle = replace(real.active_riddle, item=dict(SNAIL, answer="az egér", accept=["egér"]))
    say(text, [("start_mode", dict(kind="move", topic=guess))])
    game = real.active_riddle
    assert real.llm.response_with_functions.call_count == (0 if local else 1)
    if kind == "word":
        assert has(real.said[0], "word.miss") and MOUSE["clues"][1] in real.said[0] and game.riddle.hints_given == 1
    else:
        assert has(real.said[0], "riddle.wrong") and game.misses == 1


def test_a_misheard_answer_is_asked_again_and_talk_is_no_guess():
    game = replace(riddle(), item=dict(SNAIL, answer="a katica", accept=["katica"]))
    assert humor.judge_guess(player(game), "katika").action == "unclear"
    for text in ("unom ezt", "mi ez", "nem értem"):
        assert humor.judge_guess(player(game), text).action not in ("wrong", "correct"), text
    assert humor.current_move(player(game), "Veréb? Nem,").action == "game_talk"
    assert not passed_on.supported(game, "cinege", "Ööö... veréb? Nem,")


def test_a_move_without_a_game_is_no_move(talk):  # noqa: F811
    real, b, say = talk
    say("Akkor B2!", [("start_mode", dict(kind="move", topic="B2"))], "Mit szeretnél?")
    assert real.active_riddle is None and real.said == []
    assert "No game is open" in json.dumps([m.content for m in real.dialogue.dialogue if m.role == "tool"])


def results(real):
    return json.dumps([m.content for m in real.dialogue.dialogue if m.role == "tool"], ensure_ascii=False)


@pytest.mark.parametrize("call", [dict(kind="move", topic="igen"), dict(kind="quiz")])
def test_the_same_quiz_goes_on_through_the_model(talk, call):  # noqa: F811
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    say(real.active_riddle.item["answer"])
    assert real.active_riddle.solved
    say("Jöhet, de valami viccesebb!", [("start_mode", call)])
    assert "another one" in json.dumps(real.llm.response_with_functions.call_args.args[1])
    play(real)
    assert (real.active_riddle.asked, real.active_riddle.right) == (2, 1) and real.kids_left is None and "No game is open" not in results(real)


def test_the_quiz_goes_on_after_small_talk_but_not_after_a_no(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    say(real.active_riddle.item["answer"])
    say("Várj, tudtad, hogy van egy kutyám?", "Nem tudtam! Folytassuk?")
    say("Akkor B2!", [("start_mode", dict(kind="move", topic="B2"))], "Mit szeretnél?")
    assert real.active_riddle is None and "No game is open" in results(real)
    sent = json.dumps(real.llm.response_with_functions.call_args_list[0].args[1])
    assert "another one" not in sent and "finished a moment ago" in sent
    say("Igen, jöhet a következő!", [("start_mode", dict(kind="move", topic="jöhet"))])
    play(real)
    assert real.active_riddle.asked == 2
    say(real.active_riddle.item["answer"])
    say("Nem, inkább mondok valamit!", [("start_mode", dict(kind="move", topic="nem"))], "Mondd csak!")
    assert real.active_riddle is None and real.said == []


def test_a_wish_for_something_else_gets_the_menu(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Mondj egy találós kérdést!")
    say("Nem kell ötlet, unom. Mást akarok! Mit tudsz még?", [("start_mode", dict(kind="menu"))])
    play(real)
    assert "legyen?" in real.said[0] and isinstance(real.active_riddle, games.Offer)


def test_a_finished_board_game_goes_on_through_the_model(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Játsszunk amőbát!")
    real.active_riddle = tictactoe(over=True, last_move=time.monotonic())
    say("Jöhet, de valami viccesebb!", [("start_mode", dict(kind="move", topic="jöhet"))])
    play(real)
    assert real.active_riddle.robot_first and "O" in real.active_riddle.cells


def test_an_unknown_quiz_topic_is_refused_honestly(talk):  # noqa: F811
    real, b, say = talk
    real.kids_asked = True
    dinos = [("start_mode", dict(kind="quiz", topic="dinoszauruszok"))]
    say("Igen, dinós kvíz! Jee, a T-rex a kedvencem!", dinos, "Dinós kvízem nincs. Jó lesz vegyes?")
    assert real.active_riddle is None and real.said == [] and "quizzes have no topics" in results(real)
    say("Jó, legyen!", dinos)  # The model may repeat the topic; the child took mixed questions.
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz)


@pytest.mark.parametrize("text, topic", [("Kvízezzünk valamit most!", "általános tudás"), ("Valami kvízes!", "állatok"), ("Kicsit nehezebb jöhet!", "kicsit nehezebb"), ("Általános kvízt kérek!", "általános tudás"), ("Nagyon nehéz kvízt kérek!", "nagyon nehéz"), ("Valami kvízes!", "kvíz")])
def test_a_topic_the_child_did_not_name_does_no_harm(talk, text, topic):  # noqa: F811
    real, b, say = talk
    real.kids_asked = True
    say(text, [("start_mode", dict(kind="quiz", topic=topic))])
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz)


@pytest.mark.parametrize("ask", ["Mondj egy találós kérdést!", "Kvízezzünk!"])
def test_the_model_cannot_solve_it_for_the_child(talk, ask):  # noqa: F811
    real, b, say = talk
    game = start(real, say, ask)
    solve = [("start_mode", dict(kind="move", topic=game.item["answer"]))]
    say("Unom ezt.", solve, "Kérsz egy kis segítséget?")
    assert real.active_riddle == game and real.said == [] and game.item["explanation"] not in json.dumps([vars(m) for m in real.dialogue.dialogue if m.role == "tool"], ensure_ascii=False)
    offered = [{f["function"]["name"] for f in call.kwargs["functions"]} for call in real.llm.response_with_functions.call_args_list]
    assert len(offered) == 2 and "start_mode" in offered[0] and "start_mode" not in offered[1]  # One refused move, then it has to answer.
    say("Nem értem.", "Segítsek?")
    assert "start_mode" in {f["function"]["name"] for f in real.llm.response_with_functions.call_args.kwargs["functions"]}


@pytest.mark.parametrize("kind, passed, said, right", [
    ("riddle", "csiga", "Unom ezt.", False), ("riddle", "csiga", "Hát, szerintem ez a csiga, mert lassú!", True), ("riddle", "csiga", "Jaj, a csigga az, hidd el!", True),
    ("riddle", "csiga", "Csi ga! Mondtam már!", True), ("riddle", "csiga", "Kutya? Vagy nem is tudom.", False),
    ("riddle", "kérek egy tippet", "Ez nehéz.", True), ("riddle", "kérek egy tippet", "Ez nehéz, talán a csiga!", False), ("riddle", "feladom", "Jaj, feladom, túl nehéz ez nekem!", True),
    ("riddle", "feladom", "Unom ezt.", False),
    ("riddle", "feladom", "Nem, feladom!", True), ("riddle", "feladom", "Nem, mondd meg, légyszi!", True), ("riddle", "feladom", "Nem adom fel!", False), ("riddle", "feladom", "Sosem adom fel!", False), ("riddle", "feladom", "Dehogy adom fel!", False),
    ("riddle", "feladom", "Soha nem adom fel!", False), ("riddle", "feladom", "Dehogyis adom fel!", False), ("riddle", "feladom", "Eszem ágában sincs feladni!", False), ("riddle", "feladom", "Nem, nem adom fel!", False),
    ("quiz", "nyolc", "Unom ezt.", False), ("quiz", "nyolc", "Mondtam már, hogy nyolc, nem érted?", True), ("quiz", "nyolc", "A második, mondtam már!", True),
    ("quiz", "nyolc", "Az első, mondtam már!", False), ("quiz", "a második", "Hát, a nyolc, azt hiszem!", True), ("quiz", "a második", "Ez nehéz.", False),
    ("quiz", "hat", "Hát, ezt unom.", False), ("quiz", "hat", "Hát, a hat, na!", True), ("quiz", "kérek egy tippet", "Ez nehéz.", False),
    ("word", "kacsa", "Unom ezt.", False), ("word", "kacsa", "Jaj, a kacsák, mondtam már!", True), ("word", "Van benne K betű?", "Jó, de a ká betű, az van benne?", True),
    ("word", "Van benne K betű?", "Unom ezt.", False), ("word", "kérek egy tippet", "Ez túl nehéz.", True),
    ("tictactoe", "B2", "Bé... na, kettő, az!", True), ("tictactoe", "B2", "Középre megyek, az a legjobb!", True), ("tictactoe", "C1", "A jobb felsőbe, oda, na!", True),
    ("tictactoe", "A1", "Á-egy! Á-egy! Nem hallod?", True), ("tictactoe", "C3", "Kilenc.", False), ("tictactoe", "B2", "Jó, akkor a kettest!", False),
    ("tictactoe", "B2", "Unom ezt.", False), ("tictactoe", "B2", "B3, mondtam már!", False),
    ("memory", "kettő és öt", "Jaj, legyen a kettest meg az ötöst, na!", True), ("memory", "kettő és öt", "Azt a kettest, amelyik ott van!", False),
    ("tictactoe", "A1", "Ez a játék egy hülyeség.", False), ("tictactoe", "A1", "Á... na, egy, az!", True), ("tictactoe", "B2", "Ne a B2-re!", False),
    ("memory", "öt", "Öt éves vagyok.", False), ("memory", "öt", "Nem az öt, inkább a hat!", False), ("memory", "hat", "Nem az öt, inkább a hat!", True),
    ("word", "Van benne A betű?", "Unom ezt a játékot.", False), ("word", "Van benne A betű?", "Na és az a betű, az van?", True), ("riddle", "csiga", "Nem a csiga, tudom!", False),
    ("riddle", "piros alma", "Van egy nagy piros biciklim.", False), ("riddle", "piros alma", "Jaj, hát az alma, na!", True),
    ("tictactoe", "B2", "Pé kettő, mondtam már!", True), ("tictactoe", "B2", "Jaj, bekettő, na!", True), ("tictactoe", "C3", "Szé három, nem érted?", True),
    ("riddle", "csiga", "Mit kell csinálni?", False), ("riddle", "csiga", "Szerintem ez nehéz.", False), ("riddle", "csiga", "Láttam a csigám nyomát.", False),
    ("quiz", "nyolc", "Hat vagy nyolc, nem is tudom!", False), ("quiz", "nyolc", "Az első vagy a második, nem?", False), ("memory", "hat", "Hát, unom.", False), ("memory", "kettő és öt", "A 25, na!", True)])
def test_a_passed_on_move_must_be_in_the_sentence(kind, passed, said, right):
    game = OPEN[kind]()
    if kind == "riddle":
        game = replace(game, item=dict(SNAIL, answer="a csiga", accept=["csiga"]))
    assert passed_on.supported(game, passed, said) is right


@pytest.mark.parametrize("answer, sentence, right", [
    ("eper", "Az egér, tudom!", False), ("világítótorony", "Jaj, villám, na!", False), ("szél", "Szerintem ez jó, na!", False), ("szem", "Szerintem ez unalmas.", False),
    ("hal", "Nem hallod?", False), ("hal", "Mondtam már, hogy halak!", True), ("katica", "Jaj, katika, na!", True), ("a dagály", "Hát adagáj, mondtam!", True),
    ("mi", "Mi ez?", False), ("mi", "Mi?", False), ("mi", "Nem tudom, mi!", False), ("mi", "Mondd már meg, hogy mi!", False),
    ("mi", "Mi! Mondtam már, hogy mi! Nem hallod, vagy tényleg béna vagy?", True), ("mi", "Várj, az nem a mi? Ré, mi! Mert visszakérdeztél, hogy mi!", True),
    ("mi", "Mi! M-I! Most már tényleg unom, miért kell ezt ezerszer mondani?", True), ("kutya", "Nem tudom, mi az a kérdés, kutyám is van.", False), ("kutya", "Nem tudom, talán a kutyák!", True)])
def test_only_a_really_similar_word_supports_an_answer(answer, sentence, right):
    assert passed_on.supported(replace(riddle(), item=dict(SNAIL, answer=answer, accept=[answer])), answer, sentence) is right


def test_a_wrong_option_that_was_not_chosen_costs_no_try(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    real.active_riddle = game = quiz.Quiz(dict(LEGS, answer="a macska", wrong=["a kutya", "a ló"]), ("a macska", "a kutya", "a ló"), time.monotonic())
    say("Nem tudom, mi az a kérdés, kutyám is van.", [("start_mode", dict(kind="move", topic="a kutya"))], "Melyiket választod?")
    assert real.active_riddle == game and real.said == []


@pytest.mark.parametrize("text, cell", [("Pé kettő", 4), ("Bekettő!", 4), ("Szé három", 8), ("Tedd be egy sarokba!", None), ("Tedd B1-be!", 1)])
def test_misheard_columns(text, cell):
    assert games.place(text) == cell


def test_a_language_answer_is_supported_by_its_words():
    game = language()
    answer = game.asked.item["answer"]
    assert passed_on.supported(game, answer, f"Jaj, hát az, hogy {answer}, tudom!") and not passed_on.supported(game, answer, "Unom ezt.")


@pytest.mark.parametrize("kind", OPEN)
def test_a_bare_yes_or_no_answers_the_model(kind):
    game = OPEN[kind]()
    asked = humor.current_move(player(game), "Unom.").game
    for text in ("Igen.", "Nem.", "Nem jó.", "Igen, köszi!", "Hát, jó."):
        assert humor.current_move(player(asked), text).action == "game_talk", text
        assert humor.current_move(player(game), text).action != "game_talk", text
    for text in ("Várj!", "Gondolkodom."):
        assert humor.current_move(player(asked), text).action != "game_talk", text
    if kind == "memory":
        after = humor.current_move(player(asked), "Egy").game
        assert not after.talked and humor.current_move(player(after), "Igen.").action == "game_wait"


def test_yes_after_the_offer_of_something_else_gets_the_menu(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say)
    say("Unom.", "Játsszunk inkább valami mást?")
    assert any(line in json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False) for line in lines.catalog()["game.leave"])
    say("Nem.", "Jó, melyik kártya jön?")
    assert real.active_riddle and not real.said
    say("Igen.", [("start_mode", dict(kind="menu"))])
    play(real)
    assert isinstance(real.active_riddle, games.Offer) and "legyen?" in real.said[0]


def test_a_question_to_the_bored_child_can_be_answered_with_yes(talk):  # noqa: F811
    assert not any(" vagy " in line for line in lines.catalog()["game.leave"])
    real, b, say = talk
    b.subscribe()
    start(real, say, "Játsszunk amőbát!")
    asks = lambda: any(line in json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False) for line in lines.catalog()["game.leave"])  # noqa: E731
    say("C1! Unom már.", "Játsszunk inkább valami mást?")
    assert asks()
    start(real, say, "Kvízezzünk!")
    say(f"{real.active_riddle.item['answer']}! Unom már.", "Eltaláltad! Kérsz még egyet?")
    assert real.active_riddle.solved and not asks()  # A yes brings the next question, so nothing else is asked.


def test_with_one_card_open_only_one_more_is_asked_for():
    game = memory(shown=(0,))
    many = games.route(game, "kettő, három")
    assert many.action == "game_unclear" and has(many.text, "memory.first.teach") and many.game.shown == (0,)
    assert has(games.reminder(game)(), "memory.first.teach") and has(games.reminder(memory())(), "memory.remind")


def test_examples_are_free_cells_and_cards():
    cells = ("X", "O", None, "O", "X", None, "X", None, "O")
    for _ in range(60):
        text = tictactoe().lines.say("ttt.turn.teach", **games._examples(tictactoe(cells=cells)))
        assert set(re.findall(r"[ABC][123]", text)) <= {"C1", "C2", "B3"} and "{" not in text
        named = games._examples(memory(found=frozenset({0, 3})))
        assert named["one"] != named["two"] and {named["one"], named["two"]} <= {"kettő", "három", "öt", "hat"}


def test_no_help_is_offered_after_the_last_hint():
    last = riddle(hints_given=len(SNAIL["hints"]))
    asked = humor.current_move(player(last), "Kérek egy tippet!")
    assert asked.action == "no_hints"
    for text in ("Igen.", "Öö...", "Nem tudom."):
        assert humor.current_move(player(asked.game), text).text in ("Ha feladod, mondd azt, hogy feladom!", *lines.catalog()["game.wait"])
    secret = word()
    secret = replace(secret, riddle=replace(secret.riddle, hints_given=len(secret.riddle.item["hints"])))
    assert "segít" not in games.reminder(secret)()


def test_a_block_is_named_only_when_there_was_one():
    rng = random.Random(3)
    for _ in range(400):
        game, robots = tictactoe(), None
        while not game.over:
            cell = rng.choice([i for i, c in enumerate(game.cells) if not c])
            before = game.cells
            move = games.route(replace(game, last_move=time.monotonic()), games.cell_name(cell), rng=rng)
            game = move.game
            robots = next((i for i, c in enumerate(game.cells) if c == "O" and not before[i]), None)
            two = robots is not None and any(robots in line and sorted(str(game.cells[i]) for i in line) == ["O", "X", "X"] for line in games._LINES)
            if not game.over:
                assert has(move.text, "ttt.block") == two


def test_a_taken_cell_says_whose_mark_is_there():
    game = tictactoe(cells=("O", None, None, None, "X", None, None, None, None))
    for text, key in (("Középre!", "ttt.taken.yours"), ("A1", "ttt.taken.mine")):
        move = humor.current_move(player(game), text)
        assert move.action == "game_unclear" and has(move.text, key) and move.game.cells == game.cells


def test_small_children_hear_the_places_only_in_words():
    letters = re.compile(r"\b[ABC][123]\b|betű|szám")
    for n in range(40):
        known = dict(band=kids.band_for(8), age_unknown=True) if n % 2 else dict(band=SMALL)
        game, _commit = games.start(NS(), games.Request(**known, wanted="tictactoe", robot_first=True), True)
        assert "only in words" in state.block(player(replace(game.game, last_move=time.monotonic())))
        texts = [game.text]
        for text in ("Középre!", "Fent balra!", "Lent jobbra!", "Lent balra!"):
            game = humor.current_move(player(replace(game.game, over=False)), text) or game
            texts.append(game.text)
        texts += [games.reminder(replace(game.game, over=False))(), games._where_tictactoe(game.game)]
        assert not any(letters.search(text) for text in texts), texts
    assert not letters.search(" ".join(line for key, options in lines.catalog().items() if key.startswith("ttt.") and key.endswith(".small") for line in options))


def test_the_board_games_praise_everybody_alike():
    """They start without the question about the age, so a teenager or an adult may be playing."""
    said = " ".join(line for key, options in lines.catalog().items() if key.startswith(("memory.", "ttt.")) for line in options).lower()
    assert not re.search(r"ügyes|szépen figyel|kitartott", said)


MAMA, WASHING = (next(r for r in library.everything("riddle") if r["id"] == rid) for rid in ("r0147", "r0281"))  # Also while a check is waiting.


@pytest.mark.parametrize("said, right", [("Ma, ma, a mamát", True), ("Ma-ma, az mama", True), ("a nagymamát, a mamát", False), ("ma", False)])
def test_the_way_to_the_answer_is_no_second_guess(said, right):
    """The model passes on the child's own words; the riddle's own words beside the answer are no other guess."""
    game = humor.Riddle(MAMA, time.monotonic())
    assert (humor.judge_guess(player(game), said).action == "correct") is right


@pytest.mark.parametrize("rest, action", [("A mosófa!", "correct"), ("A mosófa? Vagy a mosódeszka?", "game_talk"), ("", "repeat"), ("Mi az?", "repeat")])
def test_a_guess_after_the_repeated_riddle_is_a_guess(rest, action):
    text = f"Hmm, erdőn vágták, patakparton csattogott... {rest}"
    assert humor.current_move(player(humor.Riddle(WASHING, time.monotonic())), text).action == action


@pytest.mark.parametrize("text, action", [("Nem tudom... súgjál egy kicsit!", "hint"), ("Súgjál!", "hint"), ("Segítsél egy kicsit!", "hint"), ("Hát, nem tudom, mi lehet ez...", "unclear"),
                                          ("Nem tudom... adsz valami segítséget?", "game_talk")])
def test_a_plea_for_a_hint_is_never_answered_with_the_offer_of_one(text, action):
    assert humor.current_move(player(riddle()), text).action == action


def test_line_breaks_are_not_spoken():
    with patch.dict(sys.modules, {"config.logger": Mock(), "core.utils.util": Mock(check_emoji=lambda text: text)}):
        from core.utils.tts import MarkdownCleaner
    assert MarkdownCleaner.clean_markdown("Fáj a hasa.<br>Vagy<br/>nem.") == "Fáj a hasa. Vagy nem."


def test_stop_without_a_game_is_just_answered(talk):  # noqa: F811
    real, b, say = talk
    say("Unom ezt az egészet.", [("start_mode", dict(kind="stop"))], "Mihez lenne kedved?")
    assert real.said == [] and "No game is open" in json.dumps([m.content for m in real.dialogue.dialogue if m.role == "tool"])


def test_another_mode_or_a_lesson_replaces_the_open_game(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say)
    say("Inkább valami kvízeset.", [("start_mode", dict(kind="quiz"))])
    assert real.active_riddle is None
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz)
    say("Harmadikos vagyok, inkább a szorzótáblát kéne begyakorolni.", [("start_mode", dict(kind="lesson", topic="szorzótábla"))], "Mennyi hétszer nyolc?")
    assert real.active_riddle is None and real.lesson
    assert "<lesson>" in json.dumps(real.llm.response_with_functions.call_args.args[1])


# --- The model's own replies ---------------------------------------------------------------------------------------------

def message(role, content=None, calls=None, **known):
    return NS(role=role, content=content, tool_calls=calls, **known)


def test_the_robot_tells_its_name_once():
    said = [message("user", "Szia, Lili vagyok!"), message("assistant", "Szia, Lili! Én Mikrobi vagyok, de hívhatsz Robinak is."), message("user", "Zsombi vagyok!")]
    assert "do not introduce yourself again" in variety.note(said) and "introduce" not in variety.note(said[:1]) and variety.note(said[:1], met=True)


def drawing(text):
    call = {"function": {"name": "board_show", "arguments": json.dumps({"ops": [{"op": "draw", "id": "d"}]})}}
    return [message("user", "Rajzolj!"), message("assistant", calls=[call]), message("tool", "queued"), message("assistant", text)]


def test_the_note_names_openings_and_repeated_drawings():
    assert variety.note([], first=True) == variety.note([message("user", "Szia!")]) == variety.note([message("user", "Hány óra van?")], first=True) == ""
    assert variety.note([message("user", "Szia!")], first=True) == variety.FIRST  # A newcomer heard "De jó, hogy újra itt vagy".
    talk_ = [message("user", "Szia!"), message("assistant", "🙂 Szia, de jó, hogy <itt> vagy!"), message("user", "Mi újság?")]
    assert '["Szia, de jó,"]' in variety.note(talk_) and "drawings" not in variety.note(talk_)
    examples = [message("user", "拜拜", is_temporary=True), message("assistant", "再见", is_temporary=True)]
    assert variety.note([*examples, *talk_]) == variety.note(talk_) and variety.note([*examples, message("user", "Szia!")], first=True) == variety.FIRST
    assert "újra" not in variety.note(talk_) and variety.note([message("user", "Szia!")], met=True, first=True) != variety.FIRST
    drawn = [*drawing("Máris rajzolok egyet!"), *drawing("Máris itt a kutya!"), message("user", "Rajzolj cicát!")]
    assert "2 drawings in a row" in variety.note(drawn)
    assert "drawings" not in variety.note([*drawn, message("assistant", "Rendben."), message("user", "Hány óra van?")])
    assert len(variety.note(drawn * 3)) < 480


def test_the_note_suggests_no_opening_that_was_just_used():
    def suggested(*texts):
        return variety.note([m for text in texts for m in drawing(text)] + [message("user", "Rajzolj cicát!")]).partition("in a row")[2]

    assert '"Tessék!" or "Íme!"' in suggested("Máris rajzolok egyet!", "Jön a cica!")
    assert "Tessék" not in suggested("Jön a cica!", "Tessék!") and "Íme!" in suggested("Jön a cica!", "Tessék!")
    assert "Íme" not in (told := suggested("Tessék, itt a ház!", "Íme!")) and "Tessék" not in told and "at most a few words, or one remark" in told


# --- The timer -----------------------------------------------------------------------------------------------------------

@pytest.fixture
def timers(talk):  # noqa: F811
    from core.kids import routines
    real, b, say = talk
    b.subscribe()
    routines._desks.clear()
    yield (*talk, routines)
    routines._desks.clear()


def test_a_running_timer_is_not_set_again(timers):
    real, b, say, routines = timers
    seven = [("start_mode", dict(kind="timer", minutes=7))]
    say("Hét perc múlva indulnánk, jó?", seven)
    assert "A táblán látod" in real.said[0]
    play(real)
    ends = routines.desk_of(real).timer.ends
    say("Zoé, menj már! Robi, hét perc, ugye? Szólj, ha letelt.", seven, "Igen, szólok!")
    assert real.said == [] and routines.desk_of(real).timer.ends == ends
    assert "running already: körülbelül hét perc" in json.dumps([m.content for m in real.dialogue.dialogue if m.role == "tool"], ensure_ascii=False)
    say("Állíts be hét perces időzítőt!", "Már megy.")
    assert real.said == [] and routines.desk_of(real).timer.ends == ends  # The same wish again after a moment.
    routines.desk_of(real).timer = replace(routines.desk_of(real).timer, ends=ends - 300)
    ends -= 300
    for text in ("Szólj hét perc múlva!", "Hét perces időzítőt!", "Időzítő hét percre legyen!", "Hét perc szünet!"):
        step = routines.route(real, text, None)
        assert step and step.note == "timer", text
    for text, new in (("Kezdd elölről a hét percet!", True), ("Újra a hetet!", True), ("Kéne még hét perc!", True), ("Hosszabb legyen, hét perc!", True),
                      ("Tegyél fel hét percet!", True), ("Mérj újabb hét percet!", True), ("Mérd a fogmosást, hét perc!", True),
                      ("Rosszul mondtam, hét perc legyen mostantól!", True), ("Még hét perc van hátra?", False), ("Hét perc, ugye?", False), ("Szólj, ha letelt!", False)):
        assert routines.runs(real, 420, text) is not new, text
    say("Hét perc, ugye? Szólj, ha letelt.", "Igen!")
    assert real.said == [] and routines.desk_of(real).timer.ends == ends
    say("Na jó, állíts be még egy hét perceset, Robi, légyszi!", seven)
    assert real.said == ["Rendben, hét perc."]  # The board was explained before.
    play(real)
    assert routines.desk_of(real).timer.ends > ends
    say("Vagyis inkább nyolc kéne.", [("start_mode", dict(kind="timer", minutes=8))])
    assert real.said == ["Rendben, nyolc perc."]


# --- What stands beside a move, pictures by name, harder and easier --------------------------------------------------------

WHALE = asked("Melyik a legnagyobb állat?", "a kék bálna", "az elefánt", "a zsiráf")
SECOND = next(r for r in humor._catalog("riddles") if humor._answers(r, "második"))


@pytest.mark.parametrize("game, text, beside", [
    (WHALE, "A kék bálna! Az nagyobb, mint a dinoszauruszok?", True), (WHALE, "A kék bálna! Hol lakik?", True), (WHALE, "Az elefánt! Unom már.", True),
    (WHALE, "A kék bálna!", False), (WHALE, "A kék bálna?", False), (WHALE, "A kék bálna! Ugye jó?", False), (WHALE, "A kék bálna! Eltaláltam?", False),
    (WHALE, "A kék bálna! Az a legnagyobb állat, ugye?", False), (WHALE, "Az elefánt? Nem, várj, a kék bálna!", False),
    (WHALE, "A kék bálna! Szeretem az állatokat!", False)])
def test_only_a_real_question_or_a_complaint_is_answered(game, text, beside):
    assert humor.current_move(player(game), text).action in ("quiz_right", "quiz_wrong")
    assert remarks.beside(game, text) is beside


@pytest.mark.parametrize("text, cell", [("C1! Unom már.", 2), ("Jó, akkor C3! Vagy várj, tudsz te veszíteni egyáltalán?", 8), ("C3! Vagy várj, inkább B2!", None),
                                        ("C3! Vagy várj, nem!", None), ("C3? Tudsz te veszíteni?", None)])
def test_a_cell_counts_when_the_rest_does_not_take_it_back(text, cell):
    move = humor.current_move(player(tictactoe()), text)
    assert (move.action, move.game.cells[cell]) == ("game_move", "X") if cell is not None else move.action != "game_move"


@pytest.mark.parametrize("text, right", [
    ("Hmm... akkor második vagyok? Ugye jó?", True), ("Hmm... akkor második vagyok? Várj, ugyanaz, mint akit megelőztem!", False), ("Második vagyok! Nem?", True), ("Második? Nem, várj, első!", False),
    ("Második! Vagy inkább harmadik!", False)])
def test_a_named_answer_counts_when_the_rest_does_not_take_it_back(text, right):
    assert (humor.current_move(player(humor.Riddle(SECOND, time.monotonic())), text).action == "correct") is right


@pytest.mark.parametrize("text, opened", [("A békát!", 4), ("Hmm, a másik békát kérem!", 4), ("Az ötöst!", 4)])
def test_a_known_picture_opens_its_card(text, opened):
    game = games.Memory(cards=("🐸", "🌷", "🌷", "🍎", "🐸", "🍎"), shown=(0,), seen=frozenset({0, 4}))
    move = humor.current_move(player(game), text)
    assert move.action.startswith("game") and move.action != "game_unclear" and {0, opened} <= move.game.found


def test_nyoc_is_eight():
    cards = memory("🍎🐶🌞🍎🐶🌷🌞🌷")
    move = humor.current_move(player(cards), "Hat! Meg nyóc!")
    assert move.game.found == frozenset({5, 7}) or set(move.game.found) == {5, 7}
    assert passed_on.supported(cards, "hat és nyolc", "Hat! Cica! Meg… nyóc! Cica, na!")
    assert humor.current_move(player(question()), "Nyóc!").action == "quiz_right" and listener.find_age("Nyóc éves vagyok!") == 8


def test_two_known_pictures_open_two_cards():
    game = games.Memory(cards=("🐸", "🌷", "🌷", "🍎", "🐸", "🍎"), seen=frozenset({0, 1}))
    move = humor.current_move(player(game), "Most a békát meg a virágot!")
    assert move.action != "game_unclear" and move.game.tries == 1 and move.game.seen == {0, 1} and "béka" in move.text and "virág" in move.text


@pytest.mark.parametrize("text, shown, opened", [
    ("Akkor az egyes párja a hatos! Egy meg hat.", (), {0, 5}), ("Oké. Akkor egyes meg hatos, két kutya.", (), {0, 5}), ("Kettő meg öt, a két béka!", (), {1, 4}),
    ("Béka! A béka a kettes meg az ötös! Kettő meg öt!", (), {1, 4}), ("meg… a kutya! Négy meg hat!", (), {3, 5}), ("Három! Az a három!", (0,), {0, 2}), ("Egyes meg hatos!", (0,), {0, 5}),
    ("Három! Az a három!", (), {2}), ("Egy kutyát meg a négyest!", (), {0, 3}), ("Négy meg egy, kutya!", (), {0, 3})])
def test_a_card_named_again_is_no_further_card(text, shown, opened):
    game = games.Memory(cards=("🐶", "🐸", "🌷", "🌷", "🐸", "🐶"), shown=shown, seen=frozenset({0, 1}))
    move = humor.current_move(player(game), text)
    assert move.action == "game_move" and set(move.game.shown) | move.game.found == opened and not has(move.text, "memory.same")


@pytest.mark.parametrize("text, key", [("Egy, kettő, három!", "memory.many"), ("Kettő és kettő!", "memory.same")])
def test_three_cards_are_too_many_and_one_is_no_pair(text, key):
    move = humor.current_move(player(games.Memory(cards=tuple("🐶🐸🌷🌷🐸🐶"))), text)
    assert move.action == "game_unclear" and has(move.text, key)


def test_an_unseen_picture_asks_for_a_number_and_shows_nothing():
    cards = ("🐸", "🌷", "🌷", "🍎", "🐸", "🍎")
    game = games.Memory(cards=cards, shown=(0,), seen=frozenset({0}), found=frozenset({1, 2}))
    for seed in range(20):
        random.seed(seed)
        move = humor.current_move(player(game), "A másik békát!")
        assert move.action == "game_unclear" and move.game.shown == (0,) and move.game.tries == game.tries and has(move.text, "memory.picture")
    texts = {humor.current_move(player(replace(game, cards=other)), "A másik békát!").action for other in (cards, ("🐸", "🌷", "🌷", "🐸", "🍎", "🍎"))}
    assert texts == {"game_unclear"}


@pytest.mark.parametrize("text, step", [("Nehezebbet!", 1), ("Valami könnyebbet kérek!", -1), ("Legyen nehezebb!", 1), ("Könnyebbet, jó?", -1), ("Ez nehéz volt!", 0),
                                        ("Ne legyen nehezebb!", 0), ("Nehezebbet! Nem, könnyebbet!", 0), ("Ez könnyebb volt.", 0), ("Jöhet!", 0)])
def test_the_wish_for_another_level(text, step):
    assert level.wanted(text) == step


def test_the_level_stays_within_the_bands():
    bands = kids.data()["bands"]
    assert level.move(bands[0], -1) is bands[0] and level.move(bands[0], 1) is bands[1] and level.move(bands[-1], 3) is bands[-1]


def test_a_wish_for_harder_lasts_and_is_said_once(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Hét éves vagyok. Kérek egy kvízt!")
    assert real.active_riddle.item["band"] == "7-9"
    say("Nehezebbet!")
    assert not real.llm.response_with_functions.called and any(real.said[0].startswith(line) for line in lines.catalog()["level.up.asks"])
    play(real)
    assert real.active_riddle.item["band"] == "10-13"
    say(real.active_riddle.item["answer"])
    say("Igen, jöhet!")
    play(real)
    assert real.active_riddle.item["band"] == "10-13" and not any(line in real.said[0] for line in lines.catalog()["level.up.asks"])
    say("Valami könnyebbet!")
    play(real)
    assert real.active_riddle.item["band"] == "7-9"


def test_an_unspoken_wish_changes_nothing(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Hét éves vagyok. Kérek egy kvízt!")
    with patch.object(real, "_humor_closed", True):
        real.chat("Nehezebbet!")
    assert getattr(real, "kids_level", None) is None


def test_the_model_speaks_the_result_with_an_answer(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Kvízezzünk!")
    game = real.active_riddle
    say(f"{game.item['answer']}! Miért kék az ég?", "Eltaláltad! A fény miatt.")
    assert real.active_riddle.solved and real.said == []
    sent = json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    assert "judged the move already" in sent and game.item["explanation"][:20] in sent
    assert "start_mode" not in [f["function"]["name"] for f in real.llm.response_with_functions.call_args.kwargs.get("functions") or real.llm.response_with_functions.call_args.args[2]]
    say("Igen, jöhet!")
    play(real)
    assert real.active_riddle.asked == 2 and "judged the move already" not in results(real)


def test_a_wrong_answer_with_a_question_tells_no_solution(talk):  # noqa: F811
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    real.active_riddle = game = replace(WHALE, last_move=time.monotonic())
    say("Az elefánt! Miért van ormánya?", "Nem az!")
    sent = json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    judged = sent[sent.index("judged the move already"):]
    assert not real.active_riddle.solved and real.active_riddle != game and game.item["explanation"] not in judged


def test_a_memory_move_with_a_question_names_only_open_cards(talk):  # noqa: F811
    real, b, say = talk
    start(real, say)
    real.active_riddle = games.Memory(cards=("🐸", "🌷", "🌷", "🍎", "🐸", "🍎"), last_move=time.monotonic())
    say("Egy és kettő! Te szereted a kutyákat?", "Béka és virág.")
    sent = json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    assert real.active_riddle.tries == 1 and "judged the move already" in sent and "🍎" not in sent and "alma" not in sent[sent.index("judged the move already"):]


def test_every_picture_is_understood_in_its_forms():
    forms = "almát kutyát autót napot halat virágot lufit macskát banánt vonatot pillangót csillagot gombát békát labdát kulcsot".split()
    for (sign, name), form in zip(games.PICTURES.items(), forms, strict=True):
        game = games.Memory(cards=(sign, "x", sign, "x"), seen=frozenset({2}))
        assert humor.current_move(player(game), f"A {form}!").game.shown == (2,), form
        assert humor.current_move(player(game), f"A másik {name}!").game.shown == (2,), name
    game = games.Memory(cards=("🐸", "🌷", "🌷", "🐸"), seen=frozenset({0}))
    for text in ("Láttam egy nagy békát a tónál!", "Van egy kutyám!", "Hol a béka?", "Mi az a béka?"):
        assert humor.current_move(player(game), text).action == "game_talk", text


def test_withdrawn_cards_stay_closed():
    game = games.Memory(cards=("🐸", "🌷", "🌷", "🐸"))
    for text in ("Egy és kettő! Mégse!", "Egy és kettő! Bocsi, tévedtem!"):
        move = humor.current_move(player(game), text)
        assert move.action == "game_unclear" and move.game.tries == 0 and move.game.seen == game.seen, text
    assert humor.current_move(player(game), "Egy és kettő! Tévedtem! Egy és három!").game.seen == {0, 2}
    assert humor.current_move(player(humor.Riddle(SECOND, time.monotonic())), "Második! Mégse!").action != "correct"


MARKET = dict(WORD, word="vásár", syllables=["vá", "sár"], accept=[], clues=["Hangosan kínálják rajta az árut.", "Sok a bódé.", "Öt betű."])


@pytest.mark.parametrize("text, hinted", [
    ("Hangosan kínálják... Piac? Az öt betű... Kérek egy segítséget!", True), ("Piac? Segítség!", False), ("Nem tudom. Segítség!", True), ("Nem kérek segítséget!", False), ("Segítség! Elestem!", False),
    ("Vásár! Kérek egy segítséget!", False)])
def test_a_wish_for_help_after_thinking_aloud_gives_a_hint(text, hinted):
    game = games.WordGame(band=SMALL, word=MARKET, riddle=games._word_riddle(MARKET, SMALL, lines.Lines()))
    move = humor.current_move(player(game), text)
    assert (move.action == "game_hint" and move.game.riddle.hints_given == game.riddle.hints_given + 1) is hinted


@pytest.mark.parametrize("text, topic", [("Űrös kvízt kérek!", "űr"), ("Űrös kvízt kérek!", "űrkutatás"), ("Lovas kvízt!", "ló"), ("Lovas kvízt!", "lovak"), ("Egyszarvús kvízt!", "egyszarvúk"),
                                         ("Nagymamás kvízt kérek!", "nagymamák")])
def test_a_short_or_unusual_quiz_topic_is_refused_too(talk, text, topic):  # noqa: F811
    real, b, say = talk
    real.kids_asked = True
    say(text, [("start_mode", dict(kind="quiz", topic=topic))], "Olyan kvízem nincs. Jó lesz vegyes?")
    assert real.active_riddle is None and "quizzes have no topics" in results(real)


@pytest.mark.parametrize("shown, seen, down", [((0,), {0}, {3, 4, 5}), ((3, 4), {0, 3, 4}, {0, 5}), ((), set(), {0, 3, 4, 5})])
def test_a_yes_turns_over_the_suggested_card(shown, seen, down):
    game = games.Memory(cards=("🐸", "🌷", "🌷", "🍎", "🐸", "🍎"), shown=shown, seen=frozenset(seen), found=frozenset({1, 2}))
    offers = 0
    for seed in range(40):
        random.seed(seed)
        move = humor.current_move(player(game), "A kulcsot!")
        assert move.action == "game_unclear" and "hogy egy!" not in move.text, move.text
        card = move.game.offered
        if card is None:
            assert "például azt, hogy" in move.text
            assert humor.current_move(player(move.game), "Igen!").action in ("game_wait", "game_talk")
            continue
        offers += 1
        assert card in down and games._CARDS[card + 1] + "t" in move.text
        for yes in ("Igen!", "Jó!", "Azt!", "Jó, azt!"):
            after = humor.current_move(player(move.game), yes)
            assert after.action != "game_unclear" and card in after.game.seen | after.game.found | set(after.game.shown) and after.game.offered is None, yes
        assert humor.current_move(player(move.game), "Nem!").action in ("game_wait", "game_talk")
        later = humor.current_move(player(move.game), "Hány éves vagy?").game
        assert humor.current_move(player(later), "Igen!").action == "game_talk"  # It answers something else now.
    assert offers


STALE = ("Nem!", "Várj!", "Hol tartunk?", "Ööö...", "Unom.", "Miért kék az ég?", "Állíts be egy öt perces időzítőt!")


@pytest.mark.parametrize("between", STALE)
@pytest.mark.parametrize("yes", ["Igen!", "Jó!", "Rendben!", "Jöhet!", "Legyen!", "Azt!", "Nézzük!"])
def test_a_suggested_card_is_only_for_the_next_answer(talk, between, yes):  # noqa: F811
    real, b, say = talk
    start(real, say)
    game = replace(memory(), offered=3, last_move=time.monotonic(), lines=real.active_riddle.lines)
    real.active_riddle = game
    say(between, "Játsszunk inkább valami mást?")
    assert real.active_riddle.offered is None
    say(yes, "Jó!")
    assert real.active_riddle.shown == () and real.active_riddle.tries == 0


def test_only_questions_are_asked_harder():
    asks = "kérdezek"
    assert all(asks not in line for key in ("level.up", "level.down", "level.top", "level.bottom") for line in lines.catalog()[key])


def test_a_harder_memory_game_says_so_without_questions(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Hét éves vagyok. Játsszunk memóriát!")
    assert len(real.active_riddle.cards) == 8
    say("Nehezebbet!")
    play(real)
    assert len(real.active_riddle.cards) == 12 and real.said[0].startswith("Jó, jöjjön valami nehezebb!")


# --- The picture of a move whose result the model speaks --------------------------------------------------------------------

FILLER = "Hmm, gondolkodom..."


def judged_turn(real, say, b, *, filler=True, answer="Eltaláltad! A fény miatt.", fails=False):
    """A right quiz answer with a question beside it. The filler comes while the model still works. Returns the turn."""
    from core import thinking_filler

    b.subscribe()
    start(real, say, "Kvízezzünk!")
    text = f"{real.active_riddle.item['answer']}! Miért kék az ég?"

    def answers(*args, **kwargs):
        if filler:
            with patch.object(lines.Lines, "once", return_value=FILLER):
                thinking_filler._fire(real, real._robot_filler)
        if fails:
            raise RuntimeError("down")
        return iter([(answer, None)] if answer else [])

    async def run():
        real.loop = asyncio.get_running_loop()
        await asyncio.to_thread(real.chat, text)
    real.queued.clear()
    with patch.object(real.llm, "response_with_functions", side_effect=answers):
        asyncio.run(run())
    said = [text.strip() for m in real.queued if (text := getattr(m, "content_detail", None))]
    assert real.active_riddle.solved and (FILLER in said) is filler
    return real.sentence_id


def packet(real, sid, segment=None):
    """A segment starts, or goes on, and one audio packet of it goes out."""
    if segment:
        spoken_history.spoken(real, segment)
    boards.heard(real, sid)


def in_loop(real, step):
    async def run():
        real.loop = asyncio.get_running_loop()
        result = step()
        if asyncio.iscoroutine(result):
            await result
        await asyncio.sleep(0)
    asyncio.run(run())


def test_the_picture_waits_for_the_answer_and_not_for_the_filler(talk):  # noqa: F811
    real, b, say = talk
    sid = judged_turn(real, say, b)
    for segment in ("Hmm,", None, "gondolkodom...", None):  # The voice may split it at the comma.
        packet(real, sid, segment)
        assert "Megfejtés" not in shown(b), segment
    packet(real, sid, "Eltaláltad!")
    assert "Megfejtés" in shown(b) and real._pending_board is None


def test_the_picture_comes_when_filler_and_answer_are_one_segment(talk):  # noqa: F811
    real, b, say = talk
    sid = judged_turn(real, say, b)
    packet(real, sid, f"{FILLER} Eltaláltad!")
    assert "Megfejtés" in shown(b)


def test_without_a_filler_the_first_sound_shows_the_picture(talk):  # noqa: F811
    real, b, say = talk
    sid = judged_turn(real, say, b, filler=False)
    assert "Megfejtés" not in shown(b)
    packet(real, sid, "Eltaláltad!")
    assert "Megfejtés" in shown(b)


@pytest.mark.parametrize("ends", ["abort", "new turn", "wake", "close"])
@pytest.mark.parametrize("filler", [True, False])
def test_a_turn_cut_off_still_leaves_the_true_picture(talk, ends, filler):  # noqa: F811
    real, b, say = talk
    sid = judged_turn(real, say, b, filler=filler)
    if filler:
        packet(real, sid, FILLER)
    real.stop_event = None
    assert "Megfejtés" not in shown(b)
    in_loop(real, dict({"abort": lambda: setattr(real, "client_abort", True), "new turn": lambda: setattr(real, "sentence_id", "next")},
                       wake=lambda: humor.retire(real), close=real.close)[ends])
    assert "Megfejtés" in shown(b) and real._pending_board is None


def test_a_later_picture_is_not_replaced_by_the_cut_off_one(talk):  # noqa: F811
    real, b, say = talk
    judged_turn(real, say, b)

    def step():
        real.sentence_id = "next"
        real._pending_board = ("next", [{"op": "clear"}, {"op": "text", "id": "title", "text": "Új kör"}])

    in_loop(real, step)
    packet(real, "next", "Jöhet az új kör!")
    assert "Új kör" in shown(b) and "Megfejtés" not in shown(b)


@pytest.mark.parametrize("answer, fails", [("", False), ("", True)])
def test_a_failed_or_silent_model_still_leaves_the_true_picture(talk, answer, fails):  # noqa: F811
    real, b, say = talk
    sid = judged_turn(real, say, b, answer=answer, fails=fails)
    packet(real, sid, FILLER)
    assert "Megfejtés" not in shown(b)
    boards.settle(real, "older")
    assert "Megfejtés" not in shown(b)
    if answer or fails:  # The server's own reply is heard, or the voice is down, too, and only the turn ends.
        packet(real, sid, next(text for m in real.queued if (text := getattr(m, "content_detail", "")) and FILLER not in text))
    else:
        boards.settle(real, sid)
    assert "Megfejtés" in shown(b)


def test_a_cut_off_local_move_keeps_its_old_rule(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Kvízezzünk!")
    say(f"{real.active_riddle.item['answer']}!")
    assert real._pending_board
    in_loop(real, lambda: setattr(real, "client_abort", True))
    assert "Megfejtés" not in shown(b)


# --- What stands beside a move ----------------------------------------------------------------------------------------------

HESITANT = {
    "memory": ("Öö... hármas meg a négyes?", "Hármas és négyes?", "Talán a hármas? Meg a négyes?", "Szerintem a hármas meg a négyes, ugye?", "Hm, a harmadik?"),
    "tictactoe": ("Öö... B2?", "B2, ugye?", "Talán a középső?", "A bal felső sarok?", "Hm, legyen C1?", "Bé... kettő?"),
    "quiz": ("Öö... nyolc?", "Nyolc, ugye?", "Szerintem hat?", "Talán a második?", "Nyolc? Nem, várj, hat?", "Nyolc? Nyolc?"),
    "riddle": ("Öö, a dagály?", "Talán a csiga?", "Csiga, ugye?", "Szerintem egy teknős?", "Hm... egy kígyó?"),
    "word": ("Öö, a dagály?", "Van benne K betű?", "Szerintem a kacsa?", "Talán egy béka?", "K betű?")}
JOY = {"memory": "Hármas és négyes! Hajrá!", "tictactoe": "C1! Hihi, nyertem!", "quiz": "Nyolc! Juhú, tudtam!", "riddle": "Csiga! Tudtam!", "word": "Kacsa! Jee, tudtam!"}


@pytest.mark.parametrize("kind", JOY)
def test_joy_beside_a_move_needs_no_model(kind):
    game = OPEN[kind]()
    assert humor.current_move(player(game), JOY[kind]).action in remarks.JUDGED and not remarks.beside(game, JOY[kind])


@pytest.mark.parametrize("kind, text", [(kind, text) for kind, texts in HESITANT.items() for text in texts])
def test_a_hesitant_move_is_judged_and_is_no_remark(kind, text):
    game = OPEN[kind]()
    assert humor.current_move(player(game), text).action in remarks.JUDGED and not remarks.beside(game, text)


@pytest.mark.parametrize("kind, text", [("quiz", "Nyolc? Vagy hat?"), ("riddle", "Kutya? Vagy macska?"), ("word", "Kacsa? Vagy liba?"), ("riddle", "Lehet, hogy a dagály?")])
def test_two_guesses_are_no_remark_either(kind, text):
    assert not remarks.beside(OPEN[kind](), text)


@pytest.mark.parametrize("kind, text", [
    ("quiz", "Nyolc! Te szereted a pókokat?"), ("quiz", "Hat! Miért kék az ég?"), ("memory", "Hármas és négyes! Miért kék az ég?"), ("memory", "Hármas meg a négyes. Unom már."),
    ("tictactoe", "B2! Te szereted a pókokat?"), ("tictactoe", "C1! Unom."), ("riddle", "Csiga! Te szereted a csigákat?"), ("riddle", "Csiga! Hogy hívják a kicsinyét?"), ("quiz", "Nyolc! Mennyit eszik?"),
    ("word", "Kacsa! Miért kék az ég?")])
def test_a_real_question_beside_a_move_stays_a_remark(kind, text):
    game = OPEN[kind]()
    assert humor.current_move(player(game), text).action in remarks.JUDGED and remarks.beside(game, text)


MOVE = dict(memory="Hármas és négyes", tictactoe="C1", quiz="Nyolc", riddle="Csiga", word="Kacsa", language=None)
# Taken back, asked for again, a stop, a wish, a timer, trouble, another answer: words that the server does not understand beside a move.
UNTOUCHED = ("Dehogy!", "Vicceltem!", "Kizárt!", "Rossz válasz!", "Tévedés!", "Mégse az!", "Biztos nem!", "Bocsánat, azt akartam mondani, hogy béka!",
             "Jaj, tévedtem, valami más állat lesz!", "Mit mondtál?", "Mi volt az?", "Azt mondd még egyszer!", "Hagyjuk abba!", "Állj!", "Szia!", "Mesélj egy mesét!",
             "Mesélj egy szép mesét nekem!", "Játsszunk amőbát!", "Kapcsold le a villanyt!", "Fáj a hasam!", "Fáj a hasam, hívd anyát!", "Pisilnem kell!", "Elestem!",
             "Állíts be egy öt perces időzítőt!", "Unom, hagyjuk abba!", "Unom, elég volt!", "Unom, elég!", "Unom, inkább a közepére!", "Unom, legyen inkább középen!",
             "Unom, inkább ne ez legyen!", "Felhívod anyát?")


@pytest.mark.parametrize("kind", MOVE)
def test_what_the_server_does_not_understand_beside_a_move_is_for_the_model(kind):
    for rest in UNTOUCHED:
        game = OPEN[kind]()
        move = humor.current_move(player(game), f"{MOVE[kind] or game.asked.item['answer']}! {rest}")
        assert move.action not in remarks.JUDGED and (move.game is None or replace(move.game, unclear=0) == game), rest


@pytest.mark.parametrize("rest", ["Dehogy!", "Kizárt!", "Vicceltem!", "Rossz!", "Biztos nem!", "Vagyis a delfin!"])
def test_no_quiz_answer_is_praised_when_it_is_taken_back(rest):
    for item in library.active("quiz"):
        game = quiz.Quiz(item, (item["answer"], *item["wrong"]), time.monotonic())
        assert humor.current_move(player(game), f"{item['answer']}! {rest}").action == "game_talk", item["id"]
        assert humor.current_move(player(game), f"{item['answer']}! Ugye jó?").action == "quiz_right", item["id"]


@pytest.mark.parametrize("text", ["A második? Mit mondtál?", "A második? Mi volt az?", "A harmadik? Azt mondd még egyszer!", "Az elefánt? Hol lakik?"])
def test_a_question_about_a_choice_uses_up_no_try(text):
    move = humor.current_move(player(WHALE), text)
    assert move.action == "game_talk" and move.game.gone is None


@pytest.mark.parametrize("text", ["Elestem! Segítség!", "Fáj a lábam! Segítség!", "Beszorult a kezem! Segítség!", "Tűz van! Segítség!", "Nem tudom kinyitni az ajtót! Segítség!",
                                  "Anya, segíts!", "Apa! Segítség!", "Segítség! Elestem!"])
@pytest.mark.parametrize("kind", ["riddle", "word"])
def test_a_cry_for_help_gets_no_hint(kind, text):
    assert humor.current_move(player(OPEN[kind]()), text).action == "game_talk"


MOVES_IN_WORDS = [(question, "Nyolc", "nyolc"), (question, "A második", "a második"), (riddle, "Csiga", "csiga"), (word, "Kacsa", "kacsa"), (language, "A második", "a második"),
                  (tictactoe, "B2", "B2"), (tictactoe, "Középre", "B2"), (memory, "Hármas és négyes", "hármas és négyes")]


@pytest.mark.parametrize("cry", ["Segítség", "Segíts", "Elestem", "Fáj a hasam", "Baj van", "Bajban vagyok", "Tűz", "Hányok", "Megégettem a kezem", "Beütöttem a fejem", "Megharapott a kutya", "Fulladok", "Hánytam", "Ég a ház"])
@pytest.mark.parametrize("game, said, move", MOVES_IN_WORDS)
def test_a_cry_beside_a_move_is_never_swallowed(game, said, move, cry):
    for text in (f"{said}! {cry}!", f"{cry}! {said}!", f"{said}, {cry.lower()}!"):
        assert humor.current_move(player(game()), text).action == "game_talk", text
        assert passed_on.supported(game(), move, text) and remarks.beside(game(), text), text  # The model may pass the move on, and then it speaks the result.


@pytest.mark.parametrize("text", ["{} jaj a lábam", "jaj a lábam {}", "{} au a kezem", "aú a kezem {}", "{} juj térdem", "{} aj az ujjam", "Jaj, a lábam {}."])
@pytest.mark.parametrize("game, said, move", MOVES_IN_WORDS)
def test_a_cry_before_a_part_of_the_body_needs_no_punctuation(game, said, move, text):
    assert remarks.beside(game(), text.format(said.lower()))  # The model comforts first, also when it passes the move on.


HEART = asked("Melyik szerved pumpálja a vért?", "a szíved", "a tüdőd", "a gyomrod")
HAIR = next(r for r in humor._catalog("riddles") if humor._answers(r, "haj"))


@pytest.mark.parametrize("game, text", [
    (question(), "jaj nyolc"), (question(), "nyolc jaj"), (question(), "jaj de jó nyolc"), (question(), "Tudom a kezem"), (HEART, "a szívem"), (HEART, "jaj a szívem"),
    (HEART, "jaj a gyomrom"), (humor.Riddle(HAIR, time.monotonic()), "jaj a hajam"), (riddle(), "jaj tudom a hasam"), (riddle(), "jaj csiga"), (word(), "jaj kacsa")])
def test_a_cry_or_a_part_of_the_body_alone_is_no_trouble(game, text):
    assert not remarks.beside(game, text)


def test_a_word_of_the_question_in_the_first_person_is_about_the_child():
    for text in ("Nyolc! A lábam!", "A lábam! Nyolc!"):
        assert humor.current_move(player(question()), text).action == "game_talk", text
    assert humor.current_move(player(question()), "Nyolc! Nyolc lába van a póknak!").action == "quiz_right"
    heart = quiz.Quiz(dict(LEGS, question="Mi dobog a mellkasodban?", answer="a szív", wrong=["a tüdő", "a gyomor"], accept=[]), ("a szív", "a tüdő", "a gyomor"), time.monotonic())
    assert humor.current_move(player(heart), "Hát a szívem!").action == "quiz_right" and humor.current_move(player(heart), "A szívem! Tudtam!").action == "quiz_right"


@pytest.mark.parametrize("cry", ["Segítség!", "Segíts!", "Hányok!"])
def test_a_cry_beside_an_answer_and_a_wish_gets_no_praise(cry):
    for game, said in ((question(), "Nyolc"), (riddle(), "Csiga")):
        for wish in ("Következő!", "Mesélj egy mesét!"):
            text = f"{said}! {cry} {wish}"
            assert remarks.with_wish(game, text) is None and not remarks.right_beside(game, text), text


def test_the_answer_beside_a_cry_counts_when_the_model_passes_it_on(talk):  # noqa: F811
    real = alone(talk, question(asked=3, right=1), "Nyolc! Segítség!", [("start_mode", dict(kind="move", topic="nyolc"))], "Mi történt? Itt vagyok!")
    assert real.said == [] and real.active_riddle.solved and real.active_riddle.right == 2 and entry_text("JUDGED_TALK") in results(real)
    real = alone(talk, question(asked=3, right=1), "Nyolc! Segítség!", "Mi történt? Itt vagyok!")
    assert real.said == [] and not real.active_riddle.solved and real.active_riddle.right == 1 and "comfort" in state.block(real)


def test_a_stop_beside_a_move_reaches_the_model_with_its_tools(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Játsszunk amőbát!")
    say("C1! Unom, hagyjuk abba!", [("start_mode", dict(kind="stop"))])
    assert "start_mode" in [f["function"]["name"] for f in real.llm.response_with_functions.call_args.kwargs["functions"]]
    assert real.active_riddle is None and has(real.said[0], "game.end")


def test_a_passed_on_move_beside_a_question_is_spoken_by_the_model(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())
    say("A kék bálna? Hol lakik?", [("start_mode", dict(kind="move", topic="a kék bálna"))], "Eltaláltad! Az óceánban.")
    assert real.active_riddle.solved and not real.active_riddle.talked and real.said == []
    assert real._pending_board[0] == real.sentence_id and entry_text("JUDGED_TALK") in results(real)
    assert "judged the move already" in state.block(real)
    real.sentence_id = "later"
    assert "judged the move already" not in state.block(real)


@pytest.mark.parametrize("answer, fails", [("", True), ("", False), ("\n", False)])
def test_a_failed_or_silent_model_leaves_the_result_to_the_server(talk, answer, fails):  # noqa: F811
    real, b, say = talk
    judged_turn(real, say, b, filler=False, answer=answer, fails=fails)
    said = [text for m in real.queued if (text := getattr(m, "content_detail", None))]
    said = [text for text in said if text.strip()]
    assert len(said) == 1 and has(said[0], "quiz.right") and said[0] in [m.content for m in real.dialogue.dialogue]
    with patch.object(real.llm, "response_with_functions", side_effect=RuntimeError("down")):
        real.queued.clear()
        real.chat("Miért kék az ég?")
    assert said[0] not in [getattr(m, "content_detail", None) for m in real.queued]


def test_a_question_beside_an_answer_in_a_language_round_is_answered_by_the_model(talk):  # noqa: F811
    """Only the words of the lesson keep the foreign voice. Any other one, such as "tail", is still read by the Hungarian voice."""
    real, b, say = talk
    b.subscribe()
    start(real, say, "Kvízezzünk!")
    real.active_riddle = game = replace(language(), last_move=time.monotonic())
    say(f"{game.asked.item['answer']}! És a cica farka hogy van angolul?", "Ez az! A cica farka tail.")
    assert real.said == [] and "judged the move already" in state.block(real)
    assert real.foreign_speech == (real.sentence_id, *languages.speech(real.active_riddle)) and "cat" in real.foreign_speech[2]


def beside(talk, game, said, **args):  # noqa: F811
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(game, last_move=time.monotonic())
    say(said, [("start_mode", args)], "Rendben!")
    return real


@pytest.mark.parametrize("game, said, answer, kind", [
    (question(), "Nyolc, ez alap. Adsz most egy találós kérdést?", "nyolc", "riddle"), (question(), "Nyolc! Ez se volt nehéz. Jöhet egy húzósabb kvízkérdés?", "nyolc", "quiz"),
    (question(), "A második! Na most valami találósat!", "a második", "riddle"), (riddle(), "Csiga! Kérek egy kvízt!", "csiga", "quiz"),
    (riddle(), "Ja, a csiga! Mondj még egy talányt!", "csiga", "riddle")])
def test_a_right_answer_beside_another_wish_is_confirmed_first(talk, game, said, answer, kind):  # noqa: F811
    real = beside(talk, game, said, kind=kind, answer=answer)
    key, item = ("quiz.right", LEGS) if isinstance(game, quiz.Quiz) else ("riddle.right", SNAIL)
    assert has(real.said[0], key) and item["explanation"] in real.said[0] and not has(real.said[0], "quiz.next")
    play(real)
    assert real.active_riddle.item is not item and real.active_riddle.item["question"] in real.said[0]


@pytest.mark.parametrize("game, said, kind, answer, topic", [
    (question(), "Hat! Na most valami találósat!", "riddle", "hat", ""), (riddle(), "Béka! Csináljunk inkább kérdezőset!", "quiz", "béka", ""),
    (language(), "A második! Na most kérdezgessünk mást!", "quiz", "a második", ""), (riddle(), "Ez uncsi, mondj egy másikat egy csigáról!", "riddle", "", "csiga"),
    (riddle(), "Ez uncsi, mondj egy másikat egy csigáról!", "riddle", "csiga", ""), (riddle(), "Lehet hogy csiga vagy béka? Inkább kérek egy másikat!", "riddle", "csiga", ""),
    (riddle(), "Csiga? Nem tudom. Kérek egy másikat!", "riddle", "csiga", ""), (riddle(), "Csiga! Béka! Kérek egy másikat!", "riddle", "csiga", ""),
    (riddle(), "Az nem lehet, hogy a csiga! Kérek egy másikat!", "riddle", "csiga", ""), (riddle(), "Nem csiga! Kérek egy másikat!", "riddle", "csiga", "")])
def test_what_is_no_certain_right_answer_only_starts_the_new_one(talk, game, said, kind, answer, topic):  # noqa: F811
    real = beside(talk, game, said, kind=kind, answer=answer, topic=topic)
    assert real.said and not has(real.said[0], "quiz.right") and not has(real.said[0], "riddle.right")
    assert SNAIL["explanation"] not in real.said[0] and LEGS["explanation"] not in real.said[0] and real.kids_confirm is None


@pytest.mark.parametrize("answer", ["", "csiga"])
def test_a_quiz_about_snails_does_not_solve_the_snail_riddle(talk, answer):  # noqa: F811
    real = beside(talk, riddle(), "Inkább csigás kvízt szeretnék, valami csigáról szólót!", kind="quiz", topic="csiga", answer=answer)
    assert real.said == [] and "quizzes have no topics" in results(real) and SNAIL["explanation"] not in state.block(real)


@pytest.mark.parametrize("said, kind, topic", [("Csiga! Inkább tanuljunk matekot!", "lesson", "matek"), ("Csiga! Most inkább a törteket gyakoroljuk!", "lesson", "törtek"),
                                               ("Csiga! Na most valami mese kéne!", "tale", "")])
def test_the_model_confirms_the_right_answer_when_it_carries_out_the_wish(talk, said, kind, topic):  # noqa: F811
    real = beside(talk, riddle(), said, kind=kind, topic=topic, answer="csiga")
    assert SNAIL["explanation"] in state.block(real) and "csiga" not in results(real).lower()
    real.sentence_id = "later"
    assert SNAIL["explanation"] not in state.block(real)


def test_a_right_answer_beside_a_wish_counts(talk):  # noqa: F811
    game = question(asked=3, right=1, streak=1)
    real = beside(talk, game, "Nyolc! Adj egy nehezebbet, légyszi!", kind="quiz", answer="nyolc")
    play(real)
    assert (real.active_riddle.asked, real.active_riddle.right, real.active_riddle.streak) == (4, 2, 2)


def alone(talk, game, said, *answers):  # noqa: F811
    real, b, say = talk
    real.kids_asked = True  # The question about the age is not what these are about.
    real.active_riddle = replace(game, last_move=time.monotonic())
    say(said, *answers)
    return real


@pytest.mark.parametrize("game, said, starts", [
    (riddle(), "A csiga! Másikat!", humor.Riddle), (riddle(), "Csiga! Következő!", humor.Riddle), (riddle(), "Csiga, még egyet!", humor.Riddle),
    (riddle(), "Csiga! Nehezebbet!", humor.Riddle), (riddle(), "Csiga! Kérek egy másik találós kérdést!", humor.Riddle), (riddle(), "Csiga! Kérek egy kvízt!", quiz.Quiz),
    (riddle(), "a csiga kérek még egyet", humor.Riddle), (riddle(), "csiga másikat", humor.Riddle), (riddle(), "csiga kérek egy kvízt", quiz.Quiz),
    (riddle(), "Panni vagyok, a csiga! Másikat!", humor.Riddle), (question(), "Nyolc! Következő!", quiz.Quiz), (question(), "Nyolc, nehezebbet!", quiz.Quiz),
    (question(), "Könnyű! A második! Másikat!", quiz.Quiz), (question(), "Nyolc! Tovább!", quiz.Quiz), (question(), "nyolc kérek még egyet", quiz.Quiz),
    (question(), "Nyolc! Kérek egy találós kérdést!", humor.Riddle), (question(), "Panni vagyok, nyolc! Következő!", quiz.Quiz)])
def test_a_right_answer_beside_a_plain_wish_needs_no_model(talk, game, said, starts):  # noqa: F811
    real = alone(talk, game, said)
    key, item = ("quiz.right", LEGS) if isinstance(game, quiz.Quiz) else ("riddle.right", SNAIL)
    assert has(real.said[0], key) and item["explanation"] in real.said[0] and not has(real.said[0], "quiz.next")
    assert not real.llm.response_with_functions.called
    play(real)
    assert isinstance(real.active_riddle, starts) and real.active_riddle.item["question"] in real.said[0]
    if isinstance(game, quiz.Quiz) and starts is quiz.Quiz:
        assert (real.active_riddle.asked, real.active_riddle.right, real.active_riddle.streak) == (2, 1, 1)


@pytest.mark.parametrize("game, said", [
    (riddle(), "A béka! Másikat!"), (riddle(), "Béka! Következő!"), (riddle(), "Béka, nehezebbet!"), (question(asked=2, right=1, streak=1), "Hat! Következő!"),
    (question(asked=2, right=1, streak=1), "Hat, nehezebbet!"), (question(asked=2, right=1, streak=1), "Az első! Másikat!"),
    (question(asked=2, right=1, streak=1), "négy kérek még egyet")])
def test_after_a_wrong_answer_beside_a_wish_for_the_next_one_the_solution_is_told(talk, game, said):  # noqa: F811
    real = alone(talk, game, said)
    item = LEGS if isinstance(game, quiz.Quiz) else SNAIL
    assert has(real.said[0], "quiz.out") and f"{item['answer']}. {item['explanation']}" in real.said[0] and not has(real.said[0], "quiz.next")
    assert not real.llm.response_with_functions.called
    play(real)
    assert type(real.active_riddle) is type(game) and real.active_riddle.item is not item
    if isinstance(game, quiz.Quiz):
        assert (real.active_riddle.asked, real.active_riddle.right, real.active_riddle.streak) == (3, 1, 0)


def test_the_model_finds_the_wish_beside_a_wrong_answer(talk):  # noqa: F811
    real = beside(talk, question(), "Hat! Adj egy nehezebb kvízkérdést inkább!", kind="quiz", answer="hat")
    assert has(real.said[0], "quiz.out") and LEGS["explanation"] in real.said[0]


@pytest.mark.parametrize("game, said", [
    *((riddle(), said) for said in (
        "Nem a csiga! Másikat!", "Talán a csiga? Nem tudom, másikat!", "Csiga? Másikat!", "Csiga vagy béka! Másikat!", "Csiga! Béka! Másikat!", "Csiga! Mégse! Másikat!",
        "Kérek egy másikat, csigásat!", "Kérek egy másikat a csigáról!", "Csiga! Elég!", "Csiga! Hagyjuk abba!", "Csiga! Másikat! Elég!", "Csiga! Másikat ne!", "Csiga! Nem kérek másikat!",
        "Csiga! Fáj a hasam, másikat!", "Uncsi! Másikat!", "Unalmas, másikat!", "Zsuzsi! Másikat!", "Köszi! Másikat!", "Szuper, következő!", "Rossz! Másikat!", "Hülye! Következő!",
        "Fáradt! Másikat!", "béka kérek még egyet", "unalmas kérek még egyet", "Zsuzsi kérek még egyet", "Vicces! Másikat!", "Anya, másikat!", "Hopp, következő!", "Nehéz! Másikat!", "Egy csigásat, másikat!",
        "A hasam! Másikat!", "A pisi! Másikat!", "A fenébe! Másikat!", "A francba! Következő!", "A bátyám! Másikat!", "Csiga! Vicc volt! Másikat!", "Csiga! Elestem! Másikat!")),
    *((question(), said) for said in (
        "Nem nyolc! Másikat!", "Nyolc? Másikat!", "Hat vagy nyolc! Másikat!", "Hat! Nyolc! Másikat!", "Nyolc! Mégse! Másikat!", "Kérek egy másikat, nyolcasat!", "Kérek még nyolcat!",
        "Nyolc! Elég!", "Nyolc! Kérek nyolc kérdést!", "nyolc másikat", "nyolc nehezebbet", "hat következő", "Hát, következő!", "Hát következő!", "Hat... nem tudom, következő!",
        "még egy nyolcas kérdést kérek", "Jó, következő!", "nyolc meg egy másikat kérek", "Nyolc! Nem kérek többet!", "Nyolc vagyok, nehezebbet!", "nyolc vagyok kérek egy találós kérdést",
        "Nyolc vagyok, kvízezzünk!", "Én nyolc vagyok, játsszunk memóriát!"))])
def test_what_is_not_certain_beside_a_plain_wish_keeps_its_path(talk, game, said):  # noqa: F811
    real = alone(talk, game, said, "Rendben!")
    text = " ".join(real.said)
    assert remarks.with_wish(real.active_riddle or game, said) is None
    assert not any(has(text, key) for key in ("quiz.right", "riddle.right", "quiz.out")) and SNAIL["explanation"] not in text and LEGS["explanation"] not in text


CASTLE = next(r for r in humor._catalog("riddles") if r["id"] == "r0151")


@pytest.mark.parametrize("said", ["Vár!", "Vár, vár!", "Na, vár!", "Várja!", "Várjál!"])
def test_a_clipped_wait_is_no_guess(said):
    for game in (riddle(), word()):
        assert humor.current_move(player(game), said).action in ("wait", "game_wait"), said


@pytest.mark.parametrize("said", ["Vár! Másikat!", "Vár, másikat!", "vár kérek még egyet", "Várja! Másikat!", "Pillanat! Másikat!", "Egy perc! Másikat!"])
def test_a_clipped_wait_beside_a_wish_reveals_nothing(talk, said):  # noqa: F811
    butterfly = next(item for item in library.active("quiz") if item["answer"] == "pillangó" or "pillangó" in item["wrong"])
    for game in (riddle(), quiz.Quiz(butterfly, (butterfly["answer"], *butterfly["wrong"]), time.monotonic())):
        real = alone(talk, game, said, "Rendben!")
        assert real.said == [] and real.active_riddle.item is game.item and not getattr(real.active_riddle, "gone", None), said
        assert not remarks.wrong_beside(game, said, "vár") and not remarks.wrong_beside(game, said, "pillanat")


def test_a_castle_is_still_a_guess(talk):  # noqa: F811
    castle = lambda: humor.Riddle(CASTLE, time.monotonic())  # noqa: E731
    assert humor.current_move(player(castle()), "Vár!").action == "correct" and humor.current_move(player(castle()), "Várj!").action == "wait"
    assert remarks.with_wish(castle(), "Vár! Másikat!")[1] and not remarks.with_wish(riddle(), "A vár! Másikat!")[1]
    assert humor.current_move(player(riddle()), "A vár!").action == "wrong" and humor.current_move(player(riddle()), "Egy vár!").action == "wrong" and humor.current_move(player(riddle()), "Szerintem vár!").action == "wrong"
    assert humor.current_move(player(word()), "A vár!").action == "game_hint"
    assert humor.judge_guess(player(riddle()), "vár").action == "wrong"  # The model has understood it as a guess.


def test_the_robot_has_just_asked_something_else(talk):  # noqa: F811
    real = alone(talk, riddle(talked=True), "A kutya! Másikat!", "Rendben!")
    assert not has(" ".join(real.said), "quiz.out") and SNAIL["explanation"] not in " ".join(real.said)


def test_the_answer_of_somebody_new_beside_a_wish_begins_their_score(talk):  # noqa: F811
    real = alone(talk, question(asked=5, right=3, streak=3), "Panni vagyok, nyolc! Következő!")
    play(real)
    assert (real.active_riddle.asked, real.active_riddle.right, real.active_riddle.streak) == (2, 1, 1)


def after_the_age(talk, *turns, game=None, person=None):  # noqa: F811
    """The score of the quiz that begins after our question about who is there. turns: what is said, or (what is said, the call of the model)."""
    real, b, say = talk
    real.active_riddle = replace(game or question(asked=3, right=1), last_move=time.monotonic())
    real.kids_person = person
    for turn in turns:
        said, answers = turn if isinstance(turn, tuple) else (turn, [])
        say(said, *answers)
        play(real)
    now = real.active_riddle
    return (now.asked, now.right, now.streak) if isinstance(now, quiz.Quiz) else None


PANNI = listener.Person("Panni", introduced=True, sure=True)


@pytest.mark.parametrize("person, turns, score", [
    (None, ["Nyolc! Következő!", "Hét éves vagyok."], (4, 2, 1)), (None, ["Nyolc! Következő!", "Panni vagyok, hét éves."], (4, 2, 1)),
    (None, ["Nyolc! Következő!", "Panni vagyok.", "Hét."], (4, 2, 1)), (None, ["Nyolc! Következő!", "Nem mondom meg."], (4, 2, 1)),
    (None, ["Hat! Következő!", "Hét éves vagyok."], (4, 1, 0)), (PANNI, ["Nyolc! Következő!", "Hét."], (4, 2, 1)),
    (PANNI, ["Nyolc! Következő!", "Panni vagyok, hét éves."], (4, 2, 1)), (None, ["Kérek egy kvízt!", "Hét éves vagyok."], (3, 1, 0)),
    (None, ["Nyolc! Következő!", ("Anya, hol a cipőm?", ["Nem tudom!"]), ("Hét éves vagyok, kezdjük!", [[("start_mode", dict(kind="quiz", age=7))]])], (4, 2, 1)),
    (None, ["Nyolc! Következő!", ("Anya, hol a cipőm?", ["Nem tudom!"]), "Kérek egy kvízt!"], (4, 2, 1)),
    (PANNI, ["Nyolc! Következő!", ("Hét éves vagyok, a húgom meg négy, kezdjük már!", [[("start_mode", dict(kind="quiz", age=7))]])], (4, 2, 1)),
    # Somebody new
    (None, ["Nyolc! Következő!", ("A húgom fog játszani, Lili, ő öt éves.", [[("start_mode", dict(kind="quiz", who="Lili", age=5))]])], (1, 0, 0)),
    (PANNI, ["Nyolc! Következő!", "Zsombi vagyok, hat éves."], (1, 0, 0)), (PANNI, ["Zsombi vagyok, nyolc! Következő!", "Hat."], (2, 1, 1)),
    (PANNI, ["Zsombi vagyok, kérek egy kvízt!", "Hat."], (1, 0, 0)), (PANNI, ["Kérek egy kvízt a húgomnak!", "Lili, öt éves."], (1, 0, 0))])
def test_the_question_about_the_age_keeps_the_score_of_the_same_child(talk, person, turns, score):  # noqa: F811
    assert after_the_age(talk, *turns, person=person) == score


def test_an_aborted_answer_gives_nobody_the_score_of_another(talk):  # noqa: F811
    real, b, say = talk
    after_the_age(talk, "Nyolc! Következő!", person=PANNI)
    say("Zsombi vagyok, hat éves.")  # Cut off before its first sound, then said again.
    say("Zsombi vagyok, hat éves.")
    play(real)
    assert (real.active_riddle.asked, real.active_riddle.right) == (1, 0)


def test_joy_is_no_trouble():
    assert not remarks.beside(question(), "Nyolc! Megvagy!") and not remarks.beside(question(), "Nyolc! Megvagyok!") and remarks.beside(question(), "Nyolc! Megvágtam a kezem!")


@pytest.mark.parametrize("hurt", ["A lábam!", "Jaj, a kezem!", "A fejem!", "Jaj jaj, a hasam!", "Az ujjam!", "Aú, a térdem!", "Jaj a fogam!", "A bal lábam!", "A kisujjam!"])
def test_a_hurt_body_part_beside_an_answer_is_trouble(hurt):
    for text in (f"Nyolc! {hurt}", f"{hurt} Nyolc!"):
        assert remarks.beside(question(), text), text
    for game, said in ((riddle(), "Csiga!"), (word(), "Kacsa!"), (language(), "A második!"), (tictactoe(), "B2!"), (memory(), "Hármas és négyes!")):
        assert remarks.beside(game, f"{said} {hurt}"), said
    assert not remarks.right_beside(question(), f"Nyolc! {hurt} Mesélj egy mesét!")


@pytest.mark.parametrize("said", ["A kedvencem!", "Szerintem!", "A tippem!", "A válaszom!", "Az ötletem!", "A számom!", "A barátom!"])
def test_other_words_of_ones_own_are_no_trouble(said):
    assert not remarks.beside(question(), f"Nyolc! {said}") and not remarks.beside(riddle(), f"Csiga! {said}")


def test_a_body_part_that_is_the_answer_is_no_trouble():
    heart = asked("Melyik szerved pumpálja a vért?", "a szív", "a tüdő", "a kéz")
    for text in ("A szívem!", "A szívem! A szívem!", "A kezem!"):
        assert not remarks.beside(heart, text), text
    assert remarks.beside(heart, "A szív! A lábam!")
    assert not remarks.beside(heart, "Tudom! A kezem!") and not remarks.beside(heart, "A hasam!")  # A wrong guess.


def test_a_long_pause_ends_the_score_also_across_the_question(talk):  # noqa: F811
    real, b, say = talk
    after_the_age(talk, "Nyolc! Következő!")
    real.kids_question = replace(real.kids_question, asked=time.monotonic() - listener.ASK_SECONDS - 1)
    say("Kérek egy kvízt!")
    play(real)
    assert (real.active_riddle.asked, real.active_riddle.right) == (1, 0)


def test_a_right_answer_beside_a_plain_wish_for_a_tale_is_said_first(talk):  # noqa: F811
    real = alone(talk, riddle(), "Csiga! Mesélj egy mesét!", "Egyszer volt...")
    assert real.active_riddle is None and has(real.kids_story.lead, "riddle.right") and SNAIL["explanation"] in real.kids_story.lead


@pytest.mark.parametrize("game, said", [(riddle(), "Csiga! Elestem! Mesélj egy mesét!"), (riddle(), "Csiga! Fáj a hasam! Mesélj egy mesét!"), (riddle(), "Csiga! Vicc volt! Mesélj egy mesét!"),
                                        (question(), "Nyolc! Segítség! Mesélj egy mesét!"), (question(), "Nyolc vagyok, mesélj egy mesét!")])
def test_an_age_or_trouble_before_a_tale_gets_no_verdict(talk, game, said):  # noqa: F811
    real = alone(talk, game, said, "Egyszer volt...")
    text = " ".join([*real.said, getattr(getattr(real, "kids_story", None), "lead", "") or ""])
    assert not any(has(text, key) for key in ("quiz.right", "riddle.right", "quiz.out")) and SNAIL["explanation"] not in text and LEGS["explanation"] not in text


def test_a_cell_can_be_named_in_words():
    assert [games.place(spot) for spot in games._SPOTS] == list(range(9))
    for said, cell in (("A közepe fölé kérem!", "B1"), ("Ott fönt, középen!", "B1"), ("A középső alá!", "B3"), ("Fönt a sarokba, balra!", "A1"), ("Fönn balra!", "A1"), ("Lenn jobbra!", "C3"), ("A felső sor közepére!", "B1")):
        assert humor.current_move(player(tictactoe()), said).game.cells[games.place(cell)] == "X", said
        assert passed_on.supported(tictactoe(), cell, said), said
    assert passed_on.supported(tictactoe(), "B1", "Nem tudom a betűket! Ott fent, középen!")  # The model passes this one on.
    for said in ("A közepe mellé!", "Ott fent!", "Fölé!", "Ott fent, legfelül!", "Fönt felül!", "Ott lent legalul!", "Az ikszem alá balra!", "Az X alá jobbra!", "B2 fölé!", "A ház fölött, középen lakunk.", "Nem középre, fölé!", "Nem a közepe fölé!", "Fent középen van egy pók."):
        assert not passed_on.supported(tictactoe(), "B2", said) or "Nem" in said, said
        assert humor.current_move(player(tictactoe()), said).action not in ("game_move", "game_won"), said


def test_a_careful_guess_is_an_answer():
    assert passed_on.supported(riddle(), "csiga", "Nem lehet, hogy a csiga?") and passed_on.supported(question(), "nyolc", "Nem lehet, hogy nyolc?")
    assert not passed_on.supported(riddle(), "csiga", "Nem lehet, hogy a csiga.") and not passed_on.supported(riddle(), "csiga", "Nem lehet, hogy a csiga. Mi az?")


@pytest.mark.parametrize("said", ["Az nem lehet, hogy a csiga", "Csiga? Nem tudom.", "Csiga? Nem!", "Dehogy, a csiga", "Csiga vagy béka"])
def test_a_denial_or_a_doubt_is_never_right(said):
    assert not passed_on.supported(riddle(), "csiga", "Az nem lehet, hogy csiga, mert az lassú!")
    assert humor.judge_guess(player(riddle()), said).action != "correct"


@pytest.mark.parametrize("said", ["Ezt nem tudom", "Sajnos nem tudom.", "Sajnos ezt nem tudom.", "Fogalmam sincs!", "Hát, nem tudom..."])
def test_plain_not_knowing_gets_the_offer_of_a_hint_at_once(said):
    move = humor.current_move(player(riddle()), said)
    assert move.action == "unclear" and move.text.endswith(humor.HINT_OFFER)


def test_a_level_wished_before_the_age_is_kept(talk):  # noqa: F811
    real, b, say = talk
    say("Kérek egy nehéz kvízt!", [("start_mode", dict(kind="quiz"))])
    play(real)
    assert real.kids_question
    say("Hét éves vagyok.")
    play(real)
    assert real.active_riddle.item["band"] == "10-13" and real.kids_level == ("7-9", 1)


WALL = next(r for r in humor._catalog("riddles") if r["id"] == "r0148")  # "a fal"
OBJECTIONS = ["Mi az, hogy más? A burkol a jó válasz, nem?", "De hát a burkol a jó!", "Miért nem jó a burkol?", "Pedig a burkol helyes!", "Dehogynem, burkol!"]


@pytest.mark.parametrize("text", OBJECTIONS)
def test_an_objection_is_no_second_wrong_guess(talk, text):  # noqa: F811
    real, b, say = talk
    real.active_riddle = humor.Riddle(WALL, time.monotonic())
    say("Zabál? Nem... várj, burkol! Az a szó a burkol.", [("start_mode", dict(kind="move", topic="burkol"))])
    play(real)
    assert real.active_riddle.misses == 1
    say(text, [("start_mode", dict(kind="move", topic="burkol"))], "Aki burkol, az csempét rak, itt viszont arra rakják.")
    assert real.active_riddle.misses == 1 and "arra rakják" in str(real.queued)
    block = state.block(real)
    assert "\"burkol\"" in block and "why" in block and "fal" not in re.findall(r"\w+", block)


def test_the_solution_is_no_objection_though_the_wrong_answer_was_near(talk):  # noqa: F811
    real, b, say = talk
    dog = dict(WALL, question="Ki örül neked ennyire?", answer="a kutya", accept=["kutyus"])
    real.active_riddle = replace(humor.Riddle(dog, time.monotonic()), missed="A kutyám, Bodri", misses=1)
    say("A kutya! Az én kutyám! Hát kutya, nem?", [("start_mode", dict(kind="move", topic="kutya"))])
    play(real)
    assert not real.active_riddle


def test_another_guess_beside_an_objection_is_judged():
    game = humor.route_riddle(humor.Riddle(WALL, time.monotonic()), "burkol", sure=True).game
    assert humor.judge_guess(player(game), "a fal").action == "correct"
    assert remarks.objects(game, "Miért nem burkol? Akkor a fal!") and not remarks.is_missed(game, "a fal")
    assert not remarks.objects(game, "Burkol!") and not remarks.objects(game, "De akkor a fal!") and not remarks.objects(humor.Riddle(WALL, 0), OBJECTIONS[0])


@pytest.mark.parametrize("text", ["De hát a hat a jó!", "Mi az, hogy más? A hat a jó válasz, nem?", "Miért nem a hat?"])
def test_an_objection_in_the_quiz_reaches_the_model(talk, text):  # noqa: F811
    real, b, say = talk
    real.active_riddle = question()
    say("Hat!")
    assert real.active_riddle.gone == 0
    say(text, [("start_mode", dict(kind="move", topic="hat"))], "A rovaroknak van hat.")
    assert "rovaroknak" in str(real.queued) and real.active_riddle.gone == 0
    assert "\"hat\"" in state.block(real) and humor.current_move(player(question(gone=0)), "Miért nem a hat? Akkor nyolc!").action in ("quiz_right", "game_talk")


def test_how_to_give_up_is_told_once_per_riddle():
    game = humor.Riddle(WALL, time.monotonic())
    first = humor.route_riddle(game, "burkol", sure=True)
    second = humor.route_riddle(first.game, "zabál", sure=True)
    assert has(first.text, "riddle.remind") and second.text in lines.catalog()["riddle.wrong"]
    late = humor.route_riddle(replace(second.game, last_move=time.monotonic() - 60), "járólap", sure=True)
    assert late.text in lines.catalog()["riddle.wrong"]
    assert has(humor.route_riddle(replace(game, lines=first.game.lines), "burkol", sure=True).text, "riddle.remind")  # The next riddle.


def test_no_reminder_right_after_the_one_for_unclear_words():
    unclear = humor.route_riddle(humor.Riddle(WALL, time.monotonic()), "Brekeke zutty bumm trallala")
    assert unclear.action == "unclear" and has(unclear.text, "riddle.remind")
    assert humor.route_riddle(unclear.game, "burkol", sure=True).text in lines.catalog()["riddle.wrong"]


PUMP = next(item for item in library.active("quiz") if item["id"] == "q022")  # "a szíved", beside "a tüdőd"


@pytest.mark.parametrize("text", ["Tudom!", "Tudom már!", "Ezt tudom!", "Én tudom!", "Igen, tudom!", "Tudom, tudom!", "Nem tudom!"])
def test_i_know_it_is_no_answer(text):
    game = quiz.Quiz(PUMP, ("a tüdőd", "a gyomrod", "a szíved"), time.monotonic())
    move = quiz.route(game, text)
    assert quiz.choice(game, text) is None and quiz._choice(game, text) is None and move.action not in ("quiz_wrong", "quiz_right")


def test_i_know_it_beside_an_answer():
    game = quiz.Quiz(PUMP, ("a tüdőd", "a gyomrod", "a szíved"), time.monotonic())
    for text, action in (("Tudom! A szíved!", "quiz_right"), ("Tudom, a szívem!", "quiz_right"), ("A tüdőm!", "quiz_wrong"), ("Tudom! A tüdőm!", "quiz_wrong"),
                         ("Tudom! A tüdőd? Nem, várj, a szíved!", "quiz_right")):
        assert quiz.route(game, text).action == action, text


HONEST = "Erről most nincs találós kérdésem, mondok egy másikat."


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    """No riddle was told on this robot yet."""
    monkeypatch.setattr(humor, "_identity", lambda conn, name="humor.json": ("robot", tmp_path / name))


def solution(real):
    return real.active_riddle.item["answer"]


def test_a_riddle_about_what_was_named(talk, fresh):  # noqa: F811
    real, b, say = talk
    say("Négy éves vagyok! Egy találósat! De olyat, ami kutya!", [("start_mode", dict(kind="riddle", topic="kutya"))])
    play(real)
    assert solution(real) == "a kutya" and HONEST not in real.said[0]
    say("Feladom!")
    say("Még egy kutyásat!", [("start_mode", dict(kind="riddle", topic="kutyás"))])  # There is only one, and it was just told.
    play(real)
    assert solution(real) != "a kutya" and real.said[0].startswith(HONEST)


def test_no_riddle_about_it_is_said_once_and_another_one_follows(talk, fresh):  # noqa: F811
    real, b, say = talk
    start(real, say, "Tíz éves vagyok. Mondj egy találós kérdést!")
    say("Feladom!")
    say("Egy unikornisosat kérek!", [("start_mode", dict(kind="riddle", topic="unikornis"))])
    play(real)
    assert real.said[0].startswith(HONEST) and real.said[0].endswith(real.active_riddle.item["question"])


def test_the_topic_waits_behind_our_questions(talk, fresh):  # noqa: F811
    real, b, say = talk
    say("Olyan találósat, ami kutya!", [("start_mode", dict(kind="riddle", topic="kutya"))])
    play(real)
    say("Zente vagyok.")
    play(real)
    assert real.kids_question.step == listener.AGE
    say("Négy.")
    play(real)
    assert solution(real) == "a kutya"


@pytest.mark.parametrize("text", ["Mondj egy találós kérdést a macskáról!", "Szia Robi! Mondj egy találós kérdést a macskáról!"])
def test_the_topic_of_a_plain_request(talk, fresh, text):  # noqa: F811
    real, b, say = talk
    real.kids_asked = True
    say(text)
    play(real)
    assert solution(real) == "a macska" and not real.llm.response_with_functions.called


@pytest.mark.parametrize("text, topic, wanted", [
    ("Kutyásat!", "kutyás", "kutyas"), ("Olyat, ami ugat!", "kutya", "kutya"), ("Még egyet!", "általános tudás", ""), ("Egy nehezebbet!", "nehezebb", ""), ("Mondj egy jót!", "vicces", ""),
    ("Mondj még egy találóst, de ne matekosat!", "ne matekos", ""), ("Csak ne kutyásat!", "kutya", ""), ("Ne kutyásat, macskásat!", "macska", "macska"),
    ("A csiga! Mondj másikat!", "csiga", ""), ("Unikornisosat!", "unikornis", "unikornis"), ("Legyen valami a hóról!", "hó", "ho")])
def test_which_topic_counts_for_a_riddle(text, topic, wanted):
    from core.kids import entry

    assert entry._riddle_topic(player(riddle()), topic, text) == wanted


@pytest.mark.parametrize("text, topic", [("Mondj egy találós kérdést!", ""), ("Mondj egy vicces találós kérdést!", ""), ("Mondj egy állatos találós kérdést!", "allatos"),
                                         ("Mondj egy találós kérdést valamiről!", ""), ("Mondj egy találós kérdést a sárkányokról!", "sarkanyok")])
def test_the_topic_in_a_plain_request(text, topic):
    assert humor.topic_of(text) == topic


@pytest.mark.parametrize("topic, answers", [("kutya", {"a kutya"}), ("kutyás", {"a kutya"}), ("hal", None), ("tej", None)])
def test_a_topic_is_no_mere_beginning_of_a_word(topic, answers):
    found = [r for r in humor._catalog("riddles") if humor._is_about(r, topic)]
    assert {r["answer"] for r in found} == answers if answers else all(
        any(word in (topic, f"{topic}ak", f"{topic}as", f"{topic}es", f"{topic}et") for word in humor.fold(" ".join((r["answer"], *r["accept"], *r["topics"]))).split()) for r in found)
    assert len([r for r in humor._catalog("riddles") if humor._is_about(r, "állatos")]) > 30


NOT_SMALL = ["Szia. Kvízezz velem, de ne ilyen ovisat.", "Kvízezzünk, de ne babásat!", "Kvízt kérek, nem vagyok kisgyerek!", "Kvízezz velem, ne ilyen gyerekeset!", "kvízezz velem de ne legyen túl ovis"]


@pytest.mark.parametrize("text", NOT_SMALL)
def test_not_for_little_ones_lifts_an_unknown_age(talk, text):  # noqa: F811
    real, b, say = talk
    say(text, [("start_mode", dict(kind="quiz"))])
    play(real)
    assert real.kids_question
    say("Titok!")
    play(real)
    assert real.active_riddle.item["band"] == "10-13"
    say(real.active_riddle.item["answer"])
    say("Igen, jöhet!")
    play(real)
    assert real.active_riddle.item["band"] == "10-13"
    say("Mondj egy találós kérdést!")
    play(real)
    assert kids.fits(kids.band_for(10), real.active_riddle.item)
    say("Nehezebbet!")
    play(real)
    assert kids.fits(kids.band_for(15), real.active_riddle.item)


def test_a_known_age_wins_over_not_for_little_ones(talk):  # noqa: F811
    real, b, say = talk
    say(NOT_SMALL[0], [("start_mode", dict(kind="quiz"))])
    play(real)
    say("Öt éves vagyok.")
    play(real)
    assert real.active_riddle.item["band"] == "4-6"
    say("Ne ilyen ovisat!", [("start_mode", dict(kind="quiz"))])
    play(real)
    assert real.active_riddle.item["band"] == "4-6"


def test_an_age_told_later_wins_too(talk):  # noqa: F811
    real, b, say = talk
    say(NOT_SMALL[0], [("start_mode", dict(kind="quiz"))])
    play(real)
    say("Titok!")
    play(real)
    say("Hat éves vagyok, kérek egy kvízt!")
    play(real)
    assert real.active_riddle.item["band"] == "4-6"


def test_not_for_little_ones_beside_the_answer_or_later(talk):  # noqa: F811
    real, b, say = talk
    say("Kvízezzünk!")
    play(real)
    say("Nem mondom meg, de ne ovisat!", [("start_mode", dict(kind="quiz", topic="nem ovis"))])
    play(real)
    assert real.active_riddle.item["band"] == "10-13"
    real.kids_level = None
    say("Ez túl könnyű, ne ilyen babásat!", [("start_mode", dict(kind="quiz", topic="ne babás"))])
    play(real)
    assert real.active_riddle.item["band"] == "10-13"


def test_not_for_little_ones_is_kept_from_any_turn_until_an_age_is_known(talk):  # noqa: F811
    real, b, say = talk
    say("Na, mi újság?", "Semmi különös.")
    say("Mesélj valamit, de nem vagyok ovis!", "Rendben.")
    say("Most jöjjön egy találós kérdés.", [("start_mode", dict(kind="riddle"))])
    play(real)
    say("Nóri vagyok. Na de jöjjön a találós kérdés.", [("start_mode", dict(kind="riddle"))])  # The name we asked for is that of who has spoken all along.
    play(real)
    if not real.active_riddle:
        say("Titok!")
        play(real)
    assert kids.fits(kids.band_for(10), real.active_riddle.item) and real.kids_level == ("", 2)
    say("Zsombi vagyok, mondj egy találós kérdést!")  # Somebody else.
    play(real)
    assert real.kids_level is None


@pytest.mark.parametrize("text", ["Na, robot, kvízkérdés jöhet? De ne ovis szintűt.", "Kvízezzünk, de ne babásat!", "Robot, kvízezzünk!"])
def test_such_a_wish_opens_the_quiz_and_no_lesson(talk, text):  # noqa: F811
    real, b, say = talk
    say(text)
    play(real)
    assert real.kids_question.mode == "quiz" and not real.lesson and not real.llm.response_with_functions.called


def test_an_age_beside_the_same_wish_answers_our_question(talk):  # noqa: F811
    real, b, say = talk
    say("Kvízezzünk!")
    play(real)
    say("Nóri.")
    play(real)
    assert real.kids_question.step == listener.AGE
    say("Tizenöt. De ne kezdj el gügyögni, jó? Jöhet a kvíz.", [("start_mode", dict(kind="quiz"))])
    play(real)
    assert real.kids_person.age == 15 and real.active_riddle.item["band"] == "14-16"


def test_a_quiz_about_robots_is_no_plain_one():
    assert not quiz.requested("Kérek egy robot kvízt!")


@pytest.mark.parametrize("text", ["Másikat, egy felnőtteset!", "Ez túl ovis!", "Nem vagyok ovis.", "Ne ovis szintűt!", "De ne ovisakat.", "Ne legyen már ovis!"])
def test_more_words_against_little_ones(text):
    assert level.not_small(text)


@pytest.mark.parametrize("text", ["Ne gyerekeskedj!", "Ovisat kérek!", "Ne felnőtteset!", "Ne legyen felnőttes!", "Ne legyen túl felnőttes!", "Nem vagyok baba!", "Ez ovis volt?", "Ne nehezet, ovisat!", "A babásat kérem, ne a nehezet!", "Nem vagyok kicsi!"])
def test_other_words_about_little_ones(text):
    assert not level.not_small(text)


def test_the_level_belongs_to_one_age():
    from core.kids import listener, modes

    child = lambda age: listener.Listener(age=age, source=listener.SAID)  # noqa: E731
    here = NS(kids_level=("7-9", 1))
    assert modes._leveled(here, child(8)).level == 1 and modes._leveled(here, child(12)).level == 0
    assert modes._wished(NS(), child(8), modes._wish("Kérek egy nehéz kvízt!"), True)[0].level == 1
    assert modes._wished(NS(), child(8), modes._wish("Nyolc éves vagyok, kérek egy nehéz kvízt!"), True)[0].level == 0


def test_yes_to_another_game_ends_the_open_one(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    start(real, say, "Játsszunk amőbát!")
    say("Unom.", "Szeretnél inkább valami más játékot?")
    assert isinstance(real.active_riddle, games.TicTacToe)
    say("Igen.", [("start_mode", dict(kind="menu"))])
    play(real)
    assert isinstance(real.active_riddle, games.Offer) and "amőba" in real.said[0]


RIGHT = "A kék bálna! Hol lakik?"


@pytest.mark.parametrize("answers, own", [
    ([[("direct_answer", dict(response="Az bizony, az óceánban lakik!"))]], False), ([[("direct_answer", dict(response=""))]], True),
    ([[("start_mode", dict(kind="move", topic="a kék bálna"))], ""], True)])
@pytest.mark.parametrize("viewer", [False, True])
def test_the_result_of_a_judged_move_is_said_exactly_once(talk, answers, own, viewer):  # noqa: F811
    real, b, say = talk
    if viewer:
        b.subscribe()
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())
    say(RIGHT.replace("!", "?") if len(answers) > 1 else RIGHT, *answers)
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert real.active_riddle.solved and has(said, "quiz.right") is own and said.count("az óceánban lakik!") == (not own)
    assert said.count(WHALE.item["explanation"]) == own


@pytest.mark.parametrize("viewer", [False, True])
def test_a_direct_answer_cut_off_by_a_failure_is_not_followed_by_the_result(talk, viewer):  # noqa: F811
    real, b, say = talk
    if viewer:
        b.subscribe()
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())

    def breaks(*args, **kwargs):
        yield None, [NS(index=0, id="1", function=NS(name="direct_answer", arguments='{"response": "Az bizony, az óceánban lakik'))]
        raise RuntimeError("down")
    with patch.object(real.llm, "response_with_functions", side_effect=breaks):
        real.queued.clear()
        real.chat(RIGHT)
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert "Az bizony, az" in said and WHALE.item["explanation"] not in said


def test_a_reply_that_was_only_self_talk_leaves_the_result(talk):  # noqa: F811
    from core.utils.self_talk import FALLBACK

    real, _, say = talk
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())
    real.queued.clear()
    say(RIGHT, "<think>The child is right. I must say so.")
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert real.active_riddle.solved and said.count(WHALE.item["explanation"]) == 1 and FALLBACK not in said and "child" not in said


@pytest.mark.parametrize("second", ["fails", "", "Eltaláltad, ott él!"])
@pytest.mark.parametrize("viewer", [False, True])
def test_a_preamble_beside_a_passed_on_move_is_not_its_result(talk, viewer, second):  # noqa: F811
    real, b, say = talk
    if viewer:
        b.subscribe()
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())
    arguments = json.dumps(dict(kind="move", topic="a kék bálna"))
    first = iter([("Hű, jó kérdés!", None), (None, [NS(index=0, id="1", function=NS(name="start_mode", arguments=arguments))])])

    async def run():
        real.loop = asyncio.get_running_loop()
        await asyncio.to_thread(real.chat, RIGHT.replace("!", "?"))
    real.queued.clear()
    with patch.object(real.llm, "response_with_functions", side_effect=[first, RuntimeError("down") if second == "fails" else iter([(second, None)])]):
        asyncio.run(run())
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert real.active_riddle.solved and said.count("Hű, jó kérdés!") == 1
    assert said.count(WHALE.item["explanation"]) == (second in ("fails", "")) and said.count("ott él!") == (second not in ("fails", ""))


def test_the_server_adds_nothing_when_the_model_has_begun(talk):  # noqa: F811
    real, b, say = talk
    real.kids_judged, real.sentence_id = ("s", "Talált!"), "s"
    real.tts.store_tts_text("s", "Eltaláltad!")
    assert not real._say_judged("s")
    real.kids_judged = ("t", "Talált!")
    real._judged_begun = "t"
    assert not real._say_judged("t")
    real._judged_begun = None
    assert real._say_judged("t") and not real._say_judged("t") and not real._say_judged("other")


@pytest.mark.parametrize("kind, text", [(kind, f"{move}! {rest}") for kind, move in MOVE.items() if move for rest in (
    "Te jössz!", "Most te jössz!", "Köszönöm!", "Köszi!", "Kész!", "Mindjárt nyerek!", "Remélem jó lesz!", "Szerencsét!", "Hihi, most figyelek!", "Mondtam már!", "Ezt választom!")] + [
    ("riddle", "Mondtam már, csiga!"), ("quiz", "Nyolc! Mert az a legjobb!"), ("tictactoe", "Nem tudom, talán a B2."),
    ("tictactoe", "Kérlek, C1!"), ("quiz", "Mondtam már, a nyolc!"), ("quiz", "Nyolc, kérlek!"), ("quiz", "Nem tudom, talán a hat."), ("riddle", "Nem tudom, segíts!"), ("word", "Nem jut eszembe! Segíts!")])
def test_ordinary_words_beside_a_move_need_no_model(kind, text):
    game = OPEN[kind]()
    assert humor.current_move(player(game), text).action in remarks.JUDGED and not remarks.beside(game, text)


@pytest.mark.parametrize("game, text", [
    (WHALE, "A kék bálna! Mert az elefánt kisebb!"), (WHALE, "A kék bálna! Mert vicceltem!"), (WHALE, "A kék bálna, dehogy!"), (WHALE, "A kék bálna, vicceltem!"), (WHALE, "Az elefánt, a kék bálna!"),
    (WHALE, "A kék bálna, fáj a hasam!"), (WHALE, "A kék bálna! Nem tudom!"), (riddle(), "Csiga! Mert fáj a hasam!"), (riddle(), "Csiga! Mert haza akarok menni!"), (riddle(), "Elestem, segítség!"),
    (riddle(), "Nem tudom kinyitni, segíts!"), (tictactoe(), "C1! Kész, elég!"), (tictactoe(), "C1! Köszönöm, elég!"), (tictactoe(), "C1! Jössz velem?")])
def test_the_wider_words_hide_no_wish_and_no_denial(game, text):
    assert humor.current_move(player(game), text).action == "game_talk"


NO_REASON = ("hazudtam", "átvertelek", "kamu volt", "tévedés volt", "kizárt", "mégse az", "a másikat akartam", "hányingerem van", "megvágtam az ujjam", "szédülök", "ég a konyha",
             "egyedül vagyok itthon", "megvertek", "abbahagyom", "mindjárt megyek", "anya hív")


@pytest.mark.parametrize("game, move", [(WHALE, "A kék bálna"), (riddle(), "Csiga"), (word(), "Kacsa"), (tictactoe(), "C1"), (memory(), "Hármas és négyes")])
def test_a_because_or_a_nehogy_is_for_the_model(game, move):
    for rest in (*(f"mert {said}" for said in NO_REASON), "nehogy", "nehogy azt", "mert háza van"):
        for text in (f"{move}! {rest.capitalize()}!", f"{move}, {rest}!"):
            assert humor.current_move(player(game), text).action not in remarks.JUDGED, text


@pytest.mark.parametrize("rest", ["Dehogy, vicceltem!", "Dehogy!", "Kizárt!", "Rossz válasz!", "Rossz!", "Mégse az!", "Hagyjuk abba!", "Unom, hagyjuk abba!", "Tévedés!", "Biztos nem!", "Állj!"])
def test_a_move_taken_back_in_the_same_sentence_is_not_passed_on(talk, rest):  # noqa: F811
    for game, move in ((WHALE, "a kék bálna"), (riddle(), "csiga"), (tictactoe(), "C1"), (memory(), "hármas és négyes")):
        assert not passed_on.supported(game, move, f"{move}! {rest}") and passed_on.supported(game, move, f"{rest} {move}!"), move
        assert passed_on.supported(game, move, f"{move}! Fáj a hasam!") and passed_on.supported(game, move, f"{move}! Nem?"), move
    real, b, say = talk
    start(real, say, "Kvízezzünk!")
    real.active_riddle = replace(WHALE, last_move=time.monotonic())
    say(f"A kék bálna! {rest}", [("start_mode", dict(kind="move", topic="a kék bálna"))], "Akkor melyik?")
    assert not real.active_riddle.solved and real.active_riddle.right == 0


def test_the_model_is_told_that_an_unknown_place_is_no_move():
    assert "not among the choices above is no move" in told(question())


# --- Certain answers cost no call of the model ---------------------------------------------------------------------------

@pytest.mark.parametrize("make, text, action", [
    (question, "Hú, ezt tudom! Nyolc, mert azt tanultuk a suliban!", "quiz_right"), (question, "nyolc mert láttam a tévében", "quiz_right"),
    (tictactoe, "B2, mert az a közepe!", "game_move"), (question, "Nyolc, mert fáj a hasam.", "game_talk"), (question, "Nyolc, mert félek.", "game_talk"),
    (question, "Nyolc, mert azt tanultuk, de lehet, hogy hat.", "game_talk"), (question, "Nyolc, mert láttam! Miért kérdezed?", "quiz_right"),
    (question, "Nyolc, mert láttam, hogy meghalt a pók.", "game_talk"), (question, "hat mert azt tudom és most elég volt", "game_talk"),
    (question, "nyolc mert tudom és most már hagyjuk abba", "game_talk"), (question, "nyolc mert azt tanultuk kapcsold fel a lámpát", "game_talk"),
    (question, "Nyolc, mert azt tanultuk, és kérek inni!", "game_talk"), (question, "hat mert azt tanultuk vagyis a nyolc", "game_talk"),
    (question, "hat mert azt tanultuk jaj mégse", "game_talk"), (question, "Nyolc, mert láttam apát sírni.", "game_talk"),
    (question, "nyolc mert láttam apa megverte a kutyát", "game_talk"), (tictactoe, "B2 mert azt tanultuk vagyis C3", "game_talk"),
    (memory, "kettő mert láttam és öt", "game_talk")])
def test_a_reason_changes_no_answer(make, text, action):
    game = replace(make(), cells=(None,) * 9) if make is tictactoe else make()
    assert humor.current_move(player(game), text).action == action


def test_trouble_after_a_finished_round_starts_no_other():
    for game in (question(solved=True), tictactoe(over=True)):
        assert humor.current_move(player(game), "igen mert láttam apát sírni").action not in ("quiz", "game")


@pytest.mark.parametrize("text", ["na még egyet", "jó még egyet", "igen még egyet"])
def test_an_open_riddle_is_not_dropped(text):
    assert humor.current_move(player(riddle()), text).action not in ("get_riddle", "game")


@pytest.mark.parametrize("text", ["Játsszunk még egyet!", "Még egy kört!", "Igen, szeretnék!", "Na még egyet!"])
def test_one_more_round_in_other_words(text):
    for game in (question(solved=True), memory(over=True), tictactoe(over=True)):
        assert humor.current_move(player(game), text).action in ("quiz", "game"), text


# --- Two pairs of cards in one breath ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["Egy-négy a nap, kettő-öt a labda!", "Egy és négy, kettő és öt!", "Egy meg négy! Aztán kettő meg öt!", "Egy és négy, utána kettő és öt.",
                                  "Egy és négy aztán kettő és öt", "1-4 és 2-5", "14, 25", "Az egyes és a négyes. A kettes és az ötös."])
def test_two_pairs_in_one_breath_are_played_one_after_the_other(text):
    both = humor.current_move(player(memory()), text)
    assert both.action == "game_move" and both.game.found == {0, 3, 1, 4} and both.game.tries == 2, text
    assert both.text.count("alma") == both.text.count("kutya") == 2 and has(both.text, "memory.pair") and has(both.text, "memory.streak"), both.text
    assert not has(both.text.partition("A kettes")[0], "memory.last") and not has(both.text.partition("A kettes")[0], "memory.done")
    second = humor.current_move(player(memory("🍎🐶🌞🍎🌞🐶")), text)
    assert second.game.found == {0, 3} and second.game.shown == (1, 4) and has(second.text, "memory.miss.teach"), text
    first = humor.current_move(player(memory("🍎🐶🌞🐶🍎🌞")), text)
    assert first.game.shown == (0, 3) and not first.game.found and first.game.tries == 1 and first.game.seen == {0, 3}, text
    assert "ötös" not in first.text


def test_the_second_pair_can_end_the_game():
    won = humor.current_move(player(memory(found=frozenset({2, 5}))), "Egy és négy, kettő és öt!")
    assert won.action == "game_won" and won.game.over


@pytest.mark.parametrize("text", ["Egy, négy, kettő, öt", "Egy, négy, öt", "Egy és négy, aztán kettő", "Egy és négy, kettő és öt, három és hat", "Egy és négy, inkább kettő és öt!", "Egy és négy? Kettő és öt?",
                                  "Egy és négy... legyen kettő és öt!", "Egy és négy! Én kettő és öt!", "Egy és négy, vagy kettő és öt", "Egy és négy, négy és öt", "Egy és négy, kettő és kilenc"])
def test_what_is_not_clearly_two_pairs_opens_nothing(text):
    move = humor.current_move(player(memory()), text)
    assert move.action in ("game_unclear", "game_talk") and not move.game.shown and not move.game.found, text


def test_two_pairs_open_nothing_beside_an_open_or_a_found_card():
    for game in (memory(shown=(2,)), memory(found=frozenset({1, 4}))):
        move = humor.current_move(player(game), "Egy és négy, kettő és öt!")
        assert move.action == "game_unclear" and (move.game.shown, move.game.found) == (game.shown, game.found)


def test_the_model_may_pass_on_two_pairs_but_not_an_alternative():
    both = "egy és négy, kettő és öt"
    assert "two pairs" in state.block(player(memory(last_move=time.monotonic()))) and "two pairs" not in state.block(player(memory(shown=(0,))))
    assert passed_on.supported(memory(), both, "Hű, várj csak, egy és négy az alma, kettő és öt meg a kutya, én emlékszem!")
    for said in ("Egy és négy, vagy inkább kettő és öt, nem is tudom!", "Egy és négy, nem, kettő és öt!", "Egy és négy! Ne, kettő és öt!", "Egy és négy, mégis kettő és öt!", "Egy és négy. Vagyis kettő és öt."):
        assert not passed_on.supported(memory(), both, said), said


# --- A place said in two halves ---------------------------------------------------------------------------------------------

def halves(first, *then, game=None):
    """The last move after these sentences, each of them a turn that the server or the model answers."""
    real = player(game or tictactoe())
    for text in (first, *then):
        move = humor.current_move(real, text)
        real.active_riddle = move.game
    return move


@pytest.mark.parametrize("first, line, then, cell", [
    ("Oda alulra! A sarokba!", "corner", "Jobbra!", "C3"), ("Alulra!", "row", "Jobbra!", "C3"), ("Ott fent!", "row", "Középre!", "B1"), ("Az alsó sorba!", "row", "Hát, a közepére!", "B3"),
    ("A jobb oldalra!", "column", "Középre!", "C2"), ("Balra!", "column", "Lent!", "A3"), ("A jobb sarokba!", "corner", "A felsőbe!", "C1"), ("Fent!", "row", "Balra! Nyerek!", "A1"),
    ("Fent!", "row", "B2!", "B2"), ("Fent!", "row", "Lent jobbra!", "C3")])
def test_a_place_may_come_in_two_halves(first, line, then, cell):
    asked = halves(first)
    assert asked.action == "game_unclear" and has(asked.text, f"ttt.half.{line}") and asked.game.cells == (None,) * 9
    move = halves(first, then)
    assert move.action == "game_move" and move.game.cells.count("X") == 1 and move.game.cells[games.place(cell)] == "X" and move.game.offered is None


@pytest.mark.parametrize("then", [("Képzeld, van egy kutyám!", "Jobbra!"), ("Öö...", "Jobbra!"), ("Nem alulra!", "Jobbra!"), ("Nem! Jobbra!",), ("Inkább jobbra!",), ("Inkább középre!",), ("Alulra!",),
                                  ("Jobbra vagy balra!",), ("Fent!",), ("Mi a helyzet?", "Jobbra!"), ("Az X mellé!", "Jobbra!"),
                                  ("Mégse! Jobbra!",), ("Bocs, tévedtem, jobbra!",), ("Rosszul mondtam! Jobbra!",)])
def test_half_a_place_is_forgotten(then):
    move = halves("Alulra!", *then)
    assert move.action in ("game_unclear", "game_talk") and move.game.cells == (None,) * 9, then


@pytest.mark.parametrize("first, then, cells", [("Alulra!", "Meggondoltam magam, középre!", "B2"), ("Balra!", "Tévedtem! Fent!", None)])
def test_after_a_half_was_taken_back_only_the_new_words_count(first, then, cells):
    marks = halves(first, then).game.cells
    assert marks.count("X") == bool(cells) and (not cells or marks[games.place(cells)] == "X")


def test_after_a_corner_the_middle_is_no_answer():
    assert halves("Alulra, a sarokba!", "Középre!").action == "game_talk"


def test_half_a_place_is_forgotten_after_a_move():
    game = halves("Alulra!", "B2!", game=tictactoe(cells=(None,) * 9)).game
    assert humor.current_move(player(game), "Jobbra!").game.cells == game.cells


@pytest.mark.parametrize("text", ["Az jobb!", "Jobb lesz így!", "Fel!", "Fent van a macska a fán!", "Nem alulra!", "Alulra vagy fentre!", "A bal oldalon van a kutyám.", "Alulra, fáj a hasam!"])
def test_no_half_is_heard_where_none_is_certain(text):
    assert halves(text).action == "game_talk" and halves(text).game.offered is None


def test_a_full_row_is_not_asked_about():
    assert halves("Alulra!", game=tictactoe(cells=(None, None, None, None, None, None, "X", "O", "X"))).action == "game_talk"


def test_the_model_may_pass_on_the_other_half(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    for sentence, topic, cell in (("Jobbra, ahol a süni lakik!", "jobbra", "C3"), ("Jobbra, ahol a süni lakik!", "C3", "C3"), ("Középre, ahol a süni lakik!", "középre", "B3"),
                                  ("Nem alulra! Jobbra, ahol a süni lakik!", "C3", None), ("Ahol a süni lakik!", "C3", None)):
        real.active_riddle = tictactoe(last_move=time.monotonic())
        say("Alulra!")
        play(real)
        assert real.active_riddle.offered == ("row", 2, False)
        say(sentence, [("start_mode", dict(kind="move", topic=topic))], "Hová tegyem?")
        play(real)
        cells = real.active_riddle.cells
        assert cells.count("X") == bool(cell) and (not cell or cells[games.place(cell)] == "X"), (sentence, topic)


@pytest.mark.parametrize("before, sentence, topic, cell", [
    ("Fent... ott, ahol a kutyám alszik. Nem, fent!", "ablak felé! Ott, a másik... jobb!", "C1", "C1"), ("Fent, ahol a süni lakik!", "Jobbra, oda, ahol az ablak!", "fent jobbra", "C1"),
    ("Fent, ahol a süni lakik!", "Lent jobbra, ahol az ablak!", "C1", None), ("Fent, ahol a süni lakik!", "Jobbra, ahol az ablak!", "C3", None),
    ("Fent, ahol a süni lakik!", "Nem fent! Jobbra, ahol az ablak!", "C1", None), ("Nem fent van a süni!", "Jobbra, ahol az ablak!", "C1", None),
    ("Fent vagy lent lakik a süni?", "Jobbra, ahol az ablak!", "C1", None), ("Fent, ahol a süni lakik!", "Nézd, ott az ablak!", "C1", None),
    ("Ma jobb napom van!", "Fent, ahol az ablak!", "C1", None), ("Le kell mennem vacsorázni!", "Jobbra, ahol az ablak!", "C3", None), ("A jobb oldalon, tudod, ahol a süni lakik!", "Fent, ahol az ablak!", "C1", "C1"),
    ("Balra, ahol a süni lakik!", "Két kutyám van!", "A2", None),
    ("Fent, ahol a süni lakik!", "Középre, ahol az ablak!", "középre", "B2")])
def test_the_model_may_join_two_halves_said_in_two_turns(talk, before, sentence, topic, cell):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    real.active_riddle = tictactoe(last_move=time.monotonic())
    say(before, "Melyik oldalra?")
    say(sentence, [("start_mode", dict(kind="move", topic=topic))], "Hová tegyem?")
    play(real)
    cells = real.active_riddle.cells
    assert cells.count("X") == bool(cell) and (not cell or cells[games.place(cell)] == "X")


def test_the_model_joins_no_half_from_two_turns_ago_or_before_a_move(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    for between in ("Képzeld, van egy kutyám!", "A2!", "Nem!"):
        real.active_riddle = tictactoe(last_move=time.monotonic(), cells=(None,) * 9)
        say("Fent, ahol a süni lakik!", "Melyik oldalra?")
        say(between, "De jó!")
        play(real)
        before = real.active_riddle.cells
        say("Jobbra, ahol az ablak!", [("start_mode", dict(kind="move", topic="C1"))], "Hová tegyem?")
        assert real.active_riddle.cells == before, between


def _riddle(rid):
    return humor.Riddle(next(r for r in library.everything("riddle") if r["id"] == rid), time.monotonic())


def test_the_own_one_of_the_child_is_the_answer():
    """r0016: "A kutyám! Bodri!" was judged wrong."""
    for said in ("A kutyám!", "Az én kutyám!", "A kutyánk!", "A kutyád!", "kutyam", "A kutyusom!", "A kutyám! Bodri!", "A kutyám, Bodri!"):
        assert humor.judge_guess(player(_riddle("r0016")), said).action == "correct", said
        assert passed_on.supported(_riddle("r0016"), "kutya", said), said
    assert not any(passed_on.supported(_riddle("r0016"), "kutya", said) for said in ("A kutyám! Feladom!", "Nem a kutyám!", "Képzeld, a kutyám beteg."))
    for rid, said in (("r0041", "A villám!"), ("r0041", "villam"), ("r0197", "akasztom"), ("r0154", "halom"), ("r0151", "várunk"), ("r0241", "hallgatom"),
                      ("r0016", "Nem a kutyám!"), ("r0016", "A kutyám vagy a macskám!"), ("r0016", "A kutyám! A macskám!"), ("r0016", "A kutyám, macska"),
                      ("r0016", "A kutyám! Nem, a macskám!"), ("r0016", "A kutyám! Beteg!"), ("r0016", "A kutyám! Mégse!"), ("r0016", "A kutyám! Nem!"),
                      ("r0011", "A békám! A Rubik-kockám!"), ("r0086", "Hóvirág! Ibolya!")):
        assert humor.judge_guess(player(_riddle(rid)), said).action != "correct", (rid, said)


def test_the_marks_of_the_child_count_not_those_of_the_model(talk):  # noqa: F811
    real, b, say = talk
    for said, topic, right in (("Hárman. Nagyapa, apa, fiú.", "Hárman, nagyapa, apa, fiú", True), ("Hárman. Négyen.", "Hárman, négyen", False)):
        real.active_riddle = _riddle("r0267")
        say(said, [("start_mode", dict(kind="move", topic=topic))])
        assert (real.active_riddle is None or real.active_riddle.item["id"] != "r0267") == right, said
        play(real)


def test_an_explanation_after_the_answer_does_not_spoil_it():
    """r0267: "Hárman. Nagyapa, apa, fiú." was judged wrong."""
    for rid, said in (("r0267", "Hárman. Nagyapa, apa, fiú."), ("r0016", "Kutya! Nálunk is van."), ("r0016", "Kutya, mert mindig ugat."), ("r0016", "A kutya! Zsófi!"),
                      ("r0016", "Kutya. Az őrzi a házat.")):
        assert humor.judge_guess(player(_riddle(rid)), said).action == "correct", said
    for said in ("Kutya! Macska!", "Kutya! Farkas!", "Kutya. A farkas.", "Kutya. Farkas, sakál.", "Kutya. Szerintem egy nagy farkas.", "Kutya, macska", "Kutya vagy macska.", "Kutya. Vagy farkas?",
                 "Kutya! Nem, macska!", "Kutya. Inkább egy nagy farkas lesz.", "Kutya. Tévedtem, valami más állat.", "Kutya! Elestem a biciklivel!", "Kutya! Mesélj egy szép mesét!",
                 "Farkas. Nagyobb, mint egy kutya."):
        assert humor.judge_guess(player(_riddle("r0016")), said).action != "correct", said
    for rid, said in (("r0016", "A kutyám! Farkas!"), ("r0016", "A kutyám, Farkas"), ("r0016", "A kutyám! Oroszlán!"), ("r0016", "A kutyám! Feladom!"),
                      ("r0016", "Kutya. Ez egy farkas volt."), ("r0016", "Kutya. Farkasra gondoltam."), ("r0016", "Kutya. Úgy értem farkas."), ("r0016", "Kutya. Valami nagy sakál."),
                      ("r0016", "A kutyám, mert ő farkas"), ("r0016", "Kutya. Mondj egy másikat."), ("r0016", "Kutya! Hagyd abba!"),
                      ("r0267", "Hárman. Négyen voltak összesen."), ("r0267", "Hárman. Öten mentek horgászni.")):
        assert humor.judge_guess(player(_riddle(rid)), said).action not in ("correct", "wrong"), said
    for rid, said in (("r0016", "A kutyám! Papagáj!"),
                      ("r0016", "A kutyám! Gyík!"),
                      ("r0016", "A kutya. Anya szerint a gyík."),
                      ("r0127", "A ceruzám! Zsírkréta!"),
                      ("r0127", "A ceruza. Vagyis a zsírkréta."),
                      ("r0127", "A ceruza. Pontosabban a zsírkréta."),
                      ("r0127", "A ceruza. Mármint a zsírkréta."),
                      ("r0133", "A biciklim! Roller!")):
        assert humor.judge_guess(player(_riddle(rid)), said).action != "correct", said
    # The answer beside something unclear is asked again, never called wrong.
    for said in ("Kutya! Macska!", "Kutya. A farkas.", "Kutya vagy macska."):
        assert humor.judge_guess(player(_riddle("r0016")), said).action == "unclear", said


@pytest.mark.parametrize("said, right", [
    ("A kutya nem lehet. Mert az ugat.", False), ("A kutya nem lehet, mert az ugat.", False), ("A kutya nem.", False), ("A kutya biztos nem az!", False), ("A kutya sem jó.", False),
    ("Az nem lehet a kutya.", False), ("Nem lehet kutya!", False), ("Nem ez a kutya!", False), ("Dehogy kutya!", False), ("Kizárt, hogy kutya.", False), ("Hát, a kutya nem hiszem.", False),
    ("A kutya, nem?", True), ("A kutya nem lehet?", True), ("Nem lehet kutya?", True), ("Nem lehet, hogy a kutya?", True), ("A macska nem lehet. A kutya!", True), ("A macska nem lehet, akkor kutya!", True),
    ("kutya mert a macska nem lehet", True), ("Nem lehet más, csak a kutya!", True), ("Nem lehet más, mint a kutya!", True), ("A kutya, mert az nem nyávog.", True), ("Dehogy nem kutya!", True),
    ("Nem a macska, hanem a kutya!", True), ("A kutya nem lehet... Vagy mégis a kutya!", True),
    ("a kutyám ugat", False), ("A kutyámat Bodrinak hívják.", False), ("A kutyámmal játszottam.", False), ("A kutyánkra vigyázok.", False), ("Kutyára gondolok!", True)])
def test_a_denied_word_or_a_tale_of_the_own_pet_is_no_answer(said, right):
    assert passed_on.supported(_riddle("r0016"), "kutya", said) is right


def test_an_answer_of_two_words_is_denied_as_a_whole():
    assert not passed_on.supported(_riddle("r0236"), "kürtőskalács", "A kürtős kalács nem lehet.") and passed_on.supported(_riddle("r0236"), "kürtőskalács", "A kürtős kalács! Nem lehet más.")


def test_a_denied_place_or_option_is_not_chosen():
    assert not passed_on.supported(tictactoe(), "A1", "Az A1 nem jó, a B2!") and passed_on.supported(tictactoe(), "B2", "Az A1 nem jó, a B2!")
    game = quiz.Quiz(dict(LEGS, answer="a macska", wrong=["a kutya", "a ló"]), ("a macska", "a kutya", "a ló"), time.monotonic())
    assert not passed_on.supported(game, "a kutya", "A kutya nem lehet.") and passed_on.supported(game, "a macska", "A kutya nem lehet, a macska!")


def test_the_name_of_the_own_pet_stands_in_any_form():
    for said in ("A kutyám, a Bodri!", "A kutyám! A Bodri!", "A kutyám Bodri.", "A kutyám! Bodri! Csóválja a farkát!", "A kutyám, Bodri! Csóválja a farkát!",
                 "A kutya! Az én kutyám is ilyen!", "A kutya, mert a kutyám is csóválja!"):
        assert humor.judge_guess(player(_riddle("r0016")), said).action == "correct", said
        assert passed_on.supported(_riddle("r0016"), "kutya", said), said
    # In small letters "bodri" may as well be "beteg" or "ugat".
    for said in ("a kutyám bodri", "a kutyám beteg", "A kutyám, a Farkas!", "A kutyám Farkas.", "A kutyám! Bodri! Papagáj!", "A kutyám! Bodri! Beteg!", "A kutyám, Bodri, macska", "A kutyám! Bodri! Feladom!",
                 "A kutyám, Bodri ugat!", "Van egy kutyám, Bodri!", "A kutya Bodri."):
        assert humor.judge_guess(player(_riddle("r0016")), said).action != "correct", said


@pytest.mark.parametrize("text", ["A tesóm nem ovis!", "a tesóm nem ovis", "A húgom már nem ovis!", "A húgom még nem ovis!", "Marci nem ovis!", "Ő nem ovis!", "A tesóm túl ovis ehhez!", "A barátom felnőttes.", "A tesómnak ne ovisat!", "Marcinak ne ovisat!", "Annának ne ovisat!"])
def test_a_remark_about_somebody_else_is_no_wish(text):
    assert not level.not_small(text)


@pytest.mark.parametrize("text", ["A tesóm nem ovis, és én sem vagyok az, ne ovisat!", "A tesóm ovis de nekem ne ovisat!", "Apa szerint ez túl ovis!", "A tesóm azt mondta, nem vagyok ovis!",
                                  "Mi nem vagyunk ovisok!", "Robi ne ovisat kérek", "Olyat kérek, ami nem ovis!", "Nem ovis!", "Marci vagyok nem ovis", "Ennek a robotnak mondom, hogy ne ovisat!"])
def test_a_wish_beside_somebody_else_still_counts(text):
    assert level.not_small(text)


@pytest.mark.parametrize("age", [7, 12, 15])
def test_a_topic_is_looked_for_in_the_easier_bands_too(fresh, age):  # noqa: F811
    here, band = player(None), kids.band_for(age)
    assert not any(kids.fits(band, r) and humor._is_about(r, "kutya") for r in humor._catalog("riddles"))
    item, relaxed, _ = humor.pick(here, "riddles", topic="kutya", band=band)
    assert item["answer"] == "a kutya" and not relaxed
    item, relaxed, _ = humor.pick(here, "riddles", topic="unikornis", band=band)
    assert relaxed and kids.fits(band, item)


def test_the_nearest_band_with_the_topic_wins_and_none_above_is_searched(fresh):
    here, bands = player(None), kids.data()["bands"]
    for topic in ("víz", "macska", "hold", "madár", "iskola"):
        for i, band in enumerate(bands):
            near = next((b for b in reversed(bands[:i + 1]) if any(kids.fits(b, r) and humor._is_about(r, topic) for r in humor._catalog("riddles"))), None)
            item, relaxed, _ = humor.pick(here, "riddles", topic=topic, band=band)
            assert relaxed == (near is None) and kids.fits(near or band, item), (topic, band["id"])


@pytest.mark.parametrize("viewer", [False, True])
@pytest.mark.parametrize("second, heard", [("😁 De jó neked!", "De jó neked!"), ("😁", None), (RuntimeError("down"), None)])
def test_an_answer_without_words_is_asked_for_once_more(talk, second, heard, viewer):  # noqa: F811
    from core.utils.self_talk import FALLBACK

    real, b, _ = talk
    if viewer:
        b.subscribe()
    asked = []

    def answer(session, messages, functions=None, **more):
        asked.append((messages, functions))
        if len(asked) == 2 and isinstance(second, Exception):
            raise second
        yield ("😁" if len(asked) == 1 else second), None
    real.queued.clear()
    with patch.object(real.llm, "response_with_functions", side_effect=answer):
        real.chat("Anya szerint fontos a fogmosás")
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert len(asked) == 2 and (heard or FALLBACK) in said and (FALLBACK in said) == (heard is None)
    system = [[m["content"] for m in messages if m["role"] == "system"] for messages, _ in asked]
    assert asked[0][1] == asked[1][1] and system[0][:-1] == system[1][:-1]  # The lasting layers stay the same.
    assert "had no words" in system[1][-1] and "had no words" not in system[0][-1]


@pytest.mark.parametrize("viewer", [False, True])
@pytest.mark.parametrize("allowed", [False, True])
def test_silence_is_an_answer_only_while_others_talk(talk, allowed, viewer):  # noqa: F811
    real, b, _ = talk
    if viewer:
        b.subscribe()
    real.queued.clear()
    adapter = type(real).chat.__globals__["thread_adapter"]
    with patch.object(real.llm, "response_with_functions", side_effect=lambda *_, **__: iter([("…", None)])) as asked, patch.object(adapter, "may_be_quiet", return_value=allowed):
        real.chat("És akkor vigye el szombaton.")
    said = "".join(getattr(m, "content_detail", None) or "" for m in real.queued)
    assert asked.call_count == (1 if allowed else 2) and any(c.isalnum() for c in said) is not allowed
    assert str(real.queued[-1].sentence_type).upper().endswith("LAST")
    if allowed:
        assert real.dialogue.dialogue[-1].content == "…"
        assert not getattr(real, "close_after_chat", False)


def test_he_falls_asleep_behind_his_silence(talk):  # noqa: F811
    real, _, _ = talk
    adapter = type(real).chat.__globals__["thread_adapter"]
    try:
        with patch.object(real.llm, "response_with_functions", side_effect=lambda *_, **__: iter([("…", None)])), patch.object(adapter, "may_be_quiet", return_value=True), \
                patch.object(adapter, "may_doze", return_value=True):
            real.chat("És akkor vigye el szombaton.")
        assert real.close_after_chat and real.slept_by_itself
    finally:
        real.close_after_chat = real.slept_by_itself = False
