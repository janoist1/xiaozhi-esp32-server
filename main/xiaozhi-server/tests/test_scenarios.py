"""The scenario files are valid and the checks notice what they should. No server and no model."""
from types import SimpleNamespace

import pytest
import yaml

pytest.importorskip("time_machine")
from tools.scenarios import checks, drift
from tools.scenarios.scenario import CASES, load


@pytest.mark.parametrize("path", sorted(CASES.glob("*.yaml")), ids=lambda p: p.stem)
def test_case_loads(path):
    assert load(path)["steps"]


def test_a_step_can_open_and_close_the_board(tmp_path):
    case = tmp_path / "case.yaml"
    case.write_text("steps: [{open_board: true, expect: {words: 0}}, {close_board: true}, {hide_board: true}, {show_board: true}]", encoding="utf-8")
    assert len(load(case)["steps"]) == 4
    case.write_text("steps: [{wait: true, expect: {reply: szám}}]", encoding="utf-8")
    assert load(case)["steps"][0]["wait"]
    case.write_text("steps: [{open_board: true, say: Szia}]", encoding="utf-8")
    with pytest.raises(SystemExit):
        load(case)


@pytest.mark.parametrize("seed", [{}, {"portal": True}])
def test_the_portal_is_on_only_where_the_case_asks_for_it(tmp_path, seed):
    from core import portal
    from tools.scenarios.sandbox import HERE, Sandbox

    text = (HERE / "server_config.yaml").read_text(encoding="utf-8")
    config = yaml.safe_load(text.format(ws_port=1, http_port=2, name="x", packet_ms=6, gateway="g", home="h", portal=Sandbox(tmp_path / "s", "x", SimpleNamespace(base="b"), seed=seed).portal))
    assert bool(portal.origin(config)) is bool(seed) and portal.trusted_proxies(config)


@pytest.mark.parametrize("seed, address", [({}, ""), ({"chess": True}, "http://127.0.0.1:1")])
def test_chess_is_there_only_for_the_cases_that_ask_for_it(tmp_path, monkeypatch, seed, address):
    from tools.scenarios.sandbox import Sandbox

    monkeypatch.setenv("CHESS_URL", "http://127.0.0.1:1")
    assert Sandbox(tmp_path / "s", "x", SimpleNamespace(base="b"), seed=seed).chess == address


def seen(sentences=(), mode=None, board=()):
    row = {"kids": {"mode": mode}} if mode else {}
    turn = SimpleNamespace(reply=" ".join(sentences), sentences=list(sentences), row=row, frames=[(0, list(board))], device_calls=[])
    return checks.Seen(turn=turn, board=list(board), calls=1, family=[{"name": "Zsófi"}], notes=[], home=[])


def test_expectations():
    quiz = {"op": "quiz", "question": "Mi ez?", "choices": ["a", "b", "c"]}
    now = seen(["Szia, Zsófi!"], "quiz", [quiz])
    good = {"reply": "zsófi", "mode": "quiz", "model_calls": 1, "board": {"quiz": 1, "choices": 3}, "family_has": "Zsófi"}
    bad = {"reply": "peti", "mode": "story", "model_calls": 0, "board": "empty", "family_lacks": "Zsófi"}
    assert checks.run(good, now) == []
    assert len(checks.run(bad, now)) == len(bad)


def test_repeated_sentence_is_a_fault_except_in_a_tale():
    twice = ["Én Mikrobi vagyok.", "Én Mikrobi vagyok."]
    assert checks.always(seen(twice))
    assert not checks.always(seen(twice, "story"))


def test_drift_names_settings_but_no_values_or_credentials():
    live = {"story_mode": {"pause_ms": 700}, "selected_module": {"TTS": "A"}, "TTS": {"A": {"api_key": "s3cret", "rate": 1}, "B": {"rate": 2}},
            "ASR": {"x": 1}, "extra": {"password": "s3cret", "size": 5}}
    ours = {"story_mode": {"pause_ms": 1000}, "selected_module": {"TTS": "A"}, "TTS": {"A": {"rate": 1}}}
    assert list(drift.differences(live, ours)) == ["only live  extra.size", "differs    story_mode.pause_ms"]


def test_the_question_about_the_person_is_found_without_its_marks():
    """The voice text has no full stops or exclamation marks at the ends of sentences."""
    from core.kids import lines
    from tools.scenarios import checks

    for step, keys in checks._WHO.items():
        for line in (line for key in keys for line in lines.catalog()[key]):
            assert checks.asked_who(line.format(name="Lili").replace("!", "").replace(".", "") + " Valami más") == step, line
    assert checks.asked_who("Szia Lili Hány lába van egy póknak?") == "no" and checks.asked_who("Te vagy az X, én az O") == "no" and checks.asked_who("És te hány éves vagy?") == "free"


def test_the_open_word_can_be_answered():
    from core.kids import library
    word = library.active("word")[0]
    assert checks.item_of({"kids": {"mode": "game", "item": word["id"]}})["answer"] == word["word"]
    said = seen([f"Majdnem, {word['word']} volt."], mode="game")
    said.item = checks.item_of({"kids": {"item": word["id"]}})
    assert checks.run({"solution_hidden": True}, said)


def test_any_wording_of_a_prepared_line_will_do():
    from core.kids import lines
    for key, values in (("quiz.next", {}), ("group.names", {}), ("group.hello", {"names": "Panni, Lili és Zsombi"})):
        for line in lines.catalog()[key]:
            spoken = "Nahát " + line.format(**values).replace("!", "").replace(".", "")
            assert checks.run({"says": key}, seen([spoken])) == [] and checks.run({"says": [key, "game.end"]}, seen([spoken])), line


def test_a_long_tale_is_no_question_about_the_person():
    line = checks.lines.catalog()["who.confirm"][0]
    first, last = line.split("{name}")[0], line.split("{name}")[-1]
    assert checks.asked_who(line.replace("{name}", "Kovács Anna Mária")) == "confirm"
    assert checks.asked_who(f"{first} {'a király kertje ' * 5} {last}") == "no"
