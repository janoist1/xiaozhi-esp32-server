"""The thread of a conversation without a server (core/thread_note): the note, the events, the figures. The talks are invented."""
import ast
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from core.providers.asr.turn_end import WAITS, turn_end_wait
from core.thread_note import Thread, figures, keeper, note as notes

PACKAGE = Path(notes.__file__).parent
Wish = notes.Wish
QUEEN = Wish(1, "alvó királynő Panni táskájára", ("alvó királynő", "Panni táskája"))
ASKED = Wish(1, "alvó királynő a táskára", ("alvó", "királynő"), "melyik táskára", "bag", (), "asked", "", 1)
TALK = [("Child", "Kérek egy képet!"), ("Robi", "Jó!")]


def kept(heard="yes", *wishes, **more):
    return {"heard": heard, "about": "kép", "wishes": [{"id": 0, "want": "", "known": [], "missing": "", "kind": "", "doubt": [], "state": "open", "why": "", "now": True, "asked": "kérek", "clear": True, **w} for w in wishes],
            "expect": "", "words": [], "thought": "", **more}


def merge(note, answer, said="Azt kérek!", **more):
    return notes.merge(note, answer, **{"said": said, "talk": said, **more})


def decided(note):
    return [notes.decide(note, wish) for wish in note.wishes]


def says(answer):
    return lambda messages, opened: iter([answer if isinstance(answer, str) else json.dumps(answer)])


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


# --- It stands alone ---------------------------------------------------------------------------------------------------------

def test_the_core_imports_only_itself_and_the_standard_library():
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) >= 5
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert {alias.name.split(".")[0] for alias in node.names} <= sys.stdlib_module_names, path.name
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 1 or node.level == 0 and node.module.split(".")[0] in sys.stdlib_module_names, path.name


def test_the_core_runs_in_another_place(tmp_path):
    """Copied out of this server, in a Python that sees no installed package."""
    (tmp_path / "elsewhere").mkdir()
    for path in PACKAGE.glob("*.py"):
        (tmp_path / "elsewhere" / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    code = f"import sys; sys.path.insert(0, {str(tmp_path)!r}); from elsewhere import Thread, figures; print(repr(Thread().view().block), 'core' in sys.modules)"
    done = subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, timeout=30)
    assert done.stdout.strip() == "'' False", done.stderr


def test_what_goes_out_is_plain_data():
    note = notes.Note(wishes=(ASKED, QUEEN), words=("Panni",), question="Melyik?", unclear=1, lost="lost")
    assert notes.load(json.loads(json.dumps(notes.data(note)))) == note


# --- The note ------------------------------------------------------------------------------------------------------------------

def test_a_wish_in_pieces_grows_in_one_place():
    note = merge(notes.Note(), kept("yes", dict(want="valami alvó", missing="mi alszik", kind="object")))
    assert notes.decide(note, note.wishes[0]) == "ask"
    note = notes.replied(note, "Mi aludjon a táskán?")
    note = merge(note, kept("yes", dict(id=1, want="alvó királynő", known=["alvó", "királynő"], missing="melyik táskára", kind="bag")))
    assert [(w.id, w.state, w.asks, notes.decide(note, w)) for w in note.wishes] == [(1, "open", 0, "ask")]  # Another piece, another question.
    note = merge(note, kept("yes", dict(id=1, want=QUEEN.want, known=list(QUEEN.known))))
    assert notes.decide(note, note.wishes[0]) == "act" and "alvó királynő, Panni táskája" in notes.block(note)


def test_a_correction_replaces_the_piece():
    note = notes.Note(wishes=(Wish(1, "sárga autó", ("sárga", "autó")),))
    note = merge(note, kept("yes", dict(id=1, want="piros autó", known=["piros", "autó"])))
    assert len(note.wishes) == 1 and "sárga" not in notes.block(note)


def test_a_second_wish_does_not_push_out_the_one_being_made():
    note = notes.Note(wishes=(Wish(1, "alvó királynő", state="running", sure=True),))
    forgotten = merge(note, kept("yes", dict(want="sárkány", known=["sárkány"])))
    assert {w.want: notes.decide(forgotten, w) for w in forgotten.wishes} == {"sárkány": "act", "alvó királynő": "wait"}
    told_otherwise = merge(note, kept("yes", dict(id=1, want="alvó királynő", state="open", missing="szín")))
    assert notes.decide(told_otherwise, told_otherwise.wishes[0]) == "wait"  # What is sure counts.


