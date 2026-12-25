"""Chess by voice, played through the server's own turn against a fake chess service. No provider, robot or engine."""
import asyncio
import importlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from core import early_start
from core.kids import chess, chess_moves, games, lines, patience, state
from core.providers.asr import turn_end
from core.utils import humor
from tests.chess_fake import Service, position
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import borders, play, shown, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import conn, live  # noqa: F401 (fixtures)


def has(text, key):
    return any(re.search(re.sub(r"\\{\w+\\}", ".+", re.escape(line)), text) for line in lines.catalog()[key])


@pytest.fixture
def service():
    found = Service()
    yield found
    found.close()


@pytest.fixture
def table(talk, service, tmp_path, monkeypatch):  # noqa: F811
    """A robot with chess, and say(): one turn whose reply is heard. Returns what the robot said."""
    real, b, say = talk
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(chess, "store", chess.Store())
    monkeypatch.setattr(chess, "_REST", 4)  # The recorded games are short.
    monkeypatch.setattr("time.sleep", lambda s: None)
    importlib.import_module("plugins_func.functions.chess")
    real.config["chess"] = {"url": service.url}
    real.executor = ThreadPoolExecutor(1)
    real.func_handler.tool_manager.refresh_tools()

    def one(text, *answers, heard=True):
        say(text, *answers)
        if heard:
            play(real)
        return " ".join(real.said)
    one.real, one.board, one.service = real, b, service
    yield one
    real.executor.shutdown()


def again(table):
    """The same robot after a restart of the server: nothing in memory, only the file."""
    real = table.real
    real.executor.submit(lambda: None).result()
    chess.store = chess.Store()
    real.active_riddle = real.last_humor = real.chess_key = real.chess_position = None
    asyncio.run(asyncio.to_thread(chess.restore, real))


def moves(table):
    return " ".join(table.real.active_riddle.match.moves)


def stored(table):
    device = chess._key(table.real)[0]
    return json.loads(open("data/chess.json", encoding="utf-8").read())[device]


def begin(table, *plays):
    table.service.plays[:] = plays
    assert has(table("Sakkozzunk!"), "chess.start.white")


# --- Nothing changes without it ------------------------------------------------------------------------------------------

def names(real):
    return [f["function"]["name"] for f in real.func_handler.get_functions()]


def test_without_an_address_there_is_nothing(table):
    real = table.real
    del real.config["chess"]
    real.func_handler.tool_manager.refresh_tools()
    assert not [name for name in names(real) if name.startswith("chess")]
    assert table("Sakkozzunk!", "Sakkozni nem tudok.") == "" and real.active_riddle is None and state.block(real) == ""
    assert not table.service.asked and not chess.wants(real, "Sakkozzunk!")


def test_without_a_game_only_the_start_is_offered(table):
    real = table.real
    assert [name for name in names(real) if name.startswith("chess")] == ["chess_start"]
    table("Mesélj magadról!", "Robi vagyok.")
    assert "chess" not in json.dumps(real.llm.response_with_functions.call_args.args[1]).lower()
    begin(table)
    assert set(chess.TOOLS) < set(names(real))


def test_a_demo_gets_no_chess():
    from core.agent_policy import AgentPolicy

    assert not AgentPolicy(demo=True).allows("server_plugin", "chess_start") and AgentPolicy().allows("server_plugin", "chess_move")


# --- Whole games ---------------------------------------------------------------------------------------------------------

def test_a_whole_game_with_a_move_taken_back_a_reconnect_and_the_review(table):
    begin(table, "e7e5", "b8c6", "g8f6")
    assert "e5-re" in table("Gyalog e négy!") and moves(table) == "e2e4 e7e5"
    assert not table.real.llm.response_with_functions.called and borders(table.real) == ["FIRST", "LAST"]
    table.service.plays[:0] = ["e7e5"]
    assert has(table("Visszavonom!"), "chess.undo.two") and moves(table) == ""
    assert "Gyaloggal e5-re" in table("e 4")
    assert table("Vezér há öt.").startswith("Huszárral c6-ra")
    again(table)
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6" and stored(table)["moves"] == moves(table)
    assert table("Futóval cé négyre lépek", "-").startswith("Huszárral f6-ra")
    table.service.kinds = {"h5f7": "best", "g8f6": "blunder"}
    table.service.turning = [5]
    end = table("A vezér üti a gyalogot ef hétre.")
    assert has(end, "chess.won") and "vezérrel f7-re léptél" in end and "huszárral f6-ra léptem" in end and has(end, "chess.stronger") and has(end, "game.again")
    assert borders(table.real) == ["FIRST", "LAST"] and stored(table)["state"] == "over" and stored(table)["result"] == "won"
    assert patience.situation(table.real) == "yes_no"
    table.service.plays[:] = []
    assert has(table("Igen!"), "chess.start.white") and moves(table) == "" and table.real.active_riddle.match.level == 1


