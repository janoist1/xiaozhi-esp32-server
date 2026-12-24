"""Spoken games of the children's modes. No provider, robot or network."""
import random
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core import board, kids
from core.admin import kids as admin
from core.kids import boards, games, library, lines, listener as who, modes, quiz
from core.learning import catalog
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_modes import ask, checked, conn, live, play, shown  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)

SMALL, TEEN = kids.band_for(5), kids.band_for(15)
WORD = dict(id="w1", band="4-6", category="állat", word="kacsa", syllables=["ka", "csa"], accept=["ruca"], origin="general", source="saját szöveg",
            clues=["Tóban úszik.", "Lapos a csőre.", "Azt mondja: háp-háp!"])


def fresh(kind, band=SMALL, viewer=True, conn=None, **kwargs):  # noqa: F811
    move, commit = games.start(conn or SimpleNamespace(), games.Request(band=band, wanted=kind, **kwargs), viewer, rng=random.Random(1))
    return move


def one_of(text, *keys):
    """Whether the text has a line of one of these keys, whatever its slots say."""
    return any(re.search(re.sub(r"\\{\w+\\}", ".+", re.escape(line)), text) for key in keys for line in lines.catalog()[key])


def word_game(band=SMALL):
    return games.WordGame(band=band, word=WORD, riddle=games._word_riddle(WORD, band, lines.Lines()))


# --- Requests ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, kind", [
    ("Játsszunk amőbát!", "tictactoe"), ("Tic-tac-toe legyen!", "tictactoe"), ("Memóriát kérek.", "memory"), ("Szeretnék memóriajátékot játszani", "memory"),
    ("Játsszunk szókitalálót!", "word"), ("Játsszunk akasztófát!", "word"), ("Ne játsszunk amőbát!", None), ("Mi az az amőba?", None),
    ("Jó a memóriám.", None), ("Játsszunk vonatosat!", None), ("Láttam egy amőbát a mikroszkópban.", None)])
def test_requested(text, kind):
    assert games.requested(text) == kind


def test_menu_offers_only_what_works_now(conn):  # noqa: F811
    for viewer in (False, True):
        with patch.object(boards, "connected", return_value=viewer):
            plan = ask(conn, "Játsszunk valamit!")
        assert plan.move.action == "game_menu" and ("memória" in plan.move.text) == viewer
    route = lambda text: games.route(plan.move.game, text)  # noqa: E731
    assert route("A memóriát!").game.wanted == "memory" and route("Amőba legyen").game.wanted == "tictactoe"
    assert route("Találós kérdést").action == "get_riddle" and route("Kvíz!").action == "quiz"
    assert route("Hány óra van?").action == route("Igen").action == "ordinary" and route("Nem, köszönöm.").action == "game_end"


@pytest.mark.parametrize("text", ["Mit tudsz?", "Mikrobi, mit tudsz?", "Mit tudsz csinálni?", "Mit tudsz a Holdról?", "Szeretsz játszani?"])
def test_ordinary_questions_get_no_menu(conn, text):  # noqa: F811
    assert ask(conn, text).move.action == "ordinary"
    assert games.menu_requested("Mit tudsz játszani?") and games.menu_requested("Milyen játékokat tudsz?")


def test_plain_request_wins_over_a_lesson(conn):  # noqa: F811
    """The same as asking for a riddle in a lesson. Only the vague "játsszunk valamit" stays with the lesson."""
    conn.lesson, conn.kids_asked = object(), True
    assert ask(conn, "Játsszunk amőbát!").move.action == "game"
    assert ask(conn, "Játsszunk valamit!").move.action == "ordinary"


def test_game_asks_the_age_once_and_uses_it(conn):  # noqa: F811
    assert ask(conn, "Játsszunk szókitalálót!").move.action == "ask_age"
    plan = ask(conn, "Tizenegy éves vagyok.")
    assert plan.move.action == "game" and plan.move.game.wanted == "word" and plan.move.game.band["id"] == "10-13"
    assert ask(conn, "Játsszunk memóriát!").move.game.band["id"] == "10-13"


def test_board_games_need_a_viewer():
    for kind in (games.MEMORY, games.TICTACTOE):
        move, commit = games.start(SimpleNamespace(), games.Request(band=SMALL, wanted=kind), False)
        assert commit is None and any(line in move.text for line in lines.catalog()[f"board.need.{kind}"])
        assert games.route(move.game, "Jó, játsszuk azt!").action in ("game", "ordinary")
        assert games.route(move.game, "Igen!").game.wanted == "word"


