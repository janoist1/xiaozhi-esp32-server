import json
import sys
from datetime import date
from unittest.mock import Mock, patch

import pytest
from jinja2 import Template

from core.utils.history_store import HistoryStore
from core.utils.memory_digest import MemoryDigest, date_label, render
from tests.ai_robot_paths import ROOT, load_module


TODAY = date(2026, 12, 20)


@pytest.mark.parametrize("day,expected", [
    ("2026-12-20", "ma"), ("2026-12-19", "tegnap"), ("2026-12-15", "kedden (dec. 15.)"),
    ("2026-12-03", "dec. 3."), ("2026-11-02", "november elején"),
    ("2026-11-12", "november közepén"), ("2026-10-25", "október végén"),
    ("2026-07-12", "2026 nyarán"), ("2025-12-01", "2025 telén"),
])
def test_labels(day, expected):
    assert date_label(day, TODAY) == expected


def test_budget_order_and_template():
    notes = [dict(date="2026-12-19", importance=1, text="Régi"),
             dict(date="2026-12-20", importance=1, text="Friss"),
             dict(date="2026-10-02", importance=3, text="Fontos")]
    expected = "- ma: Friss\n- október elején: Fontos"
    assert render(notes, len(expected), TODAY) == expected
    assert render(notes, 2, TODAY) == ""
    template = Template((ROOT / "prompts/agent-prompt.txt").read_text(encoding="utf-8"))
    assert "<memories>" not in template.render(memories="")
    rendered = template.render(memories=expected)
    assert expected in rendered
    # memories change daily: they must sit after the prompt-cache marker (dynamic part)
    assert rendered.index("<!-- dynamic -->") < rendered.index("<memories>")


@pytest.fixture
def digest(tmp_path):
    config = {"history": {"dir": tmp_path / "history"},
              "plugins": {"family_memory": {"file": str(tmp_path / "family.json")}}}
    history = HistoryStore(config)
    job = MemoryDigest(config, history, Mock(), tmp_path / "memories.json")
    job.family.remember("home", "Peti", age=8)
    history.append(dict(ts="2020-05-01T12:00:00", household="home", user="régi " + "x " * 8000))
    history.append(dict(ts="2020-05-01T13:00:00", household="home", user="új kérdés",
                        tools=[{"name": "home_control", "arguments": {"device": "hidden"}}]))
    history.append(dict(ts=date.today().isoformat(), household="home", user="mai"))
    yield job
    history.close()


def test_job_and_edits(digest):
    digest.llm.response_no_stream.return_value = json.dumps([dict(text="Kirándulást terveznek.", importance=3)])
    digest.run()
    digest.run()
    digest.llm.response_no_stream.assert_called_once()
    prompt = digest.llm.response_no_stream.call_args.args[1]
    assert len(prompt) <= 12000
    assert "Peti" in prompt and "új kérdés" in prompt and "home_control" in prompt
    assert all(x not in prompt for x in ("hidden", "régi", "mai"))
    data = digest.list()["home"]
    assert data["digested_days"] == ["2020-05-01"]
    note, = data["notes"]
    assert not note["edited"] and "Kirándulást" in digest.prompt("home")
    assert not digest.prompt("other")
    digest.change("home", note["id"], dict(text="Túra", importance=1, date="2020-05-01"))
    digest.reset("home", "2020-05-01")
    assert digest.list()["home"]["digested_days"] == []
    assert digest.list()["home"]["notes"][0]["edited"]
    digest.change("home", note["id"])
    assert not digest.list()["home"]["notes"]
    digest.llm.response_no_stream.return_value = "[]"
    digest.run()
    assert digest.list()["home"]["digested_days"] == ["2020-05-01"]


@pytest.mark.parametrize("bad", ["garbage", "{}", TimeoutError()])
def test_retry(digest, bad):
    digest.llm.response_no_stream.side_effect = [bad, "[]"]
    digest.run()
    assert digest.list()["home"]["digested_days"] == []
    assert digest.list()["home"]["failed"] == {"2020-05-01": 1}
    digest.run()
    assert digest.list()["home"]["digested_days"] == ["2020-05-01"]
    assert digest.list()["home"]["failed"] == {}


def test_gives_up_after_attempts(digest):
    digest.llm.response_no_stream.side_effect = TimeoutError()
    for _ in range(3):
        digest.run()
    assert digest.list()["home"]["digested_days"] == ["2020-05-01"]
    digest.run()
    assert digest.llm.response_no_stream.call_count == 3