def test_a_television_wishes_for_nothing_and_takes_nothing_away():
    note = merge(notes.Note(wishes=(ASKED,)), kept("aside", dict(want="új híd")))
    assert note.wishes == (ASKED,) and note.aside and note.unclear == 0
    assert "ask nothing about it" in notes.block(note, named=True)


def test_while_others_talk_silence_is_an_answer_for_two_more_turns():
    note, quiet = merge(notes.Note(), kept("aside")), []
    for heard in ("yes", "aside", "yes", "unclear", "yes"):
        quiet.append(f"reply with {notes.QUIET_MARK} alone" in notes.block(note))
        assert "reply with" not in notes.block(note, named=True)  # Somebody says his name.
        note = merge(note, kept(heard))
    assert quiet == [True, True, True, True, False] and notes.load(notes.data(note)) == note


def test_never_say_it_again_twice():
    note = notes.replied(notes.Note(), "Hű, ezt nem értettem. Elmondod még egyszer?")
    assert note.unclear == 1
    block = notes.block(note)
    assert "do not ask to hear them again" in block and "already said" in block  # That was his one excuse.
    note = notes.replied(note, "Egy kicsit elvesztettem a fonalat. A királynőt kérted, ugye?")
    assert "elvesztettem a fonalat" not in notes.block(note)  # Once per conversation.
    note = merge(note, kept("yes"))
    assert note.unclear == 0 and "felvettem a fonalat" in notes.block(note)
    assert notes.block(notes.replied(note, "Na, felvettem a fonalat!")) == ""


def test_a_repetition_counts_once():
    note = notes.replied(notes.Note(), "Mondd még egyszer, légyszi!")
    assert merge(note, kept("unclear"), repeated=True).unclear == 1
    assert merge(notes.Note(), kept("unclear")).unclear == 1


@pytest.mark.parametrize("reply,again,back", [
    ("Bocsi, ezt nem értettem. Elmondod még egyszer?", True, False), ("Hogy mondtad?", True, False), ("Melyik táskára tegyem?", False, True),
    ("Milyen képet szeretnél?", False, True), ("Milyen napod volt?", False, False), ("Szuper, kész is van!", False, False),
    ("És te szereted a kutyákat?", False, False), ("Holnap újra játszunk!", False, False)])
def test_what_a_reply_asks(reply, again, back):
    assert (notes.asks_again(reply), notes.asks_back(reply)) == (again, back)


@pytest.mark.parametrize("answer", [None, [], {}, {"heard": "yes"}, {"heard": "maybe", "wishes": []}, {"heard": "yes", "wishes": {}}, {"heard": [], "wishes": []}])
def test_a_wrong_answer_is_refused(answer):
    with pytest.raises(ValueError):
        merge(notes.Note(), answer)


def test_the_note_stays_small():
    long = dict(want="x " * 500, known=["y" * 500] * 50, missing="z" * 500, doubt=["w" * 99] * 50, why="v" * 999, kind=3, state=[], id=True)
    note = merge(notes.Note(), kept("yes", *[long] * 20, about="a" * 999, words=["b" * 99] * 99, thought="t" * 999))
    assert len(note.wishes) == notes.MOST and len(note.words) == notes.WORDS and len(json.dumps(notes.data(note))) < 4000


def test_nothing_open_is_no_block():
    assert notes.block(notes.Note(about="kutyák", wishes=(Wish(1, "kép", state="done"),))) == ""


def test_the_results_of_the_tools():
    note = notes.Note(wishes=(QUEEN,))
    call = ("self_bag_magic", '{"description": "egy alvó királynő"}')
    assert notes.tools(note, [(*call, "Elkezdtem.", False)]).wishes[0].state == "running"
    refused = notes.tools(note, [(*call, "Elfogyott a mai varázslási keret. Holnap újra lehet!", False)])
    assert refused.wishes[0].state == "impossible" and "before any question about details" in notes.block(refused) and "Elfogyott" in notes.block(refused)
    assert notes.tools(note, [("self_bag_show_anim", '{"anim": "királynőt"}', "true", False)]).wishes[0].state == "done"
    failed = notes.tools(note, [("self_bag_show_anim", '{"anim": "királynő"}', "timeout", True)]).wishes[0]
    assert failed.state == "open" and failed.why == "timeout"


def test_a_tool_for_something_else_changes_nothing_but_a_refusal_is_kept():
    note = notes.Note(wishes=(QUEEN,))
    assert notes.tools(note, [("self_audio_speaker_set_volume", '{"volume": 50}', "true", False), ("get_departures", "{}", "Nincs adat.", False),
                              ("self_bag_light", '{"action": "off", "bag": "Panni"}', "true", False)]) is note
    refused = notes.tools(notes.Note(), [("self_bag_magic", '{"description": "sárkány"}', "Elfogyott a mai keret.", False)])
    assert [(w.want, w.state) for w in refused.wishes] == [("sárkány", "impossible")]