# --- Board games ask nothing ---------------------------------------------------------------------------------------------

BOARD = {"tictactoe": "Játsszunk amőbát!", "memory": "Játsszunk memóriát!"}


def level_said(plan, key):
    return plan.note in lines.catalog()[key]


@pytest.mark.parametrize("kind", BOARD)
@pytest.mark.parametrize("lead, band", [("", "7-9"), ("Zsófi vagyok.", "7-9"), ("Öt éves vagyok.", "4-6"), ("Tizenegy éves vagyok.", "10-13"), ("Marci vagyok.", "14-16")])
def test_a_board_game_starts_without_a_question(conn, kind, lead, band):  # noqa: F811
    conn.services.family.remember(conn.voice_household, "Marci", age=15, source="introduced")
    plan = ask(conn, f"{lead} {BOARD[kind]}")
    assert plan.question is None and (plan.move.action, plan.move.game.wanted, plan.move.game.band["id"]) == ("game", kind, band)
    assert not getattr(conn, "kids_asked", False) and conn.kids_question is None


def test_the_middle_is_a_beatable_opponent_and_eight_cards():
    band = who.for_board(who.Listener()).band
    assert len(fresh("memory", band).game.cards) == 8
    cells, rng = ("X", "X", None, "O", None, None, None, None, None), random.Random(3)
    blocked = sum(games.reply(cells, band, rng) == 2 for _ in range(500)) / 500
    assert 0.55 < blocked < 0.75  # 0.6 of the moves are careful, and one in six of the others blocks by chance.


@pytest.mark.parametrize("kind", BOARD)
@pytest.mark.parametrize("request_, action", [("Kvízezzünk!", "quiz"), ("Mondj egy találós kérdést!", "get_riddle"), ("Játsszunk szókitalálót!", "game")])
def test_the_next_mode_still_asks_once(conn, kind, request_, action):  # noqa: F811
    ask(conn, BOARD[kind])
    assert ask(conn, request_).move.action == "ask_age"
    plan = ask(conn, "Titok!")
    assert plan.move.action == action and plan.listener.band["id"] == "4-6" and not plan.listener.known
    assert ask(conn, request_).move.action == action


def test_a_tale_after_a_board_game_is_for_an_unknown_age(conn):  # noqa: F811
    ask(conn, BOARD["tictactoe"])
    assert ask(conn, "Mesélj egy mesét!").question
    assert ask(conn, "Titok!").listener.band["id"] == "4-6"


@pytest.mark.parametrize("kind", BOARD)
def test_a_refused_question_is_not_asked_again_after_a_board_game(conn, kind):  # noqa: F811
    ask(conn, "Kvízezzünk!")
    ask(conn, "Titok!")
    assert ask(conn, BOARD[kind]).move.game.band["id"] == "7-9"
    plan = ask(conn, "Kvízezzünk!")
    assert plan.move.action == "quiz" and plan.listener.band["id"] == "4-6"


def test_harder_and_easier_go_from_the_middle_and_say_the_truth(conn):  # noqa: F811
    def again(wish, kind="tictactoe"):
        conn.active_riddle = games.TicTacToe(cells=(None,) * 9, over=True) if kind == "tictactoe" else games.Memory(over=True)
        plan = modes.enter(conn, conn.services, humor.RiddleMove("game", game=games.Request(wanted=kind)), "game", who.resolve(conn, conn.services, wish), wish)
        modes.settle(conn, plan)
        return plan, plan.move.game.band["id"]
    ask(conn, BOARD["tictactoe"])
    for wish, band, line in (("Nehezebbet!", "10-13", "level.up"), ("Nehezebbet!", "10-13", "level.top"), ("Könnyebbet!", "7-9", "level.down"),
                             ("Könnyebbet!", "4-6", "level.down"), ("Könnyebbet!", "4-6", "level.bottom"), ("Nehezebbet!", "7-9", "level.up"), ("Nehezebbet!", "10-13", "level.up")):
        plan, found = again(wish)
        assert found == band and level_said(plan, line), wish
    assert again("Igen!", "memory")[1] == "10-13"  # It lasts, in both games.
    assert ask(conn, "Kvízezzünk!").move.action == "ask_age"
    plan = ask(conn, "Öt éves vagyok.")
    assert plan.listener.band["id"] == "4-6" and plan.listener.level == 0  # The wish was about a game with an unknown age.
    assert again("Igen!")[1] == "4-6"


