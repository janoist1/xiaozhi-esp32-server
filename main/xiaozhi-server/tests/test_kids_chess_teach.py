"""The modes "tanuló" and "dumás": hints, warnings, reasons and praise by voice and by tapping, against a fake chess service."""
import json
import re
from types import SimpleNamespace as NS

import pytest

from core import board, early_start
from core.kids import chess, chess_board, chess_teach, lines, patience, routines, state
from core.providers.asr import turn_end
from core.utils import hu_normalize
from tests.test_board_routes import isolated  # noqa: F401 (fixture)
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_chess import PROMOTES, again, begin, has, moves, play_to, service, stored, table  # noqa: F401 (fixtures)
from tests.test_kids_chess_board import pause, room, start  # noqa: F401 (fixture)
from tests.test_kids_entry import borders, play, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import conn, live  # noqa: F401 (fixtures)

QUEEN = dict(kind="piece", piece="q", at="h5", by=dict(piece="n", at="f6"))
FREE = dict(kind="takes", piece="p", at="a5", free=True)
LONG = "e2e3 a7a5 d1h5 a8a6 h5a5 h7h5 h2h4 a6h6 a5c7 f7f6 c7d7 e8f7 d7b7 d8d3 b7b8 d3h7 b8c8 f7g6 c8e6".split()


def sentences(text):
    return len(re.findall(r"[.!?…]+(?=\s|$)", text))


def match(table):  # noqa: F811
    return table.real.active_riddle.match


def learn(table, *plays):  # noqa: F811
    table.service.plays[:] = plays
    said = table("Taníts sakkozni!")
    assert has(said, "chess.start.white") and match(table).mode == "tanuló"
    return said


def asked(table, what):  # noqa: F811
    return [a for a in table.service.asked if a[0] == what]


# --- Beginning and ending ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, mode", [
    ("Tanítsál sakkozni!", "tanuló"), ("Taníts meg sakkozni!", "tanuló"), ("Tanuljunk sakkozni!", "tanuló"), ("Segíts tanulni sakkozni!", "tanuló"), ("Sakkozzunk tanuló módban!", "tanuló"),
    ("Szeretnék megtanulni sakkozni!", "tanuló"), ("Játsszunk sakkot dumás módban!", "dumás"), ("Sakkozzunk és dumáljunk közben!", "dumás"), ("Sakkozzunk csendben!", "csendes"), ("Sakkozzunk!", "")])
def test_a_wish_names_the_mode(table, text, mode):  # noqa: F811
    assert chess.wants(table.real, text)["mode"] == mode


@pytest.mark.parametrize("text", ["Tanuljunk angolul!", "Tanuló mód!", "Dumáljunk!", "Apa tanított sakkozni.", "Nem szeretnék sakkozni tanulni."])
def test_other_wishes_are_no_chess(table, text):  # noqa: F811
    assert not chess.answers(table.real, text)


def test_the_first_game_tells_what_is_different_and_it_stays_told(table):  # noqa: F811
    said = learn(table, "e7e5")
    assert has(said, "chess.learn.new") and has(said, "chess.learn.say.white") and match(table).level == 1
    table("e4")
    again(table)
    assert match(table).mode == "tanuló" and match(table).taught
    said = table("Kezdjünk új sakkjátszmát!")
    assert not has(said, "chess.learn.new") and match(table).mode == "normal"
    assert not has(table("Tanuló mód!"), "chess.learn.new") and match(table).mode == "tanuló"


@pytest.mark.parametrize("text, mode, key", [
    ("Tanuló mód!", "tanuló", "chess.learn"), ("Segíts tanulni!", "tanuló", "chess.learn"), ("Tanítsál közben!", "tanuló", "chess.learn"), ("Tanuljunk sakkozni!", "tanuló", "chess.learn"),
    ("Dumás mód!", "dumás", "chess.chatty"), ("Beszélgessünk közben sokat!", "dumás", "chess.chatty"), ("Dumáljunk!", "dumás", "chess.chatty"), ("Legyen csendes mód!", "csendes", "chess.quiet")])
def test_changing_in_a_game(table, text, mode, key):  # noqa: F811
    begin(table, "e7e5")
    table("e4")
    assert has(table(text), key) and match(table).mode == mode and moves(table) == "e2e4 e7e5" and stored(table)["mode"] == mode
    assert has(table("Normál mód!"), "chess.normal" if mode == "csendes" else "chess.normal.back") and match(table).mode == "normal"


def test_less_talk_step_by_step(table):  # noqa: F811
    begin(table)
    table("Dumás mód!")
    assert has(table("Kicsit kevesebbet beszélj!"), "chess.less") and match(table).mode == "normal"
    assert has(table("Beszélj kevesebbet!"), "chess.quiet") and match(table).mode == "csendes"
    table("Dumáljunk!")
    assert has(table("Ne beszélj annyit!"), "chess.less") and match(table).mode == "normal"