@pytest.mark.parametrize("text,settled,kind", [
    ("Panni táskájára.", "answer", "answer"), ("A Panni táskájára!", "answer", "answer"), ("Az alvó királynőt.", "part", "incomplete"),
    ("Panni táskájára, mert", "", ""), ("Zenélj valamit!", "", ""), ("Tegnap elmentünk a tóhoz és ott volt egy béka.", "", "")])
def test_the_expected_piece_ends_the_turn(text, settled, kind):
    note = notes.Note(wishes=(ASKED,), question="Melyik táskára?", words=("Panni táskája",))
    assert notes.settled(note, text) == settled
    if settled:
        assert turn_end_wait(text, "talk", settled) == (WAITS[kind], kind)


def test_without_an_open_question_the_end_is_as_ever():
    assert notes.settled(notes.Note(wishes=(QUEEN,), words=("Panni táskája",)), "Panni táskájára.") == ""


# --- The events ----------------------------------------------------------------------------------------------------------------

def test_a_turn_reads_one_note_whatever_the_keeper_does():
    thread = Thread()
    job = thread.replied("Jó!", TALK)
    before = thread.view()
    assert thread.run(job, says(kept("yes", dict(want="kép")))) == "kept"
    assert thread.view() == before and thread.note.wishes
    thread.heard("És")
    assert "They want: kép" in thread.view().block


def test_a_late_keeper_does_not_undo_what_is_sure():
    thread = Thread()
    thread.run(thread.replied("Jó!", TALK), says(kept("yes", dict(want="alvó királynő"))))
    job = thread.replied("Csinálom!", TALK)

    def slow(messages, opened):
        thread.tools([("self_bag_show_anim", '{"anim": "alvó királynő"}', "true", False)])
        yield json.dumps(kept("yes", dict(id=1, want="alvó királynő", missing="szín")))
    assert thread.run(job, slow) == "late" and thread.note.wishes[0].state == "done"
    assert thread.run(job, says(kept())) == "late"


def test_the_child_speaks_again_and_the_call_is_cut_unless_it_is_nearly_done():
    for begun, how in ((False, "cut"), (True, "kept")):
        thread, stopped = Thread(), threading.Event()

        def ask(messages, opened):
            opened(stopped.set)
            if begun:
                yield " "
            thread.heard("Egy")
            if stopped.is_set():
                raise OSError("cut")
            yield json.dumps(kept("yes", dict(want="kép")))
        assert thread.run(thread.replied("Jó!", TALK), ask) == how and stopped.is_set() is not begun


def test_a_cut_call_is_read_later():
    thread = Thread()
    talk = [pair for n in range(12) for pair in (("Child", f"mondat {n}"), ("Robi", "Jó!"))]
    sizes = [thread.replied("Jó!", talk).messages[-1]["content"].count("Child:") for _ in range(10)]
    assert sizes == [4, 4, 4, 4, 5, 6, 7, 8, 8, 8]


def test_a_call_ends_after_its_limit(monkeypatch):
    monkeypatch.setattr(keeper, "LIMIT", 0.05)
    stopped = threading.Event()

    def ask(messages, opened):
        opened(stopped.set)
        assert stopped.wait(5)
        raise OSError("cut")
        yield
    thread = Thread()
    assert thread.run(thread.replied("Jó!", TALK), ask) == "cut"


@pytest.mark.parametrize("raw", ["", "Rendben!", '{"heard": "yes"', '{"heard": "yes", "wishes": 3}', "[1]"])
def test_wrong_json_leaves_the_old_note(raw):
    thread = Thread()
    thread.run(thread.replied("Jó!", TALK), says(kept("yes", dict(want="kép"))))
    job = thread.replied("Jó!", TALK)
    with pytest.raises(ValueError):
        thread.run(job, says(raw))
    assert thread.note is job.base and thread.note.wishes


def test_a_thought_is_offered_once_in_several_minutes():
    clock = Clock()
    thread, more = Thread(clock), says(kept("yes", thought="A sárkány még vár."))

    def thought():
        thread.run(thread.replied("Jó!", TALK), more)
        thread.heard("Na")
        return thread.view(sent=True).note["thought"]
    assert thought()
    clock.now += 200
    assert not thought()
    clock.now += 50
    assert thought()


