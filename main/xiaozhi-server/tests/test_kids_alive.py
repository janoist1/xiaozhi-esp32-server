"""Games that sound alive: many wordings, rules only while they are new, and talk about an open game. No provider, robot or network."""
import json
import random
import re
import string
import sys
import threading
import time
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import kids
from core.kids import games, languages, library, lines, quiz, state
from core.utils import humor, variety
from tests.test_llm_guard import load_patch
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import play, shown, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import LEGS, conn, live  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)

SMALL, TEEN = kids.band_for(5), kids.band_for(15)
WORD = dict(id="w1", band="4-6", category="állat", word="kacsa", syllables=["ka", "csa"], accept=["ruca"], clues=["Tóban úszik.", "Lapos a csőre.", "Azt mondja: háp-háp!"])
SNAIL = next(r for r in humor._catalog("riddles") if r["id"] == "r0001")
SLOTS = {"who.age": {"name"}, "who.confirm": {"name"}, "who.hello": {"name"}, "memory.start": {"count", "pairs"}, "memory.won": {"tries"}, "memory.range": {"count"},
         "ttt.put": {"cell"}, "ttt.taken": {"cell"}, "word.letter.no": {"letter"}, "word.letter.yes": {"letter"}, "word.letter.yes.small": {"letter"}}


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
            assert {name for _, name, _, _ in string.Formatter().parse(line) if name} == SLOTS.get(key, set()), line
            assert re.search(r"[.!?:]$", line) and not re.search(r"[\[\]<>*_]", line), line


def test_every_key_in_the_code_exists():
    source = "".join((kids.ASSETS.parents[2] / "core" / name).read_text(encoding="utf-8") for name in (
        "utils/humor.py", "kids/games.py", "kids/quiz.py", "kids/languages.py", "kids/state.py", "kids/entry.py", "kids/listener.py", "kids/modes.py", "kids/boards.py"))
    used = set(re.findall(r"[\"']((?:memory|ttt|word|quiz|lang|riddle|game|who|board)\.[a-z.]+)[\"']", source))
    assert used and used <= lines.catalog().keys()


def test_a_bag_gives_everything_once_and_nothing_twice_in_a_row():
    for size in (1, 2, 5):
        bag, options = lines.Lines(), [str(n) for n in range(size)]
        said = [bag.draw("k", options) for _ in range(40 * size)]
        assert all(set(said[i:i + size]) == set(options) for i in range(0, len(said), size))
        assert size == 1 or all(a != b for a, b in zip(said, said[1:]))
    assert [bag.teach("k") for _ in range(3)] == [True, True, False]
    here = NS()
    assert lines.of(here) is lines.of(here) and lines.of(NS()) is not lines.of(here)


def test_no_filler_twice_in_a_row():
    said = []
    spoken = NS(_robot_filler_lock=threading.Lock(), _robot_filler_put=lambda m: said.append(m.content_detail))
    here = NS(tts=NS(tts_text_queue=spoken), sentence_id="s", client_abort=False)
    dto = NS(TTSMessageDTO=NS, SentenceType=Mock(), ContentType=Mock())
    with patch.dict(sys.modules, {"config.logger": Mock(), "core.providers.tts.dto.dto": dto}):
        thinking_filler = load_patch("thinking_filler")
    with patch.object(thinking_filler, "turn_record"):
        for _ in range(20):
            thinking_filler._fire(here, dict(sid="s", done=False))
    assert len(said) == 20 and all(a != b for a, b in zip(said, said[1:]))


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
        assert not any(line in now for line in lines.catalog()[key]) and any(line in later for line in lines.catalog()[key]), later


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
    assert real.active_riddle is game and real.said == [] and real._playback_only_sid != real.sentence_id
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
    assert real.active_riddle is game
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


def test_the_model_passes_on_a_move_among_other_words(talk):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    assert start(real, say, "Játsszunk amőbát!")
    say("Jó, akkor B2! Középre megyek, az a legjobb.", [("start_mode", dict(kind="move", topic="B2"))])
    game = real.active_riddle  # At once, as for a move without the model: an abort must not lose the game.
    assert game.cells[4] == "X" and "teszek" in real.said[0] and real.llm.response_with_functions.call_count == 1
    play(real)
    assert real.active_riddle is game and '"X"' in shown(b)
    say("Hát, talán a sarok mellé?", [("start_mode", dict(kind="move", topic="valahová"))], "Melyik mezőre?")
    assert real.active_riddle is game and real.said == [] and "does not understand" in json.dumps([m.content for m in real.dialogue.dialogue if m.role == "tool"])


def test_a_passed_on_answer_is_judged_and_its_result_kept_from_the_model(talk):  # noqa: F811
    real, b, say = talk
    game = start(real, say, "Kvízezzünk!")
    say("Jaj, mondtam már ezerszer!", [("start_mode", dict(kind="move", topic=game.item["answer"]))])
    assert real.active_riddle.solved and game.item["explanation"] in real.said[0]
    kept = json.dumps([vars(m) for m in real.dialogue.dialogue], ensure_ascii=False, default=str)
    assert game.item["explanation"] not in kept and real.said[0] not in kept


def test_a_move_without_a_game_is_no_move(talk):  # noqa: F811
    real, b, say = talk
    say("Akkor B2!", [("start_mode", dict(kind="move", topic="B2"))], "Mit szeretnél?")
    assert real.active_riddle is None and real.said == []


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
    assert variety.note([]) == variety.note([message("user", "Szia!")]) == ""
    talk_ = [message("user", "Szia!"), message("assistant", "🙂 Szia, de jó, hogy <itt> vagy!"), message("user", "Mi újság?")]
    assert '["Szia, de jó,"]' in variety.note(talk_) and "drawings" not in variety.note(talk_)
    examples = [message("user", "拜拜", is_temporary=True), message("assistant", "再见", is_temporary=True)]
    assert variety.note([*examples, *talk_]) == variety.note(talk_) and variety.note([*examples, message("user", "Szia!")]) == ""
    drawn = [*drawing("Máris rajzolok egyet!"), *drawing("Máris itt a kutya!"), message("user", "Rajzolj cicát!")]
    assert "2 drawings in a row" in variety.note(drawn)
    assert "drawings" not in variety.note([*drawn, message("assistant", "Rendben."), message("user", "Hány óra van?")])
    assert len(variety.note(drawn * 3)) < 480