@pytest.mark.parametrize("kind", BOARD)
@pytest.mark.parametrize("age, band, wishes", [
    (15, "14-16", [("Nehezebbet!", "14-16", "level.top"), ("Könnyebbet!", "7-9", "level.down"), ("Könnyebbet!", "4-6", "level.down"), ("Könnyebbet!", "4-6", "level.bottom")]),
    (12, "10-13", [("Nehezebbet!", "10-13", "level.top"), ("Könnyebbet!", "7-9", "level.down"), ("Nehezebbet!", "10-13", "level.up"), ("Nehezebbet!", "10-13", "level.top")]),
    (5, "4-6", [("Könnyebbet!", "4-6", "level.bottom"), ("Nehezebbet!", "7-9", "level.up")])])
def test_a_step_in_a_board_game_is_a_real_one(conn, kind, age, band, wishes):  # noqa: F811
    ask(conn, "Tizenöt éves vagyok." if age == 15 else "Tizenkét éves vagyok." if age == 12 else "Öt éves vagyok.")
    assert ask(conn, BOARD[kind]).move.game.band["id"] == band
    for wish, wanted, line in wishes:
        conn.active_riddle = games.TicTacToe(over=True) if kind == "tictactoe" else games.Memory(over=True)
        plan = modes.enter(conn, conn.services, humor.RiddleMove("game", game=games.Request(wanted=kind)), "game", who.resolve(conn, conn.services, wish), wish)
        modes.settle(conn, plan)
        assert plan.move.game.band["id"] == wanted and level_said(plan, line), wish


def test_beyond_the_last_band_the_quiz_has_hard_questions(conn):  # noqa: F811
    def wish(text, mode="quiz"):
        conn.active_riddle = quiz.Quiz({"id": "x"}, (), 0) if mode == "quiz" else humor.Riddle({"id": "x"}, 0)
        plan = modes.enter(conn, conn.services, humor.RiddleMove(mode), mode, who.resolve(conn, conn.services, text), text)
        modes.settle(conn, plan)
        return plan
    ask(conn, "Tizenöt éves vagyok.")
    assert not ask(conn, "Kvízezzünk!").listener.hard
    for said, hard, line in (("Nehezebbet!", True, "level.up.asks"), ("Nehezebbet!", True, "level.top"), ("Könnyebbet!", False, "level.down.asks"), ("Nehezebbet!", True, "level.up.asks")):
        plan = wish(said)
        assert (plan.listener.band["id"], plan.listener.hard) == ("14-16", hard) and level_said(plan, line), said
    ask(conn, "Tizenegy éves vagyok.")
    assert [wish("Nehezebbet!").listener.hard for _ in range(3)] == [False, True, True]
    assert level_said(wish("Nehezebbet!", "riddle"), "level.top")
    plan = wish("Könnyebbet!", "riddle")
    assert level_said(plan, "level.down.asks") and plan.listener.band["id"] == "10-13"
    ask(conn, "Negyven éves vagyok.")
    assert ask(conn, "Kvízezzünk!").listener.hard is None


def test_a_hard_quiz_draws_only_hard_questions(monkeypatch):
    items = [dict(item, hard=n < 2) for n, item in enumerate(quiz.pool(kids.band_for(15))[:8])]
    monkeypatch.setattr(quiz, "pool", lambda band: items)
    drawn = lambda hard: {quiz.start(SimpleNamespace(), kids.band_for(15), hard=hard)[1].item["id"] for _ in range(60)}  # noqa: E731
    hard = {item["id"] for item in items[:2]}
    assert drawn(True) == hard and not drawn(False) & hard and drawn(None) & hard and drawn(None) - hard
    items[:] = items[2:]
    assert drawn(True)  # None is left: any other one.


def test_a_wish_from_the_quiz_stays_true_in_a_board_game(conn):  # noqa: F811
    ask(conn, "Tizenkét éves vagyok.")
    conn.kids_level = ("10-13", 1)

    def wish(text):
        conn.active_riddle = games.Memory(over=True)
        plan = modes.enter(conn, conn.services, humor.RiddleMove("game", game=games.Request(wanted="memory")), "game", who.resolve(conn, conn.services, text), text)
        modes.settle(conn, plan)
        return plan
    assert level_said(wish("Nehezebbet!"), "level.top") and ask(conn, "Kvízezzünk!").listener.band["id"] == "14-16"  # Nothing is lost.
    plan = wish("Könnyebbet!")
    assert level_said(plan, "level.down") and plan.move.game.band["id"] == "7-9"