def test_a_wake_up_soon_after_goes_on():
    clock = Clock()
    thread = Thread(clock)
    assert thread.leave() is None
    thread.run(thread.replied("Jó!", TALK), says(kept("yes", dict(want="kép"))))
    left = json.loads(json.dumps(thread.leave()))
    assert Thread.wake(left, 80, clock).note == thread.note and Thread.wake(left, 121, clock).note == notes.Note() == Thread.wake(None, 0).note


# --- What a replay of real talks showed ---------------------------------------------------------------------------------------------

def step(thread, said, answer=None, reply="Jó!", tools=()):
    """One turn: what the talker reads in it, then the reply and the keeper."""
    thread.heard(said)
    view = thread.view(sent=True)
    if tools:
        thread.tools(tools)
    job = thread.replied(reply, [("Child", said), ("Robi", reply)])
    if answer:
        thread.run(job, says(answer))
    return view


PEAR = dict(want="körte Zsombor táskájára", known=["körte"], asked="kérek")


def test_a_wish_that_nobody_takes_up_is_let_go_after_three_turns():
    thread = Thread()
    step(thread, "Kérek egy körtét Zsombor táskájára!", kept("yes", PEAR))
    on = kept("yes", dict(PEAR, id=1, now=False))  # The model keeps repeating it.
    seen = [step(thread, "Ma palacsinta volt.", on).decisions for _ in range(5)]
    assert seen == [("act",), ("offer",), ("rest",), (), ()]
    assert not thread.note.wishes and thread.note.gone == ("körte Zsombor táskájára",)
    step(thread, "Lekvárral.", kept("yes", PEAR))  # Found again in the old turns.
    assert not thread.note.wishes
    step(thread, "Mégis kérek egy körtét!", kept("yes", PEAR))
    assert decided(thread.note) == ["act"]


def test_it_is_let_go_after_ninety_seconds_and_a_turn_in_progress_does_not_change():
    clock = Clock()
    thread = Thread(clock)
    step(thread, "Kérek egy körtét!", kept("yes", PEAR))
    clock.now += 89
    before = thread.view()
    clock.now += 5
    assert before.block and thread.view() == before  # The early start and chat() read the same.
    thread.heard("Na")
    assert thread.view().block == ""


def test_the_age_survives_a_wake_up():
    clock = Clock()
    thread = Thread(clock)
    step(thread, "Kérek egy körtét!", kept("yes", PEAR))
    clock.now += 50
    left = json.loads(json.dumps(thread.leave()))
    clock.now += 30
    assert Thread.wake(left, 30, clock).note.wishes
    clock.now += 20
    assert not Thread.wake(left, 50, clock).note.wishes


@pytest.mark.parametrize("said", ["Mindegy.", "Nem kell már!", "Na jó, hagyjuk."])
def test_a_waived_wish_goes_at_once_without_a_model(said):
    thread = Thread()
    step(thread, "Kérek egy körtét!", kept("yes", PEAR))
    step(thread, said)
    assert not thread.note.wishes


def test_the_keeper_hears_a_waiver_in_other_words_and_what_runs_stays():
    note = notes.Note(wishes=(Wish(1, "körte"), Wish(2, "alvó királynő", state="running", sure=True)))
    note = merge(note, kept("yes", dict(id=1, want="körte", state="waived"), dict(id=2, want="alvó királynő", state="waived")), "Nem, várjuk meg a másikat!")
    assert [w.want for w in note.wishes] == ["alvó királynő"] and note.gone == ("körte",)


def test_what_runs_stays_until_the_tool_tells_its_end():
    note = notes.Note(wishes=(Wish(1, "alvó királynő", state="running", sure=True),))
    for _ in range(6):
        note = notes.replied(note, "Jó!")
    assert decided(note) == ["wait"]
    assert notes.tools(note, [("self_bag_magic_status", "{}", "Varázslat folyamatban: alvó királynő", False)]).wishes[0].state == "running"
    for call in (("self_bag_magic_status", "{}", "Nincs futó varázslat.", False), ("self_bag_magic_cancel", "{}", "Megszakítottam a varázslatot.", False),
                 ("self_bag_magic", '{"description": "sárkány"}', "Elindítottam.", False)):
        assert next(w for w in notes.tools(note, [call]).wishes if w.id == 1).state == "done"


def test_what_runs_does_not_run_for_ever():
    clock = Clock()
    thread = Thread(clock)
    step(thread, "Kérek egy körtét!", kept("yes", PEAR))
    step(thread, "Rajzold!", tools=[("self_bag_magic", '{"description": "körte"}', "Elindítottam.", False)])
    clock.now += 300
    assert thread.note.wishes
    clock.now += 400
    assert not thread.note.wishes