def test_the_level_is_the_lowest_when_learning_begins(table):  # noqa: F811
    begin(table, "e7e5")
    table("Játssz erősebben!"), table("Játssz erősebben!"), table("Feladom!"), table("Nem.")
    learn(table)
    assert match(table).level == 1
    table("Játssz erősebben!"), table("Feladom!")
    table("Igen!")
    assert match(table).level == 2 and match(table).mode == "tanuló"  # This was asked for while learning.


def test_an_unfinished_game_goes_on_in_the_mode_that_was_asked_for(table):  # noqa: F811
    begin(table, "e7e5")
    table("e4"), table("Hagyjuk abba!")
    assert has(table("Taníts sakkozni!"), "chess.unfinished")
    said = table("Folytassuk!")
    assert has(said, "chess.resume") and has(said, "chess.learn.new") and match(table).mode == "tanuló" and moves(table) == "e2e4 e7e5"


def test_the_tools_know_the_modes(table):  # noqa: F811
    table("Te, megtanítanál engem egyszer valamikor rendesen sakkozni?", [("chess_start", {})])
    assert match(table).mode == "tanuló"
    table("Szeretném, ha jó sokat mesélnél a bábuidról.", [("chess_set", dict(mode="dumás"))])
    assert match(table).mode == "dumás"
    offered = {f["function"]["name"]: json.dumps(f, ensure_ascii=False) for f in table.real.func_handler.get_functions()}
    assert "tanuló" in offered["chess_set"] and "tanuló" not in offered["chess_start"]  # That one is in every prompt.


# --- "Biztosan ezt szeretnéd lépni?" -------------------------------------------------------------------------------------

def doubtful(table, *plays):  # noqa: F811
    learn(table, "e7e5", *plays)
    table.service.risks = {"d1h5": QUEEN}
    table("e4")
    said = table("vezér h5")
    assert has(said, "chess.sure") and "a vezéredet" in said and "huszárommal" in said and moves(table) == "e2e4 e7e5"
    assert borders(table.real) == ["FIRST", "LAST"] and not has(said, "chess.move")


@pytest.mark.parametrize("answer", ["Igen!", "Biztos.", "Igen, biztosan ezt!", "vezér h5", "Vezérrel h5-re lépek!", "Akkor is ezt lépem!", "Persze!", "Lépd meg!"])
def test_a_yes_or_the_same_move_makes_it_once(table, answer):  # noqa: F811
    doubtful(table, "b8c6")
    assert "c6-ra" in table(answer) and moves(table) == "e2e4 e7e5 d1h5 b8c6" and not match(table).asked
    assert len(asked(table, "risk")) == 2


@pytest.mark.parametrize("answer", ["Nem!", "Vissza!", "Mégse!", "Jaj, nem!", "Visszavonom!", "Inkább mást lépek.", "Nem, ezt nem."])
def test_a_no_only_takes_back_what_was_never_made(table, answer):  # noqa: F811
    doubtful(table, "b8c6")
    assert has(table(answer), "chess.sure.no") and moves(table) == "e2e4 e7e5" and not match(table).asked
    table("huszár f3")
    assert moves(table) == "e2e4 e7e5 g1f3 b8c6"


def test_another_move_is_that_move_and_is_not_asked_about(table):  # noqa: F811
    doubtful(table, "b8c6")
    table.service.risks["g1f3"] = QUEEN
    table("Nem, inkább huszár f3!")
    assert moves(table) == "e2e4 e7e5 g1f3 b8c6"


def test_the_same_position_is_not_asked_about_twice(table):  # noqa: F811
    doubtful(table, "b8c6")
    table("Nem!"), table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"
    table("Visszavonom!")
    table.service.plays[:] = ["b8c6"]
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6" and len(asked(table, "risk")) == 2


def test_the_queen_and_the_game_are_worth_a_question_at_any_time_but_not_the_same_twice(table):  # noqa: F811
    learn(table, "e7e5", "b8c6", "g8f6", "f8c5", "e8g8")
    knight = dict(kind="piece", piece="n", at="f3", by=dict(piece="b", at="g4"))
    table.service.risks = {"g1f3": knight, "b1c3": knight, "a2a3": QUEEN, "h2h3": QUEEN}
    table("e4")
    assert has(table("huszár f3"), "chess.sure")
    table("Igen!")
    table("huszár c3")  # A knight again: it rests.
    assert moves(table) == "e2e4 e7e5 g1f3 b8c6 b1c3 g8f6"
    assert has(table("gyalog a3"), "chess.sure") and match(table).risk[0] == "q"
    table("Igen!"), table("gyalog h3")  # They know about the queen.
    assert moves(table).endswith("a2a3 f8c5 h2h3 e8g8")


