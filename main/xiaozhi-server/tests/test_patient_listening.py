"""How long the robot waits, by situation: simulated speech and pauses through the streaming recogniser's _watch with a fake clock. No Azure, robot or network."""
import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

import core
from core.kids import games, languages, patience
from core.utils import humor
from tests.test_azure_stream_turns import load_stream
from tests.test_direct import direct
from tests.test_kids_alive import OPEN, SNAIL, language, memory, player, question, riddle, tictactoe, word

LIVE = dict(quick_ms=450, short_ms=800, long_ms=1800, vocative_ms=2000, empty_ms=1200, max_wait_ms=2500)  # The old keys are still in the configuration.
TICK, FRAME = 0.04, bytes(1280)


def dog(**known):
    return humor.Riddle({**SNAIL, "answer": "a kutya", "accept": ["eb"]}, time.monotonic(), **known)


def connection(game=None, said="", **known):
    conn = NS(session_id="test", asr_audio=[], client_listen_mode="auto", client_voice_stop=False, turn_t={}, stop_event=asyncio.Event(), config={},
              websocket=NS(send=AsyncMock()), active_riddle=game, sentence_id="s1", _spoken_turn=dict(sid="s1", texts=[said] if said else []), text=None)
    vars(conn).update(known)
    conn.reset_audio_states = Mock(side_effect=conn.asr_audio.clear)
    return conn


def listen(conn, *speech, at=None, config=LIVE, until=30, covers=True, texts=None):
    """Play (start, end, text) and report the first turn: its text, the silence that ended it, the recogniser and the log line.
    at: {second: what happens then}. covers=False: the text never reaches the end of the speech.
    texts: what the recogniser writes instead, as (when, text, how far it reaches in s, final)."""
    async def run():
        stream = load_stream()
        clock, todo = stream.time.monotonic, sorted((at or {}).items())
        clock.return_value = 0.0
        provider = stream.ASRProvider({"turn_end": config}, True)
        provider._start = lambda turn: setattr(turn, "stream", Mock())
        left, ends = list(speech), [end for _, end, _ in speech]

        async def tick(_=0):
            now = clock.return_value = round(clock.return_value + TICK, 2)
            assert now < until, "the turn never ended"
            while todo and now >= todo[0][0]:
                todo.pop(0)[1]()
            await provider.receive_audio(conn, FRAME, any(start <= now <= end for start, end, _ in speech))
            while texts and provider._turn and now >= texts[0][0]:
                _, words, reach, final = texts.pop(0)
                provider._turn.result.update(NS(result=NS(text=words, reason="Success", offset=0, duration=reach * 1e7, no_match_details=None)), final)
            while texts is None and left and now >= left[0][1]:
                heard = NS(text=left.pop(0)[2], reason="Success", offset=0, duration=1e10 if covers else 0, no_match_details=None)
                provider._turn.result.update(NS(result=heard), True)

        with patch.object(stream, "asyncio", wraps=asyncio) as loop, patch.object(core, "direct", direct, create=True):  # Its import needs a log.
            loop.sleep = tick
            loop.TimeoutError = asyncio.TimeoutError
            while provider._turn is None:
                await tick()
            await provider._turn.watchdog
        ended = conn.turn_t.get("eot", clock.return_value)
        line = next((c.args[0] for c in stream.logger.info.call_args_list if "eot=" in c.args[0]), "")
        await provider.close()
        return NS(text=conn.text, silence=ended - max((end for end in ends if end <= ended), default=0), stream=stream, line=line)
    return asyncio.run(run())


def waits(conn, text, ms, **known):
    turn = listen(conn, (0.2, 1, text), **known)
    assert turn.text == text and ms / 1000 - 0.001 <= turn.silence <= ms / 1000 + 2 * TICK, (text, turn.silence, turn.line)
    return turn