def test_somebody_new_starts_in_the_middle_again(conn):  # noqa: F811
    assert ask(conn, "Játsszunk amőbát!").move.game.band["id"] == "7-9"
    conn.kids_board_level = 1
    assert ask(conn, "Játsszunk amőbát!").move.game.band["id"] == "10-13"
    assert ask(conn, "Zsófi vagyok. Játsszunk amőbát!").move.game.band["id"] == "7-9" and conn.kids_board_level == 0


@pytest.mark.parametrize("viewer", [False, True])
@pytest.mark.parametrize("kind", BOARD)
def test_an_open_question_left_for_a_board_game_is_over(live, kind, viewer):  # noqa: F811
    real, b = live
    if viewer:
        b.subscribe()
    said = []
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: said.append(content_detail)
    real.chat("Kvízezzünk!")
    play(real)
    assert real.kids_question and ("Kivel játszom?" in shown(b)) == viewer
    real.chat(BOARD[kind])
    play(real)
    assert real.kids_question is None and "Kivel játszom?" not in shown(b)
    if not viewer:  # It says at once what it needs.
        assert isinstance(real.active_riddle, games.Offer) and real.active_riddle.waits.wanted == kind and "tábl" in said[-1].lower()
        return
    real.chat("B2" if kind == "tictactoe" else "Öt")
    assert real.active_riddle.kind == kind and (real.active_riddle.cells[4] == "X" if kind == "tictactoe" else real.active_riddle.shown == (4,))


def test_the_board_asks_for_nobody(live):  # noqa: F811
    real, b = live
    b.subscribe()
    titles = []
    with patch.object(boards, "publish", side_effect=lambda conn, ops: titles.append(str(ops))):
        real.chat("Játsszunk amőbát!")
        play(real)
    assert titles and "Kivel játszom" not in "".join(titles) and "Amőba" in titles[-1]


# --- Tic-tac-toe -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, cell", [
    ("B2-re teszek", "B2"), ("A 2", "A2"), ("bé kettő", "B2"), ("C egyre!", "C1"), ("b hármasra", "B3"), ("Középre", "B2"), ("A jobb felső sarokba!", "C1"),
    ("bal oldalra középre", "A2"), ("felülre középre", "B1"), ("a kettőre", "A2"), ("a kettesre", None), ("b kettesre", "B2"), ("B2 és C3", None), ("Hány óra van?", None), ("Kapcsold fel a B2-t!", None), ("Bálint", None)])
def test_place(text, cell):
    index = games.place(text)
    assert (None if index is None else games.cell_name(index)) == cell


def test_the_page_gets_the_names_and_the_word_to_draw_headers():
    grid = games.ops(games.TicTacToe(cells=("X",) + (None,) * 7 + ("O",)))[-1]
    assert grid["headers"] is True and grid["cells"] == ["X", "B1", "C1", "A2", "B2", "C2", "A3", "B3", "O"] and grid["marked"] == [0, 8]
    assert "headers" not in games.ops(fresh("memory").game)[-1]


def test_tictactoe_ends_and_counts_right():
    game = games.TicTacToe(band=TEEN, cells=("X", "X", None, "O", "O", None, None, None, None))
    won = games.route(game, "C1")
    assert won.action == "game_won" and won.game.over and won.game.cells[2] == "X" and won.game.cells.count("O") == 2
    lost = games.route(game, "A3")
    assert lost.action == "game_lost" and games.winner(lost.game.cells) == "O"
    taken = games.route(game, "A1")
    assert taken.action == "game_unclear" and taken.game.cells == game.cells
    again = games.route(won.game, "Igen, még egyet!")
    assert again.action == "game" and again.game.robot_first
    assert games.route(won.game, "Nem, köszi.").action == "game_end" and games.route(won.game, "Milyen idő lesz?").action == "ordinary"


NEAR = (None, "X", "X", "O", "O", None, "X", None, None)  # The robot could win at C2.