def test_the_robot_begins_and_wins(table):
    table.service.plays[:] = ["e2e4", "g1f3"]
    said = table("Sakkozzunk, én leszek a fekete!")
    assert has(said, "chess.start.black") and "Gyaloggal e4-re" in said and moves(table) == "e2e4"
    assert has(table("Vedd vissza!"), "chess.undo.none") and moves(table) == "e2e4"
    assert "Huszárral f3-ra" in table("e öt") and moves(table) == "e2e4 e7e5 g1f3"
    assert has(table("vissza"), "chess.undo.two") and moves(table) == "e2e4"


def test_losing_stays_kind_and_one_half_move_is_taken_back_after_the_end(table):
    begin(table, "e7e5", "d8h4")
    table("f három")
    end = table("gé négy")
    assert "Vezérrel h4-re" in end and has(end, "chess.lost") and not has(end, "chess.stronger")
    assert has(table("Visszavonom az utolsó lépésem!"), "chess.undo.two") and moves(table) == "f2f3 e7e5" and not table.real.active_riddle.over
    table.service.plays[:] = ["e7e5", "b8c6", "g8f6"]
    table("Kezdjünk új sakkjátszmát!")
    for text in ("e4", "vezér h5", "futó c4", "vezér üti f7"):
        table(text, "-")
    assert stored(table)["result"] == "won"
    assert has(table("Vissza!"), "chess.undo.one") and moves(table) == "e2e4 e7e5 d1h5 b8c6 f1c4 g8f6" and stored(table)["state"] == "open"


@pytest.mark.parametrize("game, key", [
    ("e2e3 a7a5 d1h5 a8a6 h5a5 h7h5 h2h4 a6h6 a5c7 f7f6 c7d7 e8f7 d7b7 d8d3 b7b8 d3h7 b8c8 f7g6 c8e6", "stalemate"),
    ("g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8", "repetition")])
def test_draws(table, game, key):
    all_ = game.split()
    begin(table, *all_[1::2])
    for uci in all_[::2]:
        said = table(f"{uci[:2]} {uci[2:4]}", *["-"] * 2)
    assert has(said, f"chess.draw.{key}") and stored(table)["state"] == "over"


# --- The rules come from the service -------------------------------------------------------------------------------------

def test_a_move_that_is_not_possible(table):
    begin(table)
    before = table.real.active_riddle.match
    assert has(table("Huszár e négy"), "chess.bad") and has(table("király e kettő"), "chess.bad.own") and has(table("gyalog üti"), "chess.bad.takes")
    assert has(table("sánc"), "chess.bad.castle") and has(table("nagy sánc"), "chess.bad.castle") and has(table("e hét"), "chess.bad.any")
    assert moves(table) == "" and before.moves == () and not table.real.llm.response_with_functions.called


def play_to(table, line):
    """Put a stored game into place."""
    begin(table)
    key, before = table.real.chess_key, chess.store.peek(table.real.chess_key)
    chess.store.swap(key, before, chess.replace(before, moves=tuple(line.split())))


def test_in_check_the_reason_is_told(table):
    play_to(table, "f2f3 e7e5 a2a3 d8h4")
    assert has(table("e négy"), "chess.bad.check")
    assert has(table("Hol tartunk?"), "chess.check")


BOTH = "d2d4 d7d5 b1c3 b8c6 c1f4 c8f5 d1d2 d8d7 g1f3 g8f6 e2e3 e7e6 f1e2 f8e7"


@pytest.mark.parametrize("said, uci, back, robot_", [("kis sánc", "e1g1", "e8c8", "long"), ("Hosszú sánc!", "e1c1", "e8g8", "short"), ("Sáncolok.", "e1g1", "e8c8", "long")])
def test_castling(table, said, uci, back, robot_):
    play_to(table, BOTH)
    table.service.plays[:] = [back]
    if said == "Sáncolok.":
        assert has(table(said), "chess.which.castle")
        said = "a rövidre"
    assert has(table(said, "-"), f"chess.castle.{robot_}") and moves(table) == f"{BOTH} {uci} {back}"
    assert has(table("Hol tartunk?"), f"chess.last.castle.{robot_}")