def test_a_mention_is_no_wish():
    deer = dict(want="szarvas rajza", known=["szarvas"])
    for asked in ("", "rajzolj szarvast"):  # Nobody said so.
        assert not merge(notes.Note(), kept("yes", dict(deer, asked=asked)), "Hajnalban van ott egy szarvas a réten.").wishes
    assert not merge(notes.Note(), kept("yes", dict(deer, asked="szarvast kérek", now=False)), "Szarvast kérek!").wishes
    assert merge(notes.Note(), kept("yes", dict(deer, asked="szarvast kérek")), "Szarvast kérek!").wishes


def test_what_was_heard_badly_is_never_done_until_it_is_said_clearly():
    deer = dict(want="szarvas", asked="szarvast kérek")
    for answer in (kept("unclear", deer), kept("yes", dict(deer, clear=False)), kept("yes", dict(deer, asked="hajna szarvast van ott"))):
        note = merge(notes.Note(), answer, "Hajna szarvast kérek van ott.")
        assert decided(note) == ["check"] and "never do it on this alone" in notes.block(note)
        assert decided(merge(note, kept("yes", dict(deer, id=1, clear=False)))) == ["check"]
        assert decided(merge(note, kept("yes", dict(deer, id=1)))) == ["act"]


def test_an_older_wish_is_never_done_and_offered_once_when_there_is_room():
    old = Wish(1, "szarvas", quiet=1)
    assert "do not do it" in notes.block(notes.Note(wishes=(old,)))
    for busy in (notes.Note(wishes=(old, Wish(2, "körte"))), notes.Note(wishes=(old,), unclear=1), notes.Note(wishes=(old,), aside=True)):
        assert decided(busy)[0] == "rest" and "szarvas" not in notes.block(busy)
    assert decided(notes.replied(notes.Note(wishes=(old,)), "Szarvast is szerettél volna?", offered={1})) == ["rest"]


def test_one_missing_piece_is_asked_for_once():
    bag = dict(want="alvó királynő", missing="melyik táskára", kind="bag", state="asked", asked="kérek")
    for reply in ("Nem értettem. Elmondod még egyszer?", "Szép lesz! És te hogy vagy?", "Jó!"):  # None of them asked for the bag, whatever the keeper says.
        thread = Thread()
        step(thread, "Alvó királynőt kérek!", kept("yes", bag), reply)
        view = thread.view()
        assert view.decisions == ("ask",) and "ONE short question" in view.block
    thread = Thread()
    step(thread, "Alvó királynőt kérek!", kept("yes", bag), "Melyik táskára tegyem?")
    assert thread.view().decisions == ("left",)


def test_a_correction_does_not_open_the_question_again():
    note = notes.Note(wishes=(Wish(1, "sárga autó", ("sárga",), "melyik táskára", "bag", state="asked", asks=1),))
    corrected = merge(note, kept("yes", dict(id=1, want="piros autó", missing="melyik táskára", kind="bag")), "Nem a sárgát, a pirosat!")
    assert decided(corrected) == ["left"] and "give or correct another piece" in notes.block(corrected)
    assert decided(merge(note, kept("yes", dict(id=1, want="piros autó Panni táskájára")), "A pirosat, Panniéra!")) == ["act"]


def test_in_place_of_say_it_again():
    said = {1: "alvó királynő a táskára, ugye?", 2: "..., vagy ...?"}
    for unclear, instead in said.items():
        assert instead in notes.block(notes.Note(wishes=(ASKED,), unclear=unclear))
        assert "did not hear it well" in notes.block(notes.Note(unclear=unclear)) and "zaj" not in notes.block(notes.Note(unclear=unclear))


def test_a_picture_under_another_name_closes_the_wish_of_the_same_bag():
    hug = Wish(1, "ölelkezős kép Panni táskájára", ("ölelkezős", "Panni táskája"))
    shown = ("self_bag_show_anim", '{"anim": "Macik", "bag": "Panni táskája"}', "true", False)
    assert notes.tools(notes.Note(wishes=(hug,)), [shown]).wishes[0].state == "done"
    other = notes.Note(wishes=(hug,))
    assert notes.tools(other, [("self_bag_show_anim", '{"anim": "Macik", "bag": "Zsombor"}', "true", False)]) is other
    two = notes.tools(notes.Note(wishes=(hug, Wish(2, "macik Panni táskájára", ("macik",)))), [shown])
    assert {w.id: w.state for w in two.wishes} == {1: "open", 2: "done"}  # A common word comes before the bag.
    nowhere = notes.Note(wishes=(Wish(1, "ölelkezős kép"),))
    assert notes.tools(nowhere, [("self_bag_show_anim", '{"anim": "Macik"}', "true", False)]).wishes[0].state == "done"