def test_against_a_small_child_the_robot_wins_only_with_the_last_square():
    won = lambda age, **kw: any(games.winner(games._put(NEAR, games.reply(NEAR, kids.band_for(age), random.Random(n), **kw), "O")) == "O" for n in range(100))  # noqa: E731
    assert not won(5) and won(8) and won(12) and not won(8, gentle=True)
    last = ("X", "O", "X", "X", "O", "X", "O", None, "O")
    assert games.reply(last, SMALL, random.Random(1)) == 7


def test_the_robot_holds_back_from_an_unknown_child_until_a_round_went_well(conn):  # noqa: F811
    def gentle(text="Játsszunk amőbát!"):
        ask(conn, text)
        request = modes.route(conn, "Játsszunk amőbát!", None, humor.current_move(conn, "Játsszunk amőbát!")).move.game
        game = games.start(conn, request, True)[0].game
        return game.band["id"], games.holds_back(game)

    def finish(cells, move):
        conn.active_riddle = games.TicTacToe(band=kids.band_for(8), age_unknown=True, cells=cells)
        action = ask(conn, move).move.action
        conn.active_riddle = None
        return action
    assert gentle() == ("7-9", True)
    assert finish(("O", "O", "X", "X", "O", "O", "X", None, None), "B3") == "game_lost" and gentle() == ("7-9", True)
    assert finish(("X", "X", None, "O", "O", None, None, None, None), "C1") == "game_won" and gentle() == ("7-9", False)
    assert gentle("Zsófi vagyok. Játsszunk amőbát!") == ("7-9", True)  # Somebody new.
    assert finish(("X", "O", "X", "X", "O", "O", "O", "X", None), "C3") == "game_draw" and gentle() == ("7-9", False)
    assert gentle("Nyolc éves vagyok. Játsszunk amőbát!") == ("7-9", False)
    assert gentle("Öt éves vagyok. Játsszunk amőbát!") == ("4-6", True)


@pytest.mark.parametrize("band, key", [(SMALL, "ttt.lost.small"), (kids.band_for(8), "ttt.lost")])
def test_a_lost_round_ends_kindly_and_offers_another(band, key):
    # Only the last square is left for the robot, and it completes its three.
    lost = games.route(games.TicTacToe(band=band, cells=("O", "O", "X", "X", "O", "O", "X", None, None)), "B3")
    assert lost.action == "game_lost" and one_of(lost.text, key) and any(lost.text.endswith(line) for line in lines.catalog()["game.again"])


def test_a_wish_for_harder_ends_holding_back(conn):  # noqa: F811
    def wish(text):
        conn.active_riddle = games.TicTacToe(over=True)
        plan = modes.enter(conn, conn.services, humor.RiddleMove("game", game=games.Request(wanted="tictactoe")), "game", who.resolve(conn, conn.services, text), text)
        modes.settle(conn, plan)
        game = games.start(conn, plan.move.game, True)[0].game
        return game.band["id"], games.holds_back(game)
    ask(conn, BOARD["tictactoe"])
    assert [wish(text) for text in ("Könnyebbet!", "Nehezebbet!", "Könnyebbet!", "Nehezebbet!", "Nehezebbet!", "Könnyebbet!")] == [
        ("4-6", True), ("7-9", False), ("4-6", True), ("7-9", False), ("10-13", False), ("7-9", False)]


@pytest.mark.parametrize("age", [5, 8, 12, 15])
def test_tictactoe_always_finishes(age):
    rng = random.Random(age)
    for first in (False, True):
        for _ in range(100):
            game = fresh("tictactoe", kids.band_for(age), robot_first=first).game
            while not game.over:
                free = rng.choice([i for i, c in enumerate(game.cells) if not c])
                game = games.route(game, games.cell_name(free), rng=rng).game
                board.Scene().apply(games.ops(game))
            assert abs(game.cells.count("X") - game.cells.count("O")) <= 1


# --- Memory ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, cards", [
    ("Kettő és öt", [2, 5]), ("A kettest és az ötöst!", [2, 5]), ("25", [2, 5]), ("2, 5", [2, 5]), ("Hát, a hatos", [6]), ("nyolcas meg a harmadik", [8, 3]),
    ("Hármat és hatot", [3, 6]), ("3-at és 5-öt", [3, 5]), ("a 12-est", [12]), ("a 4-es meg a 2-es", [4, 2]), ("Mi az?", None), ("Állíts be öt perces időzítőt!", None)])