LESSON = NS(teaching=True, ending=False)
ASKED = "Kérsz egy mesét?"
SITUATIONS = {
    "talk": (lambda: connection(), "Láttam egy macskát", 1600),
    "talk without kids": (lambda: connection(config=dict(kids=False)), "Láttam egy macskát", 1600),
    "open question": (lambda: connection(said="Szia! Mit csináltál ma?"), "játszottam", 1600),
    "a request": (lambda: connection(), "Mesélj egy mesét!", 1200),
    "a request of one word": (lambda: connection(), "Mesélj!", 900),
    "a picture and its bag": (lambda: connection(), "Varázsolj egy pillangót Panni táskájára!", 900),
    "a picture without its bag": (lambda: connection(), "Varázsolj egy pillangót!", 1200),
    "an order without its object": (lambda: connection(), "Tedd fel.", 1800),
    "an order without its object after a question": (lambda: connection(said=ASKED), "Tedd fel.", 1500),
    "a choice": (lambda: connection(said="Mesét kérsz, vagy játsszunk?"), "igen", 900),
    "yes": (lambda: connection(said=ASKED), "igen", 800),
    "bare no": (lambda: connection(said=ASKED), "Nem.", 1200),
    "another round": (lambda: connection(tictactoe(over=True)), "igen", 800),
    "quiz": (lambda: connection(question()), "Négy", 1500),
    "not an option": (lambda: connection(question()), "tizenkettő", 1800),
    "language": (lambda: connection(language()), "nem az", 1800),
    "riddle": (lambda: connection(dog()), "van négy lába", 2500),
    "riddle, a guess": (lambda: connection(dog()), "a macska", 1500),
    "riddle without kids": (lambda: connection(dog(), config=dict(kids=False)), "a macska", 1500),
    "word": (lambda: connection(word()), "liba", 1500),
    "memory": (lambda: connection(memory()), "kettő", 2500),
    "tic-tac-toe": (lambda: connection(tictactoe()), "középre", 2500),
    "lesson": (lambda: connection(lesson=LESSON, said="Mennyi három meg négy? Számolj nyugodtan!"), "hat", 1500),
    "lesson, no number": (lambda: connection(lesson=LESSON, said="Mennyi három meg négy?"), "sok az", 2500),
    "lesson, no number asked": (lambda: connection(lesson=LESSON, said="Mi Franciaország fővárosa?"), "hat", 2500),
    "lesson without a question": (lambda: connection(lesson=LESSON, said="Szuper!"), "köszi", 900),
    "tale": (lambda: connection(story_active=True, said="Mit talált a róka az erdőben?"), "egy kalapot", 2000),
    "tale, go on": (lambda: connection(story_active=True, said="Folytassam?"), "igen", 800),
    "tale told": (lambda: connection(story_active=True, said="Itt a vége."), "szép volt", 1600),
    "nothing heard": (lambda: connection(), "", 1200),
    "nothing heard in a riddle": (lambda: connection(dog()), "", 2500),
    "command": (lambda: connection(), "Halkabban!", 600),
    "command in a game": (lambda: connection(dog()), "Kapcsold le a lámpát!", 600),
    "stop in a game": (lambda: connection(memory()), "Állj!", 600),
    "right": (lambda: connection(dog()), "a kutya", 600),
    "right in a quiz": (lambda: connection(question()), "Nyolc!", 600),
    "gives up": (lambda: connection(tictactoe()), "Feladom!", 600),
    "does not know": (lambda: connection(dog()), "Nem tudom.", 600),
    "hint": (lambda: connection(word()), "Kérek egy tippet!", 600),
    "a cell": (lambda: connection(tictactoe()), "B3", 900),
    "two cards": (lambda: connection(memory()), "kettő és öt", 900),
    "unfinished": (lambda: connection(), "mesélj egy", 1800),
    "unfinished in a riddle": (lambda: connection(dog()), "az egy", 2500),
    "name": (lambda: connection(), "Robi,", 2000),
    "thinking": (lambda: connection(), "Várj, gondolkodom!", 4500),
    "thinking in a quiz": (lambda: connection(question()), "ööö", 4500),
}


@pytest.mark.parametrize("name", SITUATIONS)
def test_the_wait_of_a_situation(name):
    make, text, ms = SITUATIONS[name]
    if text:
        waits(make(), text, ms)
    else:
        turn = listen(make(), (0.2, 1, ""))
        assert f"eot=empty/{ms}ms situation={'riddle' if ms > 1200 else 'talk'} silence={ms / 1000:.1f}" in turn.line


def test_thinking_aloud_in_a_riddle_stays_one_turn():
    turn = listen(connection(dog()), (0.2, 1, "Nem..."), (3, 3.5, "várj,"), (5.5, 6, "a kutya!"))
    assert turn.text == "Nem... várj, a kutya!" and 0.6 <= turn.silence < 0.7
    turn = listen(connection(dog()), (0.2, 1, "Ööö..."), (5, 5.6, "a kutya."))
    assert turn.text == "Ööö... a kutya." and 0.6 <= turn.silence < 0.7
    turn = listen(connection(memory()), (0.2, 1, "tizen"), (3, 3.5, "kettő"))
    assert turn.text == "tizen kettő"