def test_fenced_json_and_bad_note_skipped(digest):
    digest.llm.response_no_stream.return_value = (
        'Íme:\n```json\n[{"text":"Peti dínót rajzolt.","importance":2},{"text":"x","importance":4}]\n```')
    digest.run()
    note, = digest.list()["home"]["notes"]
    assert note["text"] == "Peti dínót rajzolt."


def test_one_day_per_household(digest):
    digest.history.append(dict(ts="2020-05-02", household="home", user="második nap"))
    digest.history.append(dict(ts="2020-05-01", household="guest", user="vendég"))
    digest.llm.response_no_stream.return_value = "[]"
    digest.run()
    assert digest.llm.response_no_stream.call_count == 2
    assert digest.list()["home"]["digested_days"] == ["2020-05-01"]
    assert digest.list()["guest"]["digested_days"] == ["2020-05-01"]
    assert "Peti" not in digest.llm.response_no_stream.call_args_list[0].args[1]
    digest.run()
    assert digest.list()["home"]["digested_days"] == ["2020-05-01", "2020-05-02"]


def test_prompt_cache_distinguishes_memories():
    with patch.dict(sys.modules, {"config.logger": Mock()}):
        cls = load_module("prompt_manager", "offline_memory_prompt").PromptManager
    manager = cls.__new__(cls)
    manager.config = {}
    manager.base_prompt_template = "{{ memories }}"
    manager.context_data = {}
    manager._get_current_time_info = lambda: ("", "", "")
    manager.logger = Mock()
    manager.CacheType = Mock()
    cache = {}
    manager.cache_manager = Mock()
    manager.cache_manager.get.side_effect = lambda kind, key: cache.get(key)
    manager.cache_manager.set.side_effect = lambda kind, key, text, ttl: cache.update({key: text})
    for value in ("tegnap", "ma", "ma"):
        assert manager.build_enhanced_prompt("Robi", "robot", memories=value) == value
    assert len(cache) == 2


@pytest.mark.parametrize("override", [None, "other"])
def test_digest_provider_selection(monkeypatch, digest, override):
    from core import utils

    factory, guard = Mock(), Mock()
    monkeypatch.setattr(utils, "llm", factory, raising=False)
    monkeypatch.setitem(sys.modules, "core.utils.llm_guard", guard)
    digest.config.update(selected_module={"LLM": "main"}, LLM={"main": {}, "other": {"type": "alternate"}})
    digest.options["llm"] = override
    digest.llm = None
    provider = digest._provider()
    options = digest.config["LLM"][override or "main"]
    factory.create_instance.assert_called_once_with("alternate" if override else "main", options)
    guard.harden_llm_client.assert_called_once_with(provider, options)


def test_digest_today_partial(digest):
    today = date.today().isoformat()
    digest.llm.response_no_stream.return_value = json.dumps([dict(text="Ma dínókról beszélgettek.", importance=2)])
    digest.digest("home", today, force=True, partial=True)
    entry = digest.list()["home"]
    assert [n["date"] for n in entry["notes"]] == [today]
    assert today not in entry["digested_days"]  # redone in full after midnight
    with pytest.raises(ValueError):
        digest.digest("home", "2020-05-01", force=True, partial=True)  # partial is only for today
    with pytest.raises(ValueError):
        digest.digest("home", today)  # a normal digest still refuses an unfinished day


def test_unfinished_requests_run_out():
    def note(text, day, **more):
        return dict(text=text, importance=2, date=day, edited=False, **more)
    today = date(2026, 12, 26)
    notes = [note("Viola gyémántot kért a táskájára.", "2026-12-24", open=True), note("Peti új mesét kért.", "2026-12-25", open=True),
             note("Robi megígérte a hullámot.", "2026-12-24"), note("Együtt ünnepeltek.", "2026-12-24", open=False),
             note("Robi megígérte, hogy segít.", "2026-12-24", open=False), dict(note("Robi ígérete: marad.", "2026-12-20"), edited=True)]
    shown = render(notes, today=today)
    assert "gyémánt" not in shown and "hullám" not in shown
    assert all(text in shown for text in ("új mesét", "ünnepeltek", "segít", "marad"))
    assert len(notes) == 6  # Nothing is deleted.


def test_digest_keeps_the_open_mark(digest):
    digest.llm.response_no_stream.return_value = '[{"text":"Peti  sárkányt kért.","importance":2,"open":true},{"text":"Sokat nevettek.","importance":2,"open":"no"}]'
    digest.digest("home", "2020-05-01")
    assert [(n["text"], n["open"]) for n in digest.list()["home"]["notes"]] == [("Peti sárkányt kért.", True), ("Sokat nevettek.", False)]