def test_the_two_freshest_wishes_have_a_line_each():
    note = notes.Note(wishes=(Wish(1, "sárkány", state="impossible", why="x", sure=True, quiet=2), Wish(2, "körte"), Wish(3, "királynő", state="running", sure=True, quiet=1)))
    lines = [line for line in notes.block(note).splitlines() if "want" in line and line.startswith("- ")]
    assert len(lines) == 2 and "körte" in lines[0] and "királynő" in lines[1]


# --- What the trial with invented families showed --------------------------------------------------------------------------------

WHICH = "3 táska van bekapcsolva: Panni táskája, Zsombor táskája, Emma táskája. Melyikre varázsoljak? Kérdezd meg a felhasználót, és hívd újra az eszközt."
NOT_THERE = "Nem találok ilyen animációt: teknős. Ha kéred, varázsolok ilyet (self.bag.magic)."


def test_nothing_that_changes_something_is_ever_guessed():
    asked = notes.Note(wishes=(Wish(1, "kép", (), "mi legyen rajta", "object", state="asked", asks=1),))
    assert decided(asked) == ["left"]
    block = notes.block(asked)
    assert "never choose" in block and "likeliest yourself" not in block


def test_an_answer_for_one_piece_leaves_the_other_open_for_a_question():
    note = notes.Note(wishes=(Wish(1, "kép", (), "mi legyen rajta", "object", state="asked", asks=1),))
    assert "another piece" in notes.block(note) and "does not replace this one" in notes.block(note)
    note = merge(note, kept("yes", dict(id=1, want="teknős", known=["teknős"], missing="melyik táskára", kind="bag")), "Egy teknős!")
    assert decided(note) == ["ask"]


@pytest.mark.parametrize("result", [WHICH, WHICH.replace("Emma táskája", ", ".join(f"Valaki{n} táskája" for n in range(12)))])
def test_a_tool_that_asks_back_has_not_begun(result):
    call = ("self_bag_magic", '{"description": "egy teknős", "bag": ""}', result, False)
    note = notes.tools(notes.Note(wishes=(Wish(1, "teknős"),)), [call])
    assert (note.wishes[0].state, note.wishes[0].kind) == ("open", "bag") and decided(note) == ["ask"]
    assert not notes.tools(notes.Note(), [call]).wishes
    busy = "Most nem indíthatok újat, mert már fut egy varázslat. Varázslat folyamatban: «egy bagoly»."
    assert notes.tools(note, [("self_bag_magic", '{"description": "egy teknős"}', busy, False)]).wishes[0].state != "running"


def test_only_a_tool_can_say_that_something_runs():
    note = merge(notes.Note(), kept("yes", dict(want="teknős", state="running")))
    assert note.wishes[0].state == "open"
    begun = notes.tools(notes.Note(), [("self_bag_magic", '{"description": "egy teknős", "bag": "Panni táskája"}', "Elindítottam a varázslatot.", False)])
    assert [(w.state, w.want) for w in begun.wishes] == [("running", "egy teknős Panni táskája")]


def test_a_drawing_that_the_child_has_seen_has_ended():
    note = notes.Note(wishes=(Wish(1, "teknős", state="running", sure=True),))
    assert merge(note, kept("yes", dict(id=1, want="teknős", state="open"))).wishes[0].state == "running"
    assert merge(note, kept("yes", dict(id=1, want="teknős", state="done")), "Juhú, ott a teknős!").wishes[0].state == "done"
    ready = "A varázslat kész: egy teknős. A válaszod után elhallgatok, felteszem a táskára."
    assert notes.tools(note, [("self_bag_magic_status", "{}", ready, False)]).wishes[0].state == "done"


def test_what_runs_is_not_claimed_to_run_still_and_holds_nothing_back():
    block = notes.block(notes.Note(wishes=(Wish(1, "bagoly", state="running", sure=True, quiet=1), Wish(2, "teknős Panni táskájára"))))
    assert "already being done" not in block and "do not say that it is still being drawn" in block and "holds back no other wish" in block