@pytest.mark.parametrize("text", ["a kutya, vagy", "a kutya, vagy...", "a kutya, nem", "a kutya, nem...", "Kutya?", "a kutya,", "talán a kutya", "a kutya vagy a macska", "nem a kutya"])
def test_a_doubtful_answer_is_not_settled(text):
    assert patience.settled(connection(dog()), text) == "" or listen(connection(dog()), (0.2, 1, text)).silence >= 2.5
    waits(connection(dog()), text, 2500)


@pytest.mark.parametrize("text, settled", [
    ("B3", 1), ("b három", 1), ("B egy", 1), ("fent jobbra", 1), ("Lent középre!", 1), ("a közepe fölé", 1), ("középre", 0), ("fent", 0), ("jobbra", 0), ("B", 0),
    ("három", 0), ("a három", 0), ("B2, nem", 0), ("B2 vagy C3", 0), ("B2?", 0), ("inkább B2", 0)])
def test_only_a_whole_place_is_settled(text, settled):
    assert patience.settled(connection(tictactoe()), text) == ("move" if settled else "")


def test_the_missing_half_that_the_robot_has_asked_for_completes_a_place():
    assert patience.settled(connection(tictactoe(offered=("row", 2, False))), "Jobbra!") == "move"


@pytest.mark.parametrize("text, settled", [
    ("kettő és öt", 1), ("2 és 5", 1), ("kettő", 0), ("25", 0), ("kettő, tizen", 0), ("tizen", 0), ("kettő és kettő", 0), ("egy, kettő, három", 0), ("kettő és húsz", 0),
    ("kettő és hét", 0), ("kettő és öt, nem", 0), ("kettő és öt,", 0)])
def test_only_two_cards_are_settled(text, settled):
    assert patience.settled(connection(memory()), text) == ("move" if settled else "")


def test_a_game_that_ends_or_changes_during_the_hold():
    conn = connection(dog())
    turn = listen(conn, (0.2, 1, "a macska"), at={2.4: lambda: setattr(conn, "active_riddle", None)})
    assert 1.8 <= turn.silence < 1.9 and "situation=talk" in turn.line
    conn = connection(question())
    turn = listen(conn, (0.2, 1, "van négy lába"), at={1.8: lambda: setattr(conn, "active_riddle", dog())})
    assert 2.5 <= turn.silence < 2.6 and "situation=riddle" in turn.line


def test_it_is_judged_once_per_text():
    with patch.object(patience, "settled", wraps=patience.settled) as judge:
        listen(connection(dog()), (0.2, 1, "az egy"), (2, 2.5, "macska"))
    assert [call.args[1] for call in judge.call_args_list] == ["", "az egy", "az egy macska"]


def test_a_failed_check_falls_back_to_the_situation():
    with patch.object(patience, "settled", side_effect=RuntimeError("private words")):
        turn = waits(connection(dog()), "a kutya", 2500)
    assert [c.args[0] for c in turn.stream.logger.warning.call_args_list if "judged" in c.args[0]] == ["turn_end: not judged (RuntimeError)"] * 2
    with patch.object(patience, "situation", side_effect=RuntimeError):
        waits(connection(dog()), "a kutya", 1800)


def test_text_that_is_not_fresh_never_undercuts_the_hold():
    with patch.dict(LIVE, stable_ms=60_000):  # Azure never counts as quiet.
        turn = listen(connection(dog()), (0.2, 1, "várj"), covers=False)
        assert 5 <= turn.silence < 5.1
        assert 2.5 <= listen(connection(), (0.2, 1, "szia"), covers=False).silence < 2.6


def test_manual_listening_is_not_ended():
    async def run():
        stream = load_stream()
        stream.time.monotonic.return_value = 1.0
        provider = stream.ASRProvider({}, True)
        provider._start = lambda turn: setattr(turn, "stream", Mock())
        conn = connection(dog(), client_listen_mode="manual")
        ticks = iter(range(5))

        async def tick(_):
            stream.time.monotonic.return_value += 10
            if next(ticks, None) is None:
                conn.stop_event.set()
        with patch.object(stream, "asyncio", wraps=asyncio) as loop:
            loop.sleep = tick
            await provider.receive_audio(conn, FRAME, True)
            await provider._turn.watchdog
        assert conn.text is None
        await provider.close()
    asyncio.run(run())


def both(texts):
    return [form for text in texts for form in (text, text[0].upper() + text[1:] + ".")]


def kinds(conn, texts):
    from core.providers.asr.turn_end import turn_end_wait
    return {text: turn_end_wait(text, patience.situation(conn), patience.settled(conn, text))[1] for text in both(texts)}