def test_a_piece_that_cannot_move_is_not_asked_where_it_goes(table):
    begin(table)
    assert has(table("Bástya!"), "chess.bad.stuck") and moves(table) == ""
    assert has(table("Huszár!"), "chess.where")


def test_in_check_a_piece_that_cannot_help_hears_why(table):
    begin(table)
    checked = {**position("e2e4 e7e5".split()), "check": True}
    checked["legal"] = [m for m in checked["legal"] if m["piece"] == "k"]
    with patch.object(chess, "_position", return_value=checked):
        assert has(table("Bástya!"), "chess.bad.check")


@pytest.mark.parametrize("said", ["en passant", "gyalog üti", "menet közben ütöm", "e öt d hat"])
def test_en_passant(table, said):
    play_to(table, "e2e4 a7a6 e4e5 d7d5")
    table.service.plays[:] = ["c7d6"]
    assert "leütöm a gyalogodat, és d6-ra lépek" in table(said, "-")
    assert "Legutóbb gyaloggal c7-ről leütöttem a gyalogodat, és d6-ra léptem." in table("Hol tartunk?")


PROMOTES = "a2a4 b7b5 a4b5 a7a6 b5a6 c8b7 a6b7 h7h6"


def test_a_promotion_is_asked_for_and_the_wrong_answers_change_nothing(table):
    play_to(table, PROMOTES)
    table.service.plays[:] = ["h6h5"]
    assert has(table("gyalog üti a bástyát"), "chess.promote") and moves(table) == PROMOTES
    assert patience.settled(table.real, "Huszárt") == "move"
    table("Nem is tudom, melyik a jó?", "Gondold meg nyugodtan!")
    again(table)
    assert has(table("Mi a helyzet?"), "chess.promote")
    table("Huszárt kérek!", "-")
    assert moves(table) == f"{PROMOTES} b7a8n h6h5"


def test_a_promotion_in_one_sentence_or_another_move_while_the_robot_waits(table):
    play_to(table, PROMOTES)
    table.service.plays[:] = ["h6h5"]
    table("a nyolcra lépek, vezért kérek", "-")
    assert moves(table) == f"{PROMOTES} b7a8q h6h5"
    play_to_again = chess.replace(chess.store.peek(table.real.chess_key), moves=tuple(PROMOTES.split()))
    chess.store.swap(table.real.chess_key, chess.store.peek(table.real.chess_key), play_to_again)
    table("gyalog a nyolc")
    table.service.plays[:] = ["e7e5"]
    table("Inkább gyalog e négy!", "-")
    assert moves(table) == f"{PROMOTES} e2e4 e7e5" and not table.real.active_riddle.match.asked


# --- What was meant ------------------------------------------------------------------------------------------------------

def test_two_knights_fit(table):
    play_to(table, "d2d4 d7d5 g1f3 g8f6")
    table.service.plays[:] = ["b8c6"]
    said = table("Huszár dé kettő")
    assert has(said, "chess.which.from") and "b1-ről vagy f3-ról" in said
    table("A bé egyes.", "-")
    assert moves(table) == "d2d4 d7d5 g1f3 g8f6 b1d2 b8c6"


def test_two_pawns_can_take(table):
    play_to(table, "c2c4 d7d5 e2e4 a7a6")
    table.service.plays[:] = ["e7e6"]
    assert "c4-ről vagy e4-ről" in table("A gyalog üti!")
    table("az e", "-")
    assert moves(table) == "c2c4 d7d5 e2e4 a7a6 e4d5 e7e6"


def test_a_piece_first_and_its_square_later(table):
    begin(table, "g8f6")
    assert has(table("Huszár"), "chess.where")
    table("ef három")
    assert moves(table) == "g1f3 g8f6"


@pytest.mark.parametrize("text, found", [
    ("e4", "e2e4"), ("e 4", "e2e4"), ("é négy", "e2e4"), ("E négyre.", "e2e4"), ("ehárom", "e2e3"), ("há három", "h2h3"), ("bé négy", "b2b4"), ("pé négy", "b2b4"), ("cé három", "c2c3"),
    ("dé négy", "d2d4"), ("gé három", "g2g3"), ("a négy", "a2a4"), ("huszár f3", "g1f3"), ("Huszárral f3-ra!", "g1f3"), ("huszár ef három", "g1f3"), ("Ló cé háromra", "b1c3"),
    ("e kettő e négy", "e2e4"), ("e kettőről e négyre", "e2e4"), ("Hát, legyen a huszár f három.", "g1f3"), ("E2-E4", "e2e4"), ("e négy, nem, e három!", "e2e3"), ("A lovammal lépek ef háromra", "g1f3"),
    ("Várj, a paraszt e négyre!", "e2e4")])
