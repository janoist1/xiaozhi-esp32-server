"""Spoken games of the children's modes. No provider, robot or network."""
import random
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core import board, kids
from core.admin import kids as admin
from core.kids import boards, games, library, lines, listener as who, modes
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
    assert ask(conn, "Játsszunk amőbát!").move.action == "ask_age"
    plan = ask(conn, "Nyolc éves vagyok.")
    assert plan.move.action == "game" and plan.move.game.wanted == "tictactoe" and plan.move.game.band["id"] == "7-9"
    assert ask(conn, "Játsszunk memóriát!").move.game.band["id"] == "7-9"


def test_board_games_need_a_viewer():
    for kind in (games.MEMORY, games.TICTACTOE):
        move, commit = games.start(SimpleNamespace(), games.Request(band=SMALL, wanted=kind), False)
        assert commit is None and any(line in move.text for line in lines.catalog()[f"board.need.{kind}"])
        assert games.route(move.game, "Jó, játsszuk azt!").action in ("game", "ordinary")
        assert games.route(move.game, "Igen!").game.wanted == "word"


# --- Tic-tac-toe -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, cell", [
    ("B2-re teszek", "B2"), ("A 2", "A2"), ("bé kettő", "B2"), ("C egyre!", "C1"), ("b hármasra", "B3"), ("Középre", "B2"), ("A jobb felső sarokba!", "C1"),
    ("bal oldalra középre", "A2"), ("felülre középre", "B1"), ("a kettőre", "A2"), ("a kettesre", None), ("b kettesre", "B2"), ("B2 és C3", None), ("Hány óra van?", None), ("Kapcsold fel a B2-t!", None), ("Bálint", None)])
def test_place(text, cell):
    index = games.place(text)
    assert (None if index is None else games.cell_name(index)) == cell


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
    assert one_of(said[-1], "ttt.put") and one_of(said[-1], "ttt.turn.teach") and real.active_riddle.cells[4] == "X"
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