def test_a_waiting_wish_does_not_age_while_a_drawing_runs():
    clock = Clock()
    thread = Thread(clock)
    step(thread, "Varázsolj egy baglyot!", tools=[("self_bag_magic", '{"description": "bagoly"}', "Elindítottam.", False)])
    step(thread, "És kérek egy teknőst!", kept("yes", dict(want="teknős")))
    for _ in range(6):  # The model leaves it out, and time goes by.
        assert "offer" not in step(thread, "Olvastam egy könyvet.", kept("yes")).decisions
        clock.now += 40
    assert {w.want for w in thread.note.wishes} == {"bagoly", "teknős"}
    owl = next(w.id for w in thread.note.wishes if w.want == "bagoly")
    step(thread, "Ott a bagoly!", kept("yes", dict(id=owl, want="bagoly", state="done"), dict(id=9, want="teknős", now=False)))
    assert "offer" in step(thread, "De szép!").decisions
    assert "teknős" in [w.want for w in thread.note.wishes]  # The answer to the offer is still to come.


@pytest.mark.parametrize("reply,lost", [("Szeretnél telefonálni?", ""), ("Telefonál a nagyi", ""), ("Elvesztettem a fonalat.", "lost"), ("Hol is a fonal?", "lost")])
def test_only_the_thread_is_a_thread(reply, lost):
    assert notes.replied(notes.Note(), reply).lost == lost


@pytest.mark.parametrize("words", ["Állítsd halkabbra a zenét a szobában!", "Állíts be egy ébresztőt holnap reggel hétre!", "Hívd fel nekem a nagymamát most!", "Olvass fel nekem egy rövid mesét!",
                                   "Egy teknőst varázsolni a Panni táskájára", "Nézd meg nekem az időjárást holnapra!", "Csináljunk együtt egy nagy tornyot!", "Vigyél el engem a nagy játszótérre!",
                                   "Te most rajzoljál nekem egy teknőst!", "Szeretnék ma este sokáig játszani veled"])
def test_a_clear_longer_wish_is_not_doubted(words):
    note = merge(notes.Note(), kept("yes", dict(want="valami", asked=words)), words)
    assert decided(note) == ["act"]


@pytest.mark.parametrize("words", ["Hajnalban van ott egy szarvas a réten", "Tegnap a nagy hold nagyon szép volt", "Kedden rossz idő lesz egész nap"])
def test_a_statement_is_not_certain_but_not_called_badly_heard(words):
    note = merge(notes.Note(), kept("yes", dict(want="valami", asked=words)), words)
    assert decided(note) == ["check"] and "badly" not in notes.block(note)


def test_what_is_not_in_the_gallery_can_be_drawn():
    failed = notes.tools(notes.Note(wishes=(Wish(1, "teknős Panni táskájára"),)), [("self_bag_show_anim", '{"anim": "teknős"}', NOT_THERE, False)])
    for note in (failed, merge(notes.Note(), kept("yes", dict(want="teknős", state="impossible", why="nincs a galériában, de varázsolhat")))):
        assert decided(note) == ["act"] and "cannot work" not in notes.block(note) and "varázsol" in notes.block(note)
    limit = merge(notes.Note(), kept("yes", dict(want="teknős", state="impossible", why="elfogyott a mai keret")))
    assert decided(limit) == ["say"]


def test_one_excuse_until_a_clear_sentence():
    note = merge(notes.Note(about="teknősök"), kept("unclear", about="zagyva"), "Zsák pont fák is.")
    assert note.about == "teknősök"
    first = notes.block(note)
    assert "once" in first and "zaj" not in first
    note = merge(notes.replied(note, "Egy kicsit elvesztettem a fonalat."), kept("unclear"))
    second = notes.block(note)
    assert "fonal" not in second and "teknősök" in second and "already said" in second
    note = merge(note, kept("yes"))
    assert not note.excused
    note = notes.replied(note, "Bocsi, nem hallottam jól.")
    assert note.excused and "fonal" not in notes.block(note)


def test_words_not_for_robi_bring_no_excuse():
    block = notes.block(notes.Note(unclear=2, aside=True))
    assert "not meant for you" in block and "not understood" not in block


BUSY = ["Most nem indíthatok újat, mert már fut egy varázslat. Varázslat folyamatban: «egy bagoly». Amíg ez fut, újat nem indíthatok.",
        "Most nem indíthatok újat, előbb az előzőt teszem fel. A varázslat kész: egy bagoly."]