def test_cards(text, cards):
    assert games.cards_said(text, 8) == cards


def test_memory_round():
    game = games.Memory(band=SMALL, cards=("🍎", "🐶", "🍎", "🐶"))
    miss = games.route(game, "Egy és kettő")
    assert one_of(miss.text, "memory.miss.teach") and miss.game.shown == (0, 1) and miss.game.tries == 1
    assert games.ops(miss.game)[-1]["cells"] == ["🍎", "🐶", "3", "4"]
    one = games.route(miss.game, "Hármas")
    assert one.game.shown == (2,) and games.ops(one.game)[-1]["cells"] == ["1", "2", "🍎", "4"]
    pair = games.route(one.game, "Az egyes!")
    assert one_of(pair.text, "memory.pair", "memory.recall") and one_of(pair.text, "memory.last") and pair.game.found == {0, 2}
    for text in ("Egyes és kettes", "Kilenc és tíz", "Kettő és kettő", "Kettő, négy, öt"):
        assert games.route(pair.game, text).action == "game_unclear" and games.route(pair.game, text).game.found == {0, 2}
    done = games.route(pair.game, "Kettő és négy")
    assert done.action == "game_won" and one_of(done.text, "memory.won.quick") and one_of(done.text, "game.again") and done.game.over


@pytest.mark.parametrize("age, count", [(5, 6), (8, 8), (12, 12)])
def test_memory_board_hides_the_cards(age, count):
    move = fresh("memory", kids.band_for(age))
    cells = games.ops(move.game)[-1]["cells"]
    assert cells == [str(i + 1) for i in range(count)] and all(move.game.cards.count(c) == 2 for c in move.game.cards)
    board.Scene().apply(games.ops(move.game))


# --- Word guessing -----------------------------------------------------------------------------------------------------

def test_words_are_valid_and_never_named_too_early():
    words = library.everything("word")
    for band in kids.data()["bands"]:
        assert len([w for w in library.active("word") if w["band"] == band["id"]]) >= 15
    for word in words:
        band = next(b for b in kids.data()["bands"] if b["id"] == word["band"])
        game = games.WordGame(band=band, word=word, riddle=games._word_riddle(word, band, lines.Lines()))
        item = game.riddle.item
        assert not humor.names_answer(item, " ".join([item["question"], *item["hints"][:2]])), word["word"]
        assert games.route(game, word["word"].capitalize() + "!").action == "game_won"
        for given in range(4):
            picture = games.ops(games.replace(game, riddle=games.replace(game.riddle, hints_given=given)))
            assert word["word"].upper() not in picture[-1]["text"].replace(" ", "")
            board.Scene().apply(picture)


def test_word_misses_bring_clues_then_the_answer():
    game, texts = word_game(), []
    for guess in ("Tehén", "Liba", "Hattyú", "Béka"):
        move = games.route(game, guess)
        texts.append(move.text)
        game = move.game
    assert "Lapos" in texts[0] and "háp" in texts[1] and "Így kezdődik: ka." in texts[2] and "kacsa" in texts[3]
    assert game.over and not any("kacsa" in t for t in texts[:3])


def test_word_letters():
    game = word_game(TEEN)
    assert games.split(WORD) == ["k", "a", "cs", "a"] and "négy betűs" in game.riddle.item["question"]
    move = games.route(game, "Van benne A betű?")
    assert "második és negyedik" in move.text and games.ops(move.game)[-1]["text"] == "_ A _ A"
    small = games.route(word_game(), "Van benne A betű?").text
    assert small in [line.format(letter="A") for line in lines.catalog()["word.letter.yes.small"]]
    assert games.route(game, "Van benne cé?").text in [line.format(letter="C") for line in lines.catalog()["word.letter.no"]]
    for letter in ("ká", "csé"):
        move = games.route(move.game, f"Van benne {letter}?")
    assert move.action == "game_won" and "kacsa" in move.text
    assert games.route(game, "Feladom!").action == "game_reveal" and games.route(game, "Segíts!").action == "game_hint"