def test_a_whole_answer_that_is_not_the_right_one():
    lesson = connection(lesson=LESSON, said="Mennyi három meg négy?")
    for conn, texts in ((connection(dog()), ["macska", "a macska", "szerintem a macska", "ez egy macska", "hát a macska", "hat"]), (connection(word()), ["liba", "szerintem liba"]),
                        (connection(question()), ["négy", "szerintem a négy"]), (lesson, ["hat", "hát hat", "szerintem nyolc", "7", "tizenhárom"])):
        assert set(kinds(conn, texts).values()) == {"guess"}, kinds(conn, texts)
    assert set(kinds(connection(dog()), ["kutya", "szerintem a kutya"]).values()) == {"answer"}


def test_what_is_no_whole_answer():
    dogs = ["talán a ló", "macska nem", "nem macska", "macska vagy ló", "van négy lába", "az állatkertben lakik", "az erdőben", "láttam", "piros", "macska és", "macska vagy a",
            "macska izé", "macska vagyis", "hú", "jé", "aha", "ez nehéz", "hát", "igen", "mi ez", "milyen állat"]
    for conn, texts in ((connection(dog()), dogs), (connection(memory()), ["kettő"]), (connection(tictactoe()), ["középre", "b"]), (connection(question()), ["négy vagy hat", "talán négy", "négy nem", "négy vagyis"]),
                        (connection(lesson=LESSON, said="Mennyi három meg négy?"), ["hat vagy nyolc", "talán hat", "hat nem", "tizen", "huszon", "hat vagyis", "hát", "három meg négy", "sok"])):
        assert "guess" not in kinds(conn, texts).values() and "answer" not in kinds(conn, texts).values(), kinds(conn, texts)
    for text in ("macska,", "macska...", "macska?", "Macska, nem"):
        assert patience.settled(connection(dog()), text) != "guess", text


def test_a_guess_never_waits_longer_than_its_situation():
    waits(connection(dog()), "a macska", 1000, config={**LIVE, "waits": {"riddle": 1000}})


def test_judging_changes_nothing():
    for make in OPEN.values():
        conn = player(make())
        game, before = conn.active_riddle, vars(conn).copy()
        with patch("core.kids.lines.Lines.draw", side_effect=AssertionError), patch("core.kids.lines.Lines.teach", side_effect=AssertionError):
            for text in ("", "a kutya", "B2", "kettő és öt", "nem tudom", "várj"):
                patience.situation(conn), patience.settled(conn, text)
        assert conn.active_riddle is game and vars(conn) == before


def test_other_states_are_ordinary_talk():
    for known in ({}, dict(active_riddle=games.Offer(kinds=(games.WORD,))), dict(active_riddle=languages.Choose()), dict(active_riddle=replace(dog(), started=-1e6)),
                  dict(lesson=NS(teaching=False, ending=False)), dict(lesson=NS(teaching=True, ending=True))):
        conn = NS(**known)
        assert patience.situation(conn) == "talk" and patience.settled(conn, "nem tudom") == "", known


@pytest.mark.parametrize("said, asks", [
    ("Kérsz egy mesét?", 1), ("Jó! Szeretnéd, hogy meséljek", 0), ("Szeretnéd, hogy meséljek?", 1), ("Fáradt vagy?", 1), ("Te vagy Panni?", 0), ("Hogy hívnak?", 0),
    ("És hány éves vagy?", 0), ("Melyiket kéred?", 0), ("Kérsz mesét? Itt vagyok.", 0), ("Mit szeretnél? Játsszunk?", 1)])
def test_a_yes_no_question(said, asks):
    assert patience.situation(connection(said=said)) == ("yes_no" if asks else "talk")


THINKING = ["várj", "Várj!", "Várjál csak!", "Várj egy kicsit!", "gondolkodom", "Még gondolkodom.", "Hadd gondolkodjak!", "ööö", "Ööö...", "Öhm...", "ööhm", "hmm", "mmm", "eee", "izé",
            "Egy pillanat!", "Mindjárt!", "Mindjárt megvan!", "Nem... várj,",
            "várj megszámolom", "Várj, megszámolom.", "Várj, számolok.", "Várj, megkérdezem anyát.", "Várjál, megnézem a könyvet!"]


@pytest.mark.parametrize("kind", OPEN)
@pytest.mark.parametrize("text", THINKING)
def test_thinking_aloud_is_no_wrong_answer(kind, text):
    for config in ({}, dict(kids=False)) if kind == "riddle" else ({},):
        conn = player(OPEN[kind](), **config)
        move = humor.current_move(conn, text)
        assert move.action in ("wait", "quiz_wait", "game_wait", "game_talk"), move.action
        assert getattr(getattr(move.game, "riddle", move.game), "misses", 0) == 0 and getattr(getattr(move.game, "asked", move.game), "gone", None) is None