def test_spoken_moves(text, found):
    fits = chess_moves.fits(chess_moves.read(text), position(())["legal"])
    assert [m["uci"] for m in fits] == [found]


@pytest.mark.parametrize("text", [
    "Láttam egy huszárt.", "Egy huszár van a polcon", "Nem tudok sakkozni", "Hogy lép a huszár?", "Miért ütötted le a gyalogomat?", "Ha öt perc múlva jön anya", "Hat éves vagyok.", "A király meghalt",
    "Van két futóm", "Mit lépjek?", "e négy vagy e három", "Ma futottam az iskolában", "Fáj a hasam", "A hegyen voltunk", "Sakk", "Jó ötlet volt!", "", "Szép ez a ló", "Ne lépj oda!",
    "Hol van a vezérem?", "A gyalogok csak előre mennek", "Kettő meg kettő az négy"])
def test_ordinary_talk_is_no_move(text):
    said = chess_moves.read(text)
    assert said is None or not said.complete


def test_talk_goes_to_the_model_with_the_state_and_the_game_stays(table):
    begin(table, "e7e5")
    table("e4")
    table("Láttam egy huszárt a múzeumban!", "De jó, milyen volt?")
    asked = json.dumps(table.real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    assert "A game of chess is open" in asked and "pawn e4" in asked and moves(table) == "e2e4 e7e5"
    with patch.object(time, "time", return_value=time.time() + 1500), patch.object(time, "monotonic", return_value=time.monotonic() + 1500):
        assert state.open_game(table.real)  # Not after five minutes, like the other games.


def test_long_silence_ends_nothing(table):
    begin(table, "e7e5", "b8c6")
    table("e4")
    later = time.time() + 86400
    with patch.object(time, "time", return_value=later), patch.object(time, "monotonic", return_value=time.monotonic() + 86400):
        table("Szia!", "Szia!")
        assert table.real.active_riddle is None and stored(table)["state"] == "open"
        assert table.real.func_handler and "chess_move" not in names(table.real)
        said = table("Folytassuk a sakkot!")
        assert has(said, "chess.resume") and "gyaloggal e5-re léptem" in said and moves(table) == "e2e4 e7e5"
        table("vezér h5")
        assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


def test_the_robot_is_not_pressing_and_remembers_what_was_asked(table):
    begin(table, "e7e5")
    assert has(table("Várj, gondolkodom!"), "game.wait") and has(table("Ne segíts!"), "chess.nohelp")
    table("e4")
    assert "Ne segíts!" in table.real.active_riddle.match.requests and "Ne segíts!" in state.block(table.real)
    assert has(table("Játssz erősebben!"), "chess.level.up") and table.real.active_riddle.match.level == 2
    assert has(table("Könnyebbet kérek!"), "chess.level.down") and has(table("Játssz gyengébben!"), "chess.level.bottom")
    table("Ez nehéz.", "Ügyes vagy!")
    assert table.real.active_riddle.match.level == 1


def test_after_a_win_stronger_means_one_level_up(table):
    begin(table, "e7e5", "b8c6", "g8f6")
    for text in ("e4", "vezér h5", "futó c4", "vezér üti f7"):
        table(text, "-")
    said = table("Játssz erősebben!")
    assert has(said, "chess.start.white") and table.real.active_riddle.match.level == 2
    table.service.plays[:] = ["e7e5"]
    table("e4")
    assert ("move", "e2e4", 2) in table.service.asked


def test_stopping_keeps_the_game(table):
    begin(table, "e7e5", "b8c6")
    table("e4")
    assert has(table("Hagyjuk abba!"), "chess.stop") and table.real.active_riddle is None and stored(table)["state"] == "paused"
    assert has(table("Sakkozzunk!"), "chess.unfinished")
    table("Folytassuk!")
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"
    table("abbahagyom")
    table("Játsszunk sakkot!")
    assert has(table("Újat!"), "chess.start.white") and moves(table) == ""


def test_giving_up_is_friendly(table):
    begin(table, "e7e5")
    table("e4")
    assert has(table("Feladom!"), "chess.resigned") and stored(table)["result"] == "resigned"
    assert has(table("Nem, köszi."), "game.end") and table.real.active_riddle is None


def test_another_game_in_between(table):
    begin(table, "e7e5", "b8c6")
    table("e4")
    table.real.kids_asked = True
    table("Kvízezzünk!")
    assert state.open_game(table.real).__class__.__name__ == "Quiz" and stored(table)["state"] == "open"
    table("Állj!")
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


# --- When something breaks -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("what", ["position", "move"])
def test_the_service_goes_away_and_comes_back(table, what):
    begin(table, "e7e5")
    before = stored(table)["moves"]
    table.service.down[what] = True
    assert has(table("e4"), "chess.away") and stored(table)["moves"] == before == moves(table)
    assert borders(table.real) == ["FIRST", "LAST"]
    table.service.down.clear()
    assert "e5-re" in table("e4")


def test_the_last_question_fails_after_the_robot_has_chosen(table):
    begin(table, "e7e5", "e7e5")
    asked = []

    def third(what):
        asked.append(what)
        if asked.count("position") == 2:
            table.service.down["position"] = 1
    table.service.before = third
    assert has(table("e4"), "chess.away") and moves(table) == ""
    table.service.before = None
    assert "e5-re" in table("e4") and moves(table) == "e2e4 e7e5"


def test_an_illegal_answer_of_the_service_is_not_played(table):
    begin(table, "e2e5")
    assert has(table("e4"), "chess.away") and moves(table) == ""


def test_no_service_at_the_start(table):
    table.service.close()
    assert has(table("Sakkozzunk!"), "chess.away.start") and table.real.active_riddle is None


def test_a_turn_that_is_cut_off_changes_nothing_or_everything(table):
    begin(table, "e7e5", "e7e5", "b8c6")
    table.service.before = lambda what: what == "move" and setattr(table.real, "client_abort", True)
    assert table("e4") == "" and moves(table) == "" and stored(table)["moves"] == ""
    table.service.before, table.real.client_abort = None, False
    table("e4", heard=False)  # Moved, but the button came before the first sound.
    assert moves(table) == "e2e4 e7e5"
    said = table("e4")
    assert has(said, "chess.unheard") and "gyaloggal e5-re léptem" in said and moves(table) == "e2e4 e7e5"
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


def test_two_connections_of_one_robot(table):
    """The game that the other connection has moved on is neither overwritten nor lost."""
    begin(table, "e7e5")
    key, before = table.real.chess_key, chess.store.peek(table.real.chess_key)
    other = chess.replace(before, moves=("d2d4", "d7d5"))
    table.service.before = lambda what: what == "move" and chess.store.swap(key, before, other)
    assert has(table("e4"), "chess.changed") and chess.store.peek(key) is other
    table.service.before = None
    assert moves(table) == "d2d4 d7d5"


def test_two_robots_never_meet(table, tmp_path):
    begin(table, "e7e5")
    table("e4")
    table.real.device_id, table.real.active_riddle, table.real.chess_key = "another", None, None
    table("Folytassuk a sakkot!", "Még nem sakkoztunk.")
    assert table.real.active_riddle is None and chess.store.peek(chess._key(table.real)) is None
    scoped = lambda home: NS(config=dict(table.real.config), device_id="d", scope=NS(device_id="d", path=lambda name: tmp_path / home / name, current=lambda: True,  # noqa: E731
                                                                                     policy=NS(demo=False, allows=lambda *a: True)))
    assert chess._key(scoped("one")) != chess._key(scoped("two"))


def test_a_damaged_file_costs_only_the_damaged_game(table):
    begin(table, "e7e5")
    table("e4")
    data = json.loads(open("data/chess.json", encoding="utf-8").read())
    data["broken"] = dict(data[table.real.device_id], moves="e2e4")
    open("data/chess.json", "w", encoding="utf-8").write(json.dumps(data))
    again(table)
    assert moves(table) == "e2e4 e7e5"
    open("data/chess.json", "w", encoding="utf-8").write("{")
    again(table)
    assert table.real.active_riddle is None


@pytest.mark.parametrize("ended, by_itself, idle, kept", [(True, False, 5, False), (True, True, 300, False), (True, True, 5, True), (False, False, 5, True)])
def test_a_game_left_behind_is_put_away(table, ended, by_itself, idle, kept):
    from core.kids import chess_board

    begin(table, "e7e5", "b8c6")
    table("e4")
    real, key = table.real, table.real.chess_key
    now = chess.store.peek(key)
    assert chess.store.swap(key, now, replace(now, moved=now.moved - idle))
    real.close_after_chat, real.slept_by_itself = ended, by_itself
    assert chess_board._put_away(real) is not kept
    assert (chess.store.peek(key).state == chess.OPEN) is kept and len(chess.store.peek(key).moves) == 2
    if not kept:
        real.active_riddle, real.close_after_chat = None, False
        assert chess.kept(real) is None
        table("Folytassuk a sakkot!")
        assert moves(table) == "e2e4 e7e5"


def test_a_wake_word_keeps_the_game(table):
    begin(table, "e7e5", "b8c6")
    table("e4")
    humor.retire(table.real)
    assert patience.settled(table.real, "vezér h öt") == "move"
    table("vezér h öt")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


# --- The model beside the game -------------------------------------------------------------------------------------------

def test_a_badly_heard_move_comes_through_the_model(table):
    begin(table, "e7e5", "b8c6")
    said = table("Izé, szóval a királynőt tenném az é négy, vagyis a gyalogot oda, hogy e négy!", [("chess_move", dict(move="gyalog e4"))])
    assert "e5-re" in said and moves(table) == "e2e4 e7e5" and table.real.llm.response_with_functions.call_count == 1 and borders(table.real) == ["FIRST", "LAST"]
    table("Mit javasolsz, mit lépjek?", [("chess_move", dict(move="vezér h5"))], "Nézd meg a futódat!")
    assert moves(table) == "e2e4 e7e5"  # Not a word of it was the child's.
    table("Hát azt hiszem, hogy a vezérem menjen oda há ötre légyszi.", [("start_mode", dict(kind="move", topic="vezér h öt"))])
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


def test_the_tools(table):
    real = table.real
    said = table("Szívesen sakkoznék egyet veled valamikor most!", [("chess_start", dict(level=4))])
    assert has(said, "chess.start.white") and real.active_riddle.match.level == 1  # Nobody asked for a strength.
    table.service.plays[:] = ["e7e5"]
    table("e4")
    table("Nekem az jó, ha lassan játszunk, és nem kapkodsz.", [("chess_set", dict(request="lassan játsszunk"))], "Rendben, ráérünk.")
    assert real.active_riddle.match.requests == ("lassan játsszunk",) and stored(table)["requests"] == ["lassan játsszunk"]
    table("Túl jó vagy nekem!", [("chess_set", dict(level=3))], "Ügyes vagy.")
    assert real.active_riddle.match.level == 1
    assert has(table("Jaj, elrontottam, azt nem úgy akartam!", [("chess_undo", {})]), "chess.undo.two") and moves(table) == ""
    assert has(table("Elfáradtam, menjünk inkább ki az udvarra!", [("chess_stop", {})]), "chess.stop") and real.active_riddle is None


def test_remarks_are_rare_and_each_knows_the_earlier_ones():
    conn, moves_ = NS(), tuple(f"m{n}" for n in range(60))

    def step(count):
        return chess.Step("Futóval d3-ra lépek.", None, chess.Match(moves=moves_[:count]), dict(san=["e4", "Bd3"]), remark=True)
    assert not chess.may_remark(conn, step(6)) and chess.may_remark(conn, step(8))
    assert chess.remarkable(conn, step(8), "mistake") and not chess.remarkable(conn, step(8), "good") and chess.remarkable(conn, step(14), "good")
    chess.remarked(conn, step(8), "Olajoznom kell a lovam!")
    assert not chess.may_remark(conn, step(14)) and chess.may_remark(conn, step(16)) and not chess.remarkable(conn, step(20), "good")
    assert "Olajoznom" in chess.note(conn, step(16), "good")
    new_game = replace(step(16), after=chess.Match(moves=("other", *moves_[1:16])))
    assert "Olajoznom" not in chess.note(conn, new_game, "good") and chess.may_remark(conn, new_game)


def test_a_remark_only_when_it_is_worth_it_and_never_a_move(table):
    begin(table, "e7e5", "b8c6")
    table.service.kinds = {"e2e4": "good", "d1h5": "mistake"}
    table("e4")
    assert not table.real.llm.response_with_functions.called
    said = table("vezér h5", "Bátor ez a vezér, tetszik!")
    assert said.endswith("Bátor ez a vezér, tetszik!") and len(table.real.said) == 2 and "mistake" in json.dumps(table.real.llm.response_with_functions.call_args.args[1])
    assert not [m for m in table.real.dialogue.dialogue if m.role == "assistant"]


@pytest.mark.parametrize("answer", ["-", "Legközelebb lépj e négyre!", "Legközelebb lépj e4-re!", "Vigyázz, mert leütöm!", "Mit szólsz hozzá?", [("chess_undo", {})], "x" * 200])
def test_a_remark_that_says_too_much_is_dropped(table, answer):
    begin(table, "e7e5", "b8c6")
    table.service.kinds = {"d1h5": "mistake"}
    table("e4")
    table("vezér h5", answer)
    assert len(table.real.said) == 1 and moves(table) == "e2e4 e7e5 d1h5 b8c6" and borders(table.real) == ["FIRST", "LAST"]


def test_a_late_or_broken_model_costs_only_the_remark(table, monkeypatch):
    begin(table, "e7e5", "b8c6")
    table.service.kinds = {"d1h5": "mistake"}
    monkeypatch.setattr(chess, "REMARK_SECONDS", 0.05)
    table("e4")
    late = threading.Event()
    table.real.llm.response_with_functions.side_effect = None

    def slow():
        late.wait(2)
        yield "Késő!", None
    with patch.object(table.real.executor, "submit", wraps=table.real.executor.submit):
        original = table.real.llm.response_with_functions
        table.real.llm.response_with_functions = lambda *a, **k: slow()
        table.real.said.clear(), table.real.queued.clear()

        async def run():
            table.real.loop = asyncio.get_running_loop()
            await asyncio.to_thread(table.real.chat, "vezér h5")
        asyncio.run(run())
        late.set()
        table.real.llm.response_with_functions = original
    assert len(table.real.said) == 1 and borders(table.real) == ["FIRST", "LAST"]


def test_quiet_means_quiet(table):
    begin(table, "e7e5", "b8c6", "g8f6")
    assert has(table("Csendben játsszunk!"), "chess.quiet")
    for text in ("e4", "vezér h5", "futó c4"):
        table(text)
    end = table("vezér üti f7")
    assert has(end, "chess.won") and not table.real.llm.response_with_functions.called
    assert not [a for a in table.service.asked if a[0] in ("judge", "review")]


def test_little_ones_hear_nothing_of_their_mistake(table):
    match = chess.Match(moves=tuple("e2e4 e7e5 d1h5 b8c6".split()), state="over", result="lost")
    rows = [dict(uci=u, san=s, kind=k, best=dict(uci="g1f3", san="Nf3")) for u, s, k in (
        ("e2e4", "e4", "best"), ("e7e5", "e5", "good"), ("d1h5", "Qh5", "mistake"), ("b8c6", "Nc6", "good"))]
    with patch.object(chess, "_little", return_value=False):
        said = chess._reviewed(table.real, match, dict(moves=rows, turning_points=[2]))
    assert "gyaloggal e4-re léptél" in said and "vezérrel h5-re léptél" in said and "huszárral f3-ra lépni" in said
    with patch.object(chess, "_little", return_value=True):
        said = chess._reviewed(table.real, match, dict(moves=rows, turning_points=[2]))
    assert "gyaloggal e4-re léptél" in said and "h5" not in said and "lépni" not in said


def test_no_praise_for_a_piece_given_away_or_the_move_before_the_mate(table):
    match = chess.Match(moves=tuple("e2e4 e7e5 b1c3 g8f6 a2a3 f6e4 c3e4 d8h4".split()), state="over", result="lost")
    rows = [dict(uci=u, san=s, kind="best" if n in (2, 0, 6) else "good", best=None) for n, (u, s) in enumerate(zip(match.moves, ("e4", "e5", "Nc3", "Nf6", "a3", "Nxe4", "Nxe4", "Qh4#")))]
    assert "huszárral c3-ra léptél" in chess._reviewed(table.real, match, dict(moves=rows, turning_points=[]))
    rows[2]["uci"], rows[3]["uci"] = "b1c3", "b4c3"
    assert "gyaloggal e4-re léptél" in chess._reviewed(table.real, match, dict(moves=rows, turning_points=[]))


# --- The recogniser, the board and the early start -----------------------------------------------------------------------

@pytest.mark.parametrize("text, wait", [("Huszár", 4500), ("huszár...", 4500), ("Huszár b", 4500), ("Huszár ef három", 900), ("e négy", 900), ("e kettő", 2500), ("Hát ööö", 4500),
                                        ("Láttam egy huszárt", 2500), ("Visszavonom", 600)])
def test_the_end_of_a_turn(table, text, wait):
    begin(table)
    settled = patience.settled(table.real, text)
    assert turn_end.turn_end_wait(text, patience.situation(table.real), settled)[0] == wait


def _wait(table, text):
    return turn_end.turn_end_wait(text, patience.situation(table.real), patience.settled(table.real, text))[0]


def test_an_old_game_does_not_slow_the_talk(table):
    """2026-12-25: after a wake word every sentence waited 2.5 s, because an earlier game was still open."""
    begin(table, "e7e5", "b8c6")
    table("e4")
    assert _wait(table, "Hány óra van?") == 2500
    humor.retire(table.real)
    assert table.real.active_riddle and _wait(table, "Hány óra van?") == 900
    assert (_wait(table, "Huszár ef három"), _wait(table, "Huszár")) == (900, 4500)  # A move still has its own time.
    table("Huszár f3")
    assert moves(table).endswith("b8c6") and _wait(table, "Hány óra van?") == 2500
    table("Hány óra van?", "Fél négy.")
    assert table.real.active_riddle and _wait(table, "És milyen idő lesz?") == 900
    again(table)
    assert table.real.active_riddle and _wait(table, "Hány óra van?") <= 900


@pytest.mark.parametrize("text, quick", [("Menj aludni!", True), ("Robi, menj aludni.", True), ("Jó éjt!", True), ("Menj aludni,", False), ("Szia!", False)])
def test_sleep_is_quick_in_a_game_and_without_one(table, text, quick):
    assert (_wait(table, text) == 600) is quick
    begin(table)
    assert (_wait(table, text) == 600) is quick


@pytest.mark.parametrize("text", ["Vissza!", "Visszavonom.", "Vissza szeretném vonni!", "Vedd vissza!", "Jaj, ezt visszavonom!", "Vegyük vissza az utolsó lépést!", "Visszavonhatom?", "Visszalépek egyet."])
def test_taking_back_in_many_words(table, text):
    begin(table, "e7e5")
    table("e4")
    assert has(table(text), "chess.undo.two") and moves(table) == ""


def test_what_the_loop_asks_reads_no_file(table):
    begin(table)
    with patch("builtins.open", side_effect=AssertionError), patch("pathlib.Path.read_text", side_effect=AssertionError), patch("requests.Session", side_effect=AssertionError):
        patience.settled(table.real, "huszár f3"), humor.retire(table.real), chess.wants(table.real, "Sakkozzunk!")
        assert "huszárral" in games.phrase_hints(table.real.active_riddle) and "f3" in games.phrase_hints(table.real.active_riddle)
        table.real.client_listen_mode = "auto"
        assert early_start.plain(table.real, "Mit csinálsz?") == "game"
        table.real.active_riddle = None
        assert early_start.plain(table.real, "Sakkozzunk!") == "routed"


def test_the_reminder_is_a_question_of_the_game(table):
    begin(table)
    assert games.reminder(table.real.active_riddle)() in lines.catalog()["chess.turn"]


@pytest.mark.parametrize("text, wanted", [
    ("Sakkozzunk!", ("", 0, "", False)), ("Játsszunk egy sakkot!", ("", 0, "", False)), ("Szeretnék sakkozni!", ("", 0, "", False)), ("Sakkozzunk, te kezdj!", ("b", 0, "", False)),
    ("Játsszunk sakkot, én leszek a fehér!", ("w", 0, "", False)), ("Sakkozzunk, te legyél a fehér!", ("b", 0, "", False)), ("Játsszunk egy új sakkjátszmát!", ("", 0, "", True)),
    ("Játsszunk egy könnyű sakkot!", ("", -1, "", False)), ("Sakkozzunk csendben!", ("", 0, "csendes", False)),
    ("Tudsz sakkozni?", None), ("Apával sakkoztam.", None), ("Ne sakkozzunk!", None), ("Sakkozzunk, ha hazajön apa!", None), ("Mi az a sakk?", None), ("Sakk!", None)])
def test_the_wish_to_play(table, text, wanted):
    found = chess.wants(table.real, text)
    assert (found and (found["colour"], found["step"], found["mode"], found["fresh"])) == wanted