# --- All games ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["tictactoe", "memory", "word"])
def test_other_requests_leave_the_game(kind):
    game = word_game() if kind == "word" else fresh(kind).game
    for text in ("Hány óra van?", "Kapcsold fel a lámpát!", "Mesélj egy mesét!", "Stop"):
        assert (games.route(game, text).action, games.route(game, text).talk) == ("ordinary", text != "Stop"), text
    assert games.route(game, "Hagyjuk abba!").action == games.route(game, "Kilépés.").action == "game_end"
    assert games.route(game, "Feladom!").action == ("game_reveal" if kind == "word" else "game_end")
    assert games.route(game, "Mondj egy viccet!").action == "tell_joke"
    assert games.route(game, "Várj, gondolkodom.").game is not None
    if kind != "word":
        for _ in range(games.MAX_UNCLEAR):
            move = games.route(game, "Brekeke.")
            assert move.action == "game_unclear" and move.talk
            game = move.game
        assert games.route(game, "Brekeke.").action == "ordinary" and games.route(game, "Brekeke.").talk


def test_game_through_the_chat(live):  # noqa: F811
    real, b = live
    real.kids_asked, said = True, []
    b.subscribe()
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: said.append(content_detail)
    real.chat("Játsszunk amőbát!")
    assert real.active_riddle is None and "B2" not in shown(b)
    play(real)
    assert isinstance(real.active_riddle, games.TicTacToe) and "B2" in shown(b)
    real.chat("B2-re teszek.")
    assert one_of(said[-1], "ttt.put.small") and one_of(said[-1], "ttt.turn.teach.small") and real.active_riddle.cells[4] == "X"
    play(real)
    assert '"X"' in shown(b) and '"O"' in shown(b)
    real.llm.response_with_functions.assert_not_called()
    real.chat("Játsszunk memóriát!")
    play(real)
    assert isinstance(real.active_riddle, games.Memory)


def test_admin_lists_words_and_games(conn):  # noqa: F811
    rows = admin.items(conn.services, {"mode": "game", "band": "7-9"})
    assert rows and {"word", "clues", "category"} <= rows[0].keys()
    found = {}
    for move, item in (("game_won", "tictactoe"), ("game", "tictactoe"), ("game_reveal", rows[0]["id"])):
        row = dict(id="1", session_id="s", ts="1", household="", user="x", kids=dict(mode="game", move=move, item=item, source="said", age=8))
        admin._session(row, {r["id"]: r for r in library.listed("word")}, found)
    for item, band, said in (("memory", "7-9", admin.UNKNOWN_BOARD), ("tictactoe", "10-13", admin.UNKNOWN_BOARD), ("tictactoe", "4-6", "nem ismert"),
                             (rows[0]["id"], "4-6", admin.SOURCES[who.UNKNOWN])):
        one = {}
        admin._session(dict(row, kids=dict(mode="game", move="game", item=item, source="unknown", age=None, band=band)), {}, one)
        assert next(iter(one.values()))["ages"][0]["source"] == said
    assert next(iter(found.values()))["items"] == [f"{rows[0]['word']}: nem találta ki", "Amőba", "Amőba: a gyerek nyert"]


# --- Follow-ups of the stage 1 review ----------------------------------------------------------------------------------

@pytest.mark.parametrize("reply, resumes", [("Bence.", True), ("Zsófi!", True), ("Pizza.", False), ("Tényleg.", False), ("Pizza vagyok.", False)])
def test_only_a_real_name_is_an_answer(conn, reply, resumes):  # noqa: F811
    ask(conn, "Mondj egy találós kérdést!")
    assert (ask(conn, reply).move.action == "ask_age") == resumes


def test_family_name_resumes_even_when_rare(conn):  # noqa: F811
    conn.services.family.remember(conn.voice_household, "Zabolcs", age=8, source="introduced")
    ask(conn, "Mondj egy találós kérdést!")
    assert ask(conn, "Zabolcs.").move.action == "get_riddle"


def test_modes_off_keep_the_first_riddles(conn):  # noqa: F811
    conn.config = {"kids": {"enabled": False}}
    with patch.object(humor, "_identity", return_value=("", None)):
        ids = {humor.pick(conn, "riddles", rng=random.Random(i))[0]["id"] for i in range(300)}
    assert max(ids) <= "r0250"
    assert ask(conn, "Játsszunk amőbát!").move.action == "ordinary"


def test_damaged_topics_leave_the_subjects(monkeypatch):
    monkeypatch.setattr(library, "active", lambda kind: [])
    subjects = catalog._subjects()
    assert list(subjects) == list(catalog.SUBJECTS) and all(all(s["topics"].values()) for s in subjects.values())
    assert who.age_from_grade(3) == 9 and modes.games is games