@pytest.mark.parametrize("busy", BUSY)
@pytest.mark.parametrize("held", [(), (Wish(2, "teknős Panni táskájára"),)])
def test_a_wish_in_the_queue_is_remembered_until_its_turn(busy, held):
    note = notes.Note(wishes=(Wish(1, "bagoly", state="running", sure=True), *held))
    note = notes.tools(note, [("self_bag_magic", '{"description": "egy teknős", "bag": "Panni táskája"}', busy, False)])
    turtle = next(w for w in note.wishes if "teknős" in w.want)
    assert turtle.waits and turtle.state == "open" and notes.decide(note, turtle) == "next"
    note = merge(notes.replied(note, "Jó, sorban!"), kept("yes", dict(id=turtle.id, want="teknős Panni táskájára", now=False)), "Köszi!")
    note = merge(notes.replied(note, "Szívesen!"), kept("yes", dict(id=1, want="bagoly", state="done")), "Ott a bagoly!")
    turtle = next(w for w in note.wishes if "teknős" in w.want)
    assert notes.decide(note, turtle) == "next" and "begin this one now" in notes.block(note) and "last try failed" not in notes.block(note)
    begun = notes.tools(note, [("self_bag_magic", '{"description": "egy teknős", "bag": "Panni táskája"}', "Elindítottam a varázslatot.", False)])
    assert [(w.state, w.waits) for w in begun.wishes if "teknős" in w.want] == [("running", False)]


def test_a_queued_wish_can_be_waved_off():
    note = notes.Note(wishes=(Wish(1, "bagoly", state="running", sure=True), Wish(2, "teknős", waits=True)))
    assert "teknős" not in [w.want for w in merge(note, kept("yes", dict(id=2, want="teknős", state="waived")), "A teknős már nem kell.").wishes]


# --- The figures ----------------------------------------------------------------------------------------------------------------

def row(user, reply, minute=0, tools=(), **more):
    return dict(ts=f"2027-03-09T16:{minute:02}:00+01:00", session_id="s", user=user, assistant=reply, tools=list(tools), **more)


def test_the_figures_of_a_day():
    show = dict(name="self_bag_show_anim", arguments={}, result="true")
    rows = [row("Tegyél fel egy képet!", "Milyen képet szeretnél?"), row("Kutyásat.", "Ezt nem értettem. Elmondod még egyszer?", 1), row("Kutyásat!", "Mondd még egyszer, légyszi!", 2),
            row("Kutya!", "Kész, fent van!", 3, [show], thread={"mode": "on", "ms": [1000, 2000]}), row("Tedd fel a macskát!", "Kész!", 9, [show]),
            row("Hány óra?", "Négy óra.", 10, [dict(name="get_time", arguments={}, result="16")])]
    assert figures.of_day(rows) == {"turns": 6, "unclear": 2, "twice": 1, "back": 1, "done": 2, "taken": 2.5, "calls": 2, "seconds": 1.5, "modes": ["off", "on"]}
    assert figures.of_day([])["taken"] is None


def test_the_replay_walks_through_a_talk(tmp_path):
    from tools import thread_replay
    path = tmp_path / "day.jsonl"
    path.write_text(json.dumps(row("Tegyél fel egy képet!", "Ezt nem értettem. Mondd még egyszer!")) + "\n" + json.dumps(row("Kutyát!", "Hogy mondtad?", 1)) + '\n{"cut', encoding="utf-8")
    said = []
    found = thread_replay.replay(thread_replay.read(path), says(kept("yes", dict(want="kutyás kép", missing="melyik táskára", kind="bag", asked="Tegyél fel"))), said.append)
    assert found["turns"] == 2 and found["ask"] == 1 and found["say it again, avoided"] == 1
    assert any("missing: melyik táskára -> asks" in line for line in said)


def test_what_was_overheard_is_read_once_in_the_next_turn():
    clock = [0.0]
    thread = Thread(lambda: clock[0])
    thread.heard("Rajzolj valamit!")
    assert thread.view(sent=True).block == ""
    thread.overheard("Kutyásat!")
    thread.tools([("get_time", "", "10:00", False)])
    assert "Kutyásat" not in thread.view(sent=True).block  # The second request of the same turn.
    thread.replied("Mit rajzoljak?", [("Child", "Rajzolj valamit!"), ("Robi", "Mit rajzoljak?")])
    thread.overheard("És nagyot.")  # The model is through, but nothing has sounded yet.
    thread.heard("Mondtam már!")
    block = thread.view(sent=True).block
    assert '"Kutyásat!", then "És nagyot."' in block and "Never begin" in block and not thread.note.wishes
    thread.replied("Kutyát, ugye?", [("Child", "Mondtam már!"), ("Robi", "Kutyát, ugye?")])
    thread.heard("Igen.")
    assert "Kutyásat" not in thread.view().block


def test_what_was_overheard_long_ago_is_forgotten():
    clock = [0.0]
    thread = Thread(lambda: clock[0])
    for words in ("egy", "kettő", "három", "négy"):
        thread.overheard(words)
    thread.heard("Szia!")
    assert '"kettő", then "három", then "négy"' in thread.view().block
    clock[0] = 91
    thread.heard("Szia!")
    assert thread.view().block == ""