def test_a_yes_to_our_offer_in_a_game_ends_the_turn_early_and_a_bare_no_may_go_on():
    for offer in (dict(asked_hint=True), dict(asked_give_up=True)):
        waits(connection(dog(**offer)), "Igen.", 600)
        waits(connection(dog(**offer)), "Nem.", 2500)
    waits(connection(dog()), "Igen.", 2500)
    waits(connection(replace(memory(), offered=2)), "Jó.", 600)
    waits(connection(memory()), "Jó.", 2500)


def test_what_comes_after_a_wait_is_the_answer():
    waits(connection(dog()), "Nem, várj, a kutya!", 600)
    waits(connection(dog()), "Jaj, a kutya!", 600)
    waits(connection(dog()), "Nem, várj, a macska!", 1500)
    waits(connection(dog()), "Nem, várj, van négy lába!", 2500)
    waits(connection(dog()), "A kutya, várj!", 4500)
    waits(connection(dog()), "Várj, talán a kutya", 2500)
    waits(connection(dog()), "Várj, a kutya vagy a macska", 2500)
    waits(connection(dog()), "Várj, nem a kutya", 2500)


def test_waits_from_the_configuration():
    waits(connection(), "Láttam egy macskát", 2000, config={**LIVE, "waits": {"telling": 2000, "nothing": 5, "quiz": 99999}})
    turn = waits(connection(), "Mesélj!", 900, config={**LIVE, "waits": {"talk": "soon"}})
    assert "talk is not a number" in turn.stream.logger.warning.call_args_list[0].args[0]
    waits(connection(), "várj", 6000, config={**LIVE, "waits": {"thinking": 6000}})  # Longer than max_wait_ms.


def test_a_bare_answer_to_when_where_or_who_is_whole():
    for question, expected in (("Mikor voltál ott?", "asked"), ("Kivel mentél?", "asked"), ("Tényleg? És hol?", "asked"), ("Mi történt?", ""), ("Ezt te találtad ki?", ""), ("Szép nap volt.", "")):
        with patch.object(patience.spoken_history, "captions", return_value=question):
            assert patience.settled(connection(), "Tegnap.") == expected, question


# --- Azure's text comes late ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("late", [0.5, 1, 2])
@pytest.mark.parametrize("first", [None, "képzeld"])
def test_late_text_does_not_end_a_turn(late, first):
    """"Képzeld, tegnap ...": at the end of the voice (1.6 s) there is only the first word, or nothing. The rest comes late, and then its own wait counts."""
    texts = [(1.2, first, 0.7, False)] if first else []
    turn = listen(connection(), (0.2, 1.6, ""), texts=[*texts, (1.6 + late, "képzeld, tegnap elestem", 1.4, False)])
    assert turn.text == "képzeld, tegnap elestem"
    assert max(1.6, late) <= turn.silence <= max(1.6, late + 0.45) + 3 * TICK


def test_a_child_who_goes_on_while_the_text_is_late_stays_in_one_turn():
    texts = [(1.2, "képzeld", 0.7, False), (4.5, "képzeld, tegnap elestem a biciklivel", 4.1, False)]
    assert listen(connection(), (0.2, 1.6, ""), (3.2, 4.3, ""), texts=texts).text == "képzeld, tegnap elestem a biciklivel"


def test_text_that_never_comes_holds_the_turn_only_so_long():
    for texts in ([], [(1.2, "képzeld", 0.7, False)]):
        assert 2.5 <= listen(connection(), (0.2, 1.6, ""), texts=texts).silence < 2.6
    assert 1.2 <= listen(connection(), (0.2, 0.4, ""), texts=[]).silence < 1.3  # A knock is no word that is on its way.


def test_a_noisy_tail_does_not_slow_a_turn_down():
    """The VAD hears a tail longer than the words. A partial that reaches almost there, or the final text, is enough."""
    for text, ms in (("Hány óra van?", 900), ("Halkabban!", 600), ("Mesélj egy mesét!", 1200)):
        for tail, final in ((0.4, False), (0.4, True), (0.9, True)):
            turn = listen(connection(), (0.2, 1.4 + tail, ""), texts=[(1.5, text, 1.4, final)])
            assert abs(turn.silence - ms / 1000) <= 2 * TICK, (text, tail, final, turn.line)


def test_a_partial_behind_a_tail_waits_only_for_the_final():
    turn = listen(connection(), (0.2, 2.1, ""), texts=[(1.5, "Hány óra van?", 1.4, False), (3.2, "Hány óra van?", 1.4, True)])
    assert turn.silence <= 1.1 + 0.45 + 2 * TICK