def test_a_mate_that_nothing_prevents_is_not_asked_about(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    mate = dict(kind="mate_in_one")
    table("e4")
    table.service.risks = {uci: mate for uci in ("g1f3", "b1c3", "d2d4", "a2a3")}
    table.service.tips = {"e2e4 e7e5": ("d2d4", [])}
    table("huszár f3")
    assert moves(table) == "e2e4 e7e5 g1f3 b8c6"


def test_the_question_survives_a_restart_and_an_older_game_still_loads(table):  # noqa: F811
    doubtful(table, "b8c6")
    again(table)
    assert match(table).asked == "sure" and has(table("Hol tartunk?"), "chess.sure")
    table("Láttam egy kutyát.", "De jó!")
    assert "NOT made yet" in state.block(table.real) and moves(table) == "e2e4 e7e5"
    table("Igen!")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"
    table.real.executor.submit(lambda: None).result()
    data = json.loads(open("data/chess.json", encoding="utf-8").read())
    old = {"moves", "colour", "level", "mode", "requests", "state", "result", "asked", "options", "heard", "moved"}
    raw = {name: value for name, value in next(iter(data.values())).items() if name in old} | {"mode": "normal"}

    def load(**wrong):
        open("data/chess.json", "w", encoding="utf-8").write(json.dumps({name: {**raw, **wrong} for name in data}))
        again(table)
    load()
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6" and match(table).hint == 0
    for wrong in (dict(asked="sure"), dict(asked="sure", options=["f1c4"], risk=["q", "x"]), dict(arrows=["x"]), dict(hint=-1), dict(mode="x")):
        load(**wrong)
        assert table.real.active_riddle is None, wrong


def test_a_button_in_the_middle_of_the_question(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table.service.risks = {"d1h5": QUEEN}
    table("e4")
    table("vezér h5", heard=False)
    assert match(table).asked == "sure" and moves(table) == "e2e4 e7e5"
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


def test_other_words_while_it_is_open(table):  # noqa: F811
    doubtful(table, "b8c6")
    for text, key in (("Ne segíts!", "chess.nohelp"), ("Hogyan lép a huszár?", "chess.how.knight"), ("Játssz erősebben!", "chess.level.up"), ("Normál mód!", "chess.normal.back")):
        said = table(text)
        assert has(said, key) and has(said, "chess.sure.still") and "vezérrel h5-re" in said, text
    assert has(table("Várj, gondolkodom!"), "game.wait") and match(table).asked == "sure"
    table("Igen!")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


def test_the_model_takes_back_only_what_was_not_made(table):  # noqa: F811
    doubtful(table)
    assert has(table("Jaj, hát azt azért inkább mégsem kellene!", [("chess_undo", {})]), "chess.sure.no") and moves(table) == "e2e4 e7e5"


def test_help_while_it_is_open_means_thinking_again(table):  # noqa: F811
    doubtful(table)
    assert has(table("Segíts!"), "chess.hint.piece.at") and not match(table).asked and moves(table) == "e2e4 e7e5"


def test_which_piece_is_meant_when_there_are_two(table):  # noqa: F811
    learn(table, "e7e5")
    table.service.risks = {"d1h5": dict(kind="piece", piece="n", at="g1", by=dict(piece="p", at="h2"))}
    table("e4")
    assert "a g1 mezőn álló huszárodat" in table("vezér h5")
    assert chess_teach.the("e4") == "az e4" and chess_teach.the("b2") == "a b2"


def test_a_mate_is_told_and_a_promotion_is_not_asked_for_again(table):  # noqa: F811
    play_to(table, PROMOTES)
    table("Tanuló mód!")
    table.service.risks, table.service.plays[:] = {"b7a8q": dict(kind="mate_in_one")}, ["h6h5"]
    assert has(table("gyalog üti a bástyát"), "chess.promote") and has(table("Vezért!"), "chess.sure.mate")
    table("gyalog a8")
    assert moves(table) == f"{PROMOTES} b7a8q h6h5"


def test_no_question_after_no_help_or_in_other_modes(table):  # noqa: F811
    begin(table, "e7e5", "b8c6")
    table.service.risks = {"d1h5": QUEEN, "e2e4": QUEEN}
    table("e4")
    assert moves(table) == "e2e4 e7e5" and not asked(table, "risk")
    table("Tanuló mód!"), table("Ne segíts!"), table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6" and not asked(table, "risk")


def test_whoever_has_only_one_move_is_not_asked(table, monkeypatch):  # noqa: F811
    learn(table, "e7e5")
    table.service.risks = {"e2e4": QUEEN}
    real = chess._position

    def only(conn_, match_):
        known = real(conn_, match_)
        return {**known, "legal": [m for m in known["legal"] if m["uci"] == "e2e4"]} if not match_.moves else known
    monkeypatch.setattr(chess, "_position", only)
    table("e4")
    assert moves(table) == "e2e4 e7e5"


def test_two_connections_and_the_question(table):  # noqa: F811
    doubtful(table, "b8c6")
    key, before = table.real.chess_key, match(table)
    other = chess.replace(before, moves=("d2d4", "d7d5"), asked="", options=())
    table.service.before = lambda what: what == "move" and chess.store.swap(key, before, other)
    assert has(table("Igen!"), "chess.changed") and chess.store.peek(key) is other


# --- Hints ---------------------------------------------------------------------------------------------------------------

def tip(table, *motives, uci="g1f3"):  # noqa: F811
    table.service.tips = {"e2e4 e7e5": (uci, list(motives))}


@pytest.mark.parametrize("text", ["Segíts segít.", "Segít.", "Segíts, mutasd, hogy hova lépjek!", "Mutasd meg, hova lépjek!", "Hova lépjek?", "Segíts, mit lépjek?"])
def test_help_in_the_words_of_the_first_real_game(table, text):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table("e4")
    tip(table, dict(kind="develops"))
    table.real.llm.response_with_functions.reset_mock()
    assert has(table(text), "chess.hint.piece.at") and not table.real.llm.response_with_functions.called


def test_help_in_other_words_comes_through_the_model(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table("e4")
    tip(table, dict(kind="develops"))
    assert has(table("Jaj, én itt most teljesen elvesztem, kellene valami okosság!", [("chess_hint", {})]), "chess.hint.piece.at")
    assert match(table).arrows == ("g1g1",)


def test_three_steps_and_the_arrow(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table("e4")
    tip(table, dict(kind="check"), dict(kind="attacks", piece="p", at="e5"), dict(kind="develops"))
    first = table("Segíts!")
    assert has(first, "chess.hint.piece.at") and "a g1 mezőn álló huszárodat" in first and has(first, "chess.hint.more") and sentences(first) == 2
    assert "f3" not in first and match(table).arrows == ("g1g1",)  # The piece lights up.
    second = table("Még!")
    assert has(second, "chess.hint.attacks") and "gyalogomat" in second and "f3" not in second
    assert match(table).arrows[0] == "g1g1" and {"f3f3", "h3h3"} <= set(match(table).arrows)  # And where it can go.
    again(table)  # It is not forgotten.
    third = table("Még!")
    assert has(third, "chess.hint.move") and "huszárral f3-ra" in third and match(table).arrows == ("g1f3",)
    assert has(table("Mit lépjek?"), "chess.hint.move")
    table("huszár f3")
    assert moves(table) == "e2e4 e7e5 g1f3 b8c6" and not match(table).arrows and match(table).hint == 0


def test_without_a_motive_the_second_step_is_the_move(table):  # noqa: F811
    learn(table, "e7e5")
    table("e4")
    tip(table)
    table("Adj egy tippet!")
    assert has(table("Még!"), "chess.hint.move")


def test_other_modes_never_hear_the_move(table):  # noqa: F811
    begin(table, "e7e5")
    table("e4")
    tip(table, dict(kind="castles"))
    said = [table("Mit lépjek?"), table("Még!"), table("Még!"), table("Mit lépjek?")]
    assert has(said[0], "chess.hint.piece.at") and has(said[1], "chess.hint.castles") and has(said[2], "chess.hint.enough") and has(said[3], "chess.hint.enough")
    assert not any("f3" in text for text in said) and not table.real.llm.response_with_functions.called
    table("Tanuló mód!")
    assert has(table("Még!"), "chess.hint.move")


def test_no_help_and_help_again(table):  # noqa: F811
    learn(table, "e7e5")
    table("e4"), table("Ne segíts!")
    assert has(table("Mit lépjek?"), "chess.hint.off") and not asked(table, "hint")
    said = table("Most már segíts!")
    assert has(said, "chess.help.again") and has(said, "chess.hint.piece.at") and not match(table).requests


def test_without_the_three_answers_the_game_goes_on_in_silence_and_help_is_refused_honestly(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    for what in ("hint", "why", "risk"):
        table.service.down[what] = True
    said = table("e4")
    assert "e5-re" in said and sentences(said) == 1
    assert has(table("Segíts!"), "chess.hint.away") and has(table("Miért léptél oda?"), "chess.why.away")
    table("vezér h5")
    assert moves(table) == "e2e4 e7e5 d1h5 b8c6"


@pytest.mark.parametrize("what, answer", [
    ("hint", dict(best=dict(uci="e2e4"), motives=[])), ("hint", dict(best=None, motives=[])), ("hint", dict(best=dict(uci="g1f3"))),
    ("risk", dict(risk=dict(kind="piece", piece="q", at="h5"))), ("risk", dict(risk=dict(kind="piece", piece="k", at="h5", by=dict(piece="n", at="f6")))), ("risk", dict(risk="q")),
    ("risk", dict()), ("risk", dict(risk=dict(kind="new"))), ("why", dict(motives="x")), ("why", dict(motives=["x", dict(kind=1), dict(kind="fork", piece=["q"])]))])
def test_an_answer_of_another_shape_is_none(table, what, answer):  # noqa: F811
    learn(table, "e7e5")
    real = table.service.answer
    table.service.answer = lambda asked_, body: (200, answer) if asked_ == what else real(asked_, body)
    said = table("e4")
    assert "e5-re" in said and sentences(said) == 1
    if what == "hint":
        assert has(table("Segíts!"), "chess.hint.away")


# --- Reasons and praise --------------------------------------------------------------------------------------------------

def test_why_by_itself_and_when_asked(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table.service.motives = {"e7e5": [dict(kind="centre")], "b8c6": [dict(kind="check"), dict(kind="attacks", piece="q", at="h5")]}
    assert sentences(table("e4")) == 1  # Nothing to see in it.
    assert has(table("Miért léptél oda?"), "chess.why.centre")
    said = table("vezér h5")
    assert has(said, "chess.why.attacks") and "vezéredet" in said and sentences(said) == 2
    assert has(table("Miért oda léptél?"), "chess.why.attacks")
    table.service.motives = {}
    assert has(table("Miért lépted ezt?"), "chess.why.none")


@pytest.mark.parametrize("mode", ["Csendben játsszunk!", "Dumás mód!", "Normál mód!"])
def test_why_in_every_mode(table, mode):  # noqa: F811
    begin(table, "e7e5")
    table(mode)
    table.service.motives = {"e7e5": [FREE]}
    assert not has(table("e4"), "chess.why.takes.free") and has(table("Miért léptél oda?"), "chess.why.takes.free")


def test_praise_only_for_what_can_be_shown(table):  # noqa: F811
    learn(table, "e7e5", "b8c6")
    table.service.motives = {"e2e4": [dict(kind="centre")], "d1h5": [dict(kind="check"), dict(kind="fork")]}
    assert sentences(table("e4")) == 1
    assert has(table("vezér h5"), "chess.praise.fork")
    before = chess.store.peek(table.real.chess_key)
    chess.store.swap(table.real.chess_key, before, chess.replace(before, moves=("e2e4", "e7e5")))
    table.real.chess_extras, table.service.kinds, table.service.plays[:] = [], {"d1h5": "mistake"}, ["b8c6"]
    assert sentences(table("vezér h5")) == 1


def test_a_mate_is_praised_once(table):  # noqa: F811
    learn(table, "e7e5", "b8c6", "g8f6")
    for text in ("e4", "vezér h5", "futó c4"):
        table(text)
    end = table("vezér üti f7")
    assert has(end, "chess.won") and not any(has(end, f"chess.praise.{kind}") for kind in ("takes", "saves", "fork"))


def test_a_whole_game_of_a_learner_is_not_talked_to_death(table):  # noqa: F811
    """Every move has something to say; what is said is still little."""
    learn(table, *LONG[1::2])
    table.service.motives = {uci: [dict(kind="check"), dict(kind="fork"), FREE] for uci in LONG}
    table.service.risks = {uci: QUEEN for uci in LONG}
    why, praise, sure, n = [], [], [], 0
    for uci in LONG[::2]:
        said = table(f"{uci[:2]} {uci[2:4]}")
        if has(said, "chess.sure"):
            sure.append(n)
            assert match(table).asked == "sure" and len(match(table).moves) == n
            said = table("Igen!")
        n += 2
        if match(table).state == "over":
            break
        assert len(match(table).moves) == n and sentences(said) <= 3, said
        why += [n] * has(said, "chess.why.takes.free")
        praise += [n] * has(said, "chess.praise.takes")
    assert " ".join(LONG) == moves(table) and match(table).result == "stalemate"
    for found, rest in ((why, 4), (praise, 6), (sure, 6)):
        assert len(found) > 1 and all(b - a >= rest for a, b in zip(found, found[1:])), found
    assert not table.real.llm.response_with_functions.called


def test_with_a_check_only_one_thing_more(table):  # noqa: F811
    step = chess.Step("Vezérrel h4-re lépek. Sakk!", None, chess.Match(moves=("e2e4", "e7e5"), mode="tanuló"), dict(check=True, fen="rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2"), teaches=True, judged=("e2e4",))
    table.service.motives = {"e2e4": [dict(kind="fork")], "e7e5": [dict(kind="fork")]}
    assert sentences(chess.taught(table.real, step)) == 1


def test_every_motive_has_its_line_and_the_best_one_is_said():
    say = lines.Lines().say
    for kind in ("mate", "promotes", "takes", "saves", "escapes_check", "check", "fork", "attacks", "castles", "develops", "centre"):
        for free in (False, True):
            motive = dict(kind=kind, **(dict(piece="q", at="e4", free=free) if kind in ("takes", "saves", "attacks") else {}))
            assert chess_teach._motive(say, "hint", chess_teach._HINTED, [motive]), kind
            assert kind == "mate" or chess_teach._motive(say, "why", chess_teach._MEANT, [motive]), kind
            assert bool(chess_teach.praise(say, [motive], "h8")) == (kind in ("fork", "saves") or kind == "takes" and free), kind
    assert not chess_teach.reason(say, [dict(kind="unknown"), dict(kind="attacks")], [])
    best = lambda *motives: chess_teach.meant(say, motives, ["q", "n", "n"])  # noqa: E731
    fork, free, pawn = dict(kind="fork"), dict(kind="takes", piece="n", at="e4", free=True), dict(kind="takes", piece="p", at="e4")
    assert has(best(pawn, dict(kind="check"), fork), "chess.why.fork") and has(best(fork, free), "chess.why.takes.free")
    assert "vezéredet" in best(free, dict(kind="attacks", piece="n", at="h6"), dict(kind="takes", piece="q", at="b6"))  # Also when it can be taken back.
    assert "a h6 mezőn álló huszárodat" in best(dict(kind="attacks", piece="n", at="h6")) and "a vezéredet" in best(dict(kind="attacks", piece="q", at="h5"))


def test_no_praise_that_the_next_move_makes_untrue():
    say = lines.Lines().say
    saved, fork = dict(kind="saves", piece="n", at="c3"), dict(kind="fork")
    assert chess_teach.praise(say, [saved], "h6") and not chess_teach.praise(say, [saved], "c3")
    assert not chess_teach.praise(say, [saved], "h6", [dict(kind="attacks", piece="n", at="c3")])
    assert chess_teach.praise(say, [saved], "h6", [dict(kind="attacks", piece="q", at="d1")])
    assert chess_teach.praise(say, [fork], "h6") and not chess_teach.praise(say, [fork], "h6", [fork])


def test_the_lines_can_be_spoken_and_shame_nobody():
    for key, options in lines.catalog().items():
        if key.startswith(("chess.sure", "chess.hint", "chess.why", "chess.praise", "chess.how", "chess.learn")):
            for line in options:
                text = hu_normalize.normalize(line.format(piece="az e4 mezőn álló vezéredet", by="futómmal", at="az e2", move="huszárral g1-ről f3-ra"))
                assert not re.search(r"\d", text) and not re.search(r"hibázt|rossz|buta|elront", text), text


# --- How the pieces move -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, key", [
    ("Hogyan lép a huszár?", "knight"), ("Hogy lép a gyalog?", "pawn"), ("Merre léphet a bástya?", "rook"), ("Hogyan mozog a futó?", "bishop"), ("Hogyan kell lépni a vezérrel?", "queen"),
    ("És a király hogyan lép?", "king"), ("Mi az a sánc?", "castle"), ("Hogyan kell sáncolni?", "castle"), ("Mi a matt?", "mate"), ("Mit jelent az, hogy matt?", "mate"), ("Mi az a patt?", "stalemate"),
    ("Mi az az en passant?", "passing"), ("Mi lesz a gyalogból, ha beér?", "promotion"), ("Mi történik, ha beér a gyalogom?", "promotion"), ("Mennyit ér a bástya?", "worth"),
    ("Melyik bábu mennyit ér?", "worth"), ("Mennyit érnek a bábuk?", "worth")])
def test_how_it_goes_with_and_without_a_game(table, text, key):  # noqa: F811
    assert chess.answers(table.real, text)
    assert has(table(text), f"chess.how.{key}") and table.real.active_riddle is None
    begin(table)
    assert has(table(text), f"chess.how.{key}") and not table.real.llm.response_with_functions.called and moves(table) == ""


def test_what_is_no_such_question(table):  # noqa: F811
    for text in ("Mi az a sakk?", "Hogyan mozog a ló?", "Hogy hívják a királyt?", "Hol lakik a király?", "Mennyit ér a biciklim?", "Hogyan lép be anya?"):
        assert not chess.answers(table.real, text), text
    table.real.client_listen_mode = "auto"
    assert early_start.plain(table.real, "Mi a matt?") == "routed" and early_start.plain(table.real, "Hol lakik a király?") == ""
    table.real.lesson = NS(teaching=True, ending=False)
    assert not chess.answers(table.real, "Mi a matt?")
    table.real.lesson = None
    del table.real.config["chess"]
    assert not chess.answers(table.real, "Hogyan lép a huszár?")
    table("Hogyan lép a huszár?", "Ló alakban.")
    assert table.real.llm.response_with_functions.called


def test_the_ways_of_a_piece():
    legal = [dict(piece="n", uci=u, **{"from": u[:2]}) for u in ("b1a3", "g1f3", "g1h3")] + [dict(piece="p", uci="b7a8q", **{"from": "b7"}), dict(piece="p", uci="b7a8r", **{"from": "b7"})]
    assert chess_teach.ways("n", legal) == ("g1f3", "g1h3") and chess_teach.ways("p", legal) == ("b7a8",) and chess_teach.ways("q", legal) == ()


# --- The recogniser ------------------------------------------------------------------------------------------------------

def wait(table, text):  # noqa: F811
    return turn_end.turn_end_wait(text, patience.situation(table.real), patience.settled(table.real, text))[0]


@pytest.mark.parametrize("text", ["Segíts!", "Mit lépjek?", "Miért léptél oda?", "Hogyan lép a huszár?", "Még", "Tanuló mód", "Dumáljunk"])
def test_whole_sentences_end_soon(table, text):  # noqa: F811
    learn(table, "e7e5")
    table("e4"), table("Segíts!")
    assert wait(table, text) <= 900


@pytest.mark.parametrize("text", ["Hogyan lép a", "Miért", "Mit", "Segíts, hogy", "Hogyan", "Még egy huszár", "Miért léptél oda, ahol"])
def test_beginnings_wait(table, text):  # noqa: F811
    learn(table, "e7e5")
    table("e4"), table("Segíts!")
    assert wait(table, text) >= 1800


def test_the_answers_to_the_question_end_soon_but_a_bare_no_may_go_on(table):  # noqa: F811
    doubtful(table)
    assert wait(table, "Igen") == wait(table, "Biztosan") == 600 and wait(table, "Nem") == 1500 and wait(table, "Nem, huszár f3") == 900


def test_ordinary_words_in_a_game_are_no_orders(table):  # noqa: F811
    begin(table, "e7e5")
    table("e4")
    for text in ("Anya segített nekem az oviban.", "Miért esik az eső?", "Még nem ettem.", "Dumáltam a Petivel.", "Tanultam ma valamit."):
        table.real.llm.response_with_functions.reset_mock()
        table(text, "Tényleg?")
        assert table.real.llm.response_with_functions.called and moves(table) == "e2e4 e7e5" and match(table).mode == "normal", text


# --- By tapping ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def spoken(monkeypatch):
    said = []

    async def unasked(conn_, text, heard, scene=None, begins=None):
        said.append(text)
    monkeypatch.setattr(routines, "unasked", unasked)
    return said


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(chess_board, "NOTICED", 0)


async def hear(r, said, count):
    r.real._pending_riddle = r.real._history_turn = None
    for _ in range(200):
        await chess_board.check(r.real, False)
        if len(said) == count:
            return said[-1]
        await pause(0.01)
    raise AssertionError(said)


def free(r):
    r.board.taps.clear(), r.board.times.clear()
    for viewer in r.board.viewers:
        viewer.taps.clear()


def test_a_second_tap_confirms(room, spoken):  # noqa: F811
    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await r.say("Tanuló mód!")
        r.service.risks = {"d1h5": QUEEN}
        r.service.motives = {"b8c6": [dict(kind="attacks", piece="p", at="e4")]}
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        await hear(r, spoken, 1)
        before = page.chess
        await page.tap("d1h5")
        await page.until(lambda op: op["note"])
        op = page.chess
        assert has(op["note"], "chess.sure") and op["arrows"] == ["d1h5", "f6h5"] and op["n"] == 2 and "d1h5" in op["legal"] and op["fen"] == before["fen"]
        assert has(await hear(r, spoken, 2), "chess.sure") and r.stored().moves == ("e2e4", "e7e5")
        free(r)
        await page.tap("d1h5", pos=before["pos"])  # Tapped twice before the question was seen: no answer to it.
        await page.next()
        assert r.stored().asked == "sure" and len(r.stored().moves) == 2
        free(r)
        await page.tap("d1h5")
        await page.until(lambda op: op["n"] == 4)
        assert r.stored().moves == ("e2e4", "e7e5", "d1h5", "b8c6") and "arrows" not in page.chess and page.chess["note"] == ""
        said = await hear(r, spoken, 3)
        assert "c6-ra" in said and has(said, "chess.why.attacks")
    room(body)


def test_a_tap_right_after_the_question_is_no_answer(room, spoken, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chess_board, "NOTICED", 1)

    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await r.say("Tanuló mód!")
        r.service.risks = {"d1h5": QUEEN}
        await r.say("e4")
        await page.until(lambda op: op["n"] == 2)
        unasked = page.chess["pos"]
        await page.tap("d1h5")
        await page.until(lambda op: op["note"])
        free(r)
        await page.tap("d1h5")
        await page.next()  # The picture again.
        assert r.stored().asked == "sure" and has(page.chess["note"], "chess.sure")
        await pause(1.1)
        free(r)
        assert has(await r.say("Nem!"), "chess.sure.no")
        await page.until(lambda op: not op["note"])
        assert page.chess["pos"] != unasked
        await page.tap("d1h5", pos=unasked)  # Made before the question, and late.
        await page.next()
        assert len(r.stored().moves) == 2
        free(r)
        await page.tap("d1h5")
        await page.until(lambda op: op["n"] == 4)
    room(body)


def test_a_question_is_confirmed_by_a_tap_once_it_was_there_for_a_while(room, spoken, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chess_board, "NOTICED", 0.5)

    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await r.say("Tanuló mód!")
        r.service.risks = {"d1h5": QUEEN}
        await r.say("e4")
        await page.until(lambda op: op["n"] == 2)
        await page.tap("d1h5")
        await page.until(lambda op: op["note"])
        await pause(0.6)
        free(r)
        await page.tap("d1h5")
        await page.until(lambda op: op["n"] == 4)
    room(body)


def test_tap_and_voice_answer_each_other(room, spoken):  # noqa: F811
    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await r.say("Tanuló mód!")
        r.service.risks = {"d1h5": QUEEN, "g1f3": QUEEN}
        await r.say("e4")
        await page.until(lambda op: op["n"] == 2)
        await page.tap("d1h5")
        await page.until(lambda op: op["note"])
        assert has(await r.say("Nem!"), "chess.sure.no")
        await page.until(lambda op: not op["note"] and "arrows" not in op)
        r.real._pending_riddle = r.real._history_turn = None
        await chess_board.check(r.real, False)
        assert not spoken  # The question is no longer open.
        free(r)
        await page.tap("g1f3")
        await page.until(lambda op: op["n"] == 4)
        assert r.stored().moves == ("e2e4", "e7e5", "g1f3", "b8c6")
    room(body)


def test_asked_by_voice_and_confirmed_by_a_tap_after_a_restart(room):  # noqa: F811
    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await r.say("Tanuló mód!")
        r.service.risks = {"d1h5": QUEEN}
        await r.say("e4")
        assert has(await r.say("vezér h5"), "chess.sure")
        await page.until(lambda op: op["note"])
        await page.ws.close()
        await pause(0.05)
        chess.store = chess.Store()
        chess_board._tables.clear(), board.hub.boards.clear(), chess_board._robots.clear()
        page = await r.open()
        await page.until(lambda op: op and op["n"] == 2)
        assert has(page.chess["note"], "chess.sure") and page.chess["arrows"] == ["d1h5", "f6h5"]
        await page.tap("d1h5")
        await page.until(lambda op: op["n"] == 4)
        assert stored(r.table)["moves"] == "e2e4 e7e5 d1h5 b8c6"
    room(body)


def test_the_arrows_of_a_hint_and_of_a_piece(room):  # noqa: F811
    async def body(r):
        page = await start(r, "e7e5")
        await r.say("Tanuló mód!")
        assert has(await r.say("Hogyan lép a huszár?"), "chess.how.knight")
        await page.until(lambda op: op.get("arrows"))
        assert len({a[:2] for a in page.chess["arrows"]}) == 1 and len(page.chess["arrows"]) == 2
        r.service.tips = {"": ("e2e4", [])}
        await r.say("Mit lépjek?"), await r.say("Még!")
        await page.until(lambda op: op.get("arrows") == ["e2e4"])
        await r.say("e4")
        await page.until(lambda op: op["n"] == 2 and "arrows" not in op)
    room(body)


def test_asleep_the_question_stands_on_the_board(room):  # noqa: F811
    async def body(r):
        page = await start(r, "e7e5")
        await r.say("Tanuló mód!")
        chess_board.gone(r.real)
        r.service.risks = {"e2e4": QUEEN}
        await page.tap("e2e4")
        await page.until(lambda op: op["note"])
        assert r.stored().moves == () and not getattr(r.real, "chess_say", None)
        await pause(0.05)
        free(r)
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
    room(body)


# --- dumás ---------------------------------------------------------------------------------------------------------------

def test_a_chatty_game(table):  # noqa: F811
    """A whole game: a remark after every second move at most, two sentences at most, a question at most every third time."""
    begin(table, *LONG[1::2])
    table("Dumás mód!")
    said, n = [], 0
    for uci in LONG[::2]:
        asks = not any("?" in text for _, text in said[-2:])
        text = table(f"{uci[:2]} {uci[2:4]}", "A bástyám ma palacsintát evett. Te szereted a palacsintát?" if asks else "A huszárom megint horkol. Ne haragudj rá!")
        n += 2
        if match(table).state == "over":
            break
        if table.real.llm.response_with_functions.called:
            said.append((n, text))
            sent = json.dumps(table.real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
            assert "Mode dumás" in sent and ("one light question" in sent) == asks == ("?" in text)
        assert sentences(text) <= 4 and moves(table) == " ".join(LONG[:n])
    assert [at for at, _ in said] == [4, 8, 12, 16] and ["?" in text for _, text in said] == [True, False, False, True]


@pytest.mark.parametrize("answer, right", [
    ("Az én huszárom ma nagyon álmos. Remélem, nem alszik el!", True), ("Egy. Kettő. Három.", False), ("A vezérem e4-re vágyik.", False), ("Mindjárt leütöm a bástyádat!", False),
    ("Nagy veszélyben vagy!", False), ("Megtámadom a huszárodat!", False), ("Úgyis én nyerek!", False), ("Mit reggeliztél?", True), ("Mit reggeliztél? Mit ittál?", False), ("-", False)])
def test_what_a_chatty_remark_may_say(answer, right):
    conn_, step = NS(), chess.Step("x", None, chess.Match(moves=("e2e4", "e7e5"), mode="dumás"), {}, remark=True)
    assert bool(chess.fitting(answer, conn_, step)) == right
    conn_.chess_remarks = [(("e2e4",), 1, "Te szereted?")]
    assert not chess.fitting("Mit reggeliztél?", conn_, step)


def test_the_child_can_answer_its_question(table):  # noqa: F811
    begin(table, "e7e5", "b8c6")
    table("Dumás mód!"), table("e4")
    table("vezér h5", "A futóm palacsintát evett. Te mit reggeliztél?")
    table("Kakaót!", "Nyami, kakaó!")
    assert "Te mit reggeliztél?" in state.block(table.real)


def test_the_prompt_of_the_other_modes_is_as_it_was(table):  # noqa: F811
    begin(table, "e7e5")
    table("e4"), table("Szép idő van.", "Bizony!")
    assert "tanuló" not in state.block(table.real) and "dumás" not in state.block(table.real)
    table("Tanuló mód!"), table("Szép idő van.", "Bizony!")
    assert "Mode tanuló" in state.block(table.real)
