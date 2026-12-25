"""How memories fade: ages, spoken time, the nightly condensing, and that what was deleted stays deleted. All data is made up."""
import json
import os
import time
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest

from core.utils import memory_digest, memory_fade as fade
from core.utils.history_store import HistoryStore, atomic_json
from core.utils.memory_digest import MemoryDigest

FRIDAY = date(2026, 12, 25)


@pytest.mark.parametrize("today,day,part,expected", [
    ("2026-12-25", "2026-12-25", "reggel", "ma reggel"), ("2026-12-25", "2026-12-24", "este", "tegnap este"),
    ("2026-12-25", "2026-12-23", "délután", "tegnapelőtt délután"), ("2026-12-25", "2026-12-24", "bármi", "tegnap"),
    ("2026-12-25", "2026-12-22", "este", "kedden"), ("2026-12-25", "2026-12-19", "este", "múlt szombaton"),
    ("2026-12-25", "2026-12-18", "", "múlt hét végén"), ("2026-12-25", "2026-12-14", "", "múlt hét elején"),
    ("2026-12-25", "2026-12-16", "", "múlt hét közepén"), ("2026-12-25", "2026-12-13", "", "két hete"),
    ("2026-12-25", "2026-12-06", "", "pár hete"), ("2026-12-25", "2026-11-23", "", "pár hete"),
    ("2026-12-25", "2026-11-22", "", "múlt hónapban"), ("2026-12-25", "2026-10-31", "", "még ősszel"),
    ("2026-12-25", "2026-07-10", "", "még a nyáron"), ("2026-12-25", "2026-04-10", "", "még tavasszal"),
    ("2026-11-20", "2026-09-05", "", "pár hónapja"), ("2026-12-25", "2026-02-01", "", "még az év elején"),
    ("2027-01-01", "2026-12-31", "este", "tegnap este"), ("2027-01-01", "2026-12-28", "", "hétfőn"),
    ("2027-01-02", "2026-12-26", "", "múlt hét végén"), ("2027-01-28", "2026-12-20", "", "múlt hónapban"),
    ("2027-02-10", "2026-12-20", "", "pár hónapja"), ("2027-01-10", "2026-08-01", "", "még a nyáron"),
    ("2027-07-10", "2026-07-20", "", "tavaly nyáron"), ("2027-12-25", "2025-07-01", "", "két éve"),
    ("2030-12-25", "2025-07-01", "", "évekkel ezelőtt"),
    # The clocks change on 28 March and 25 October 2027.
    ("2027-03-29", "2027-03-28", "hajnalban", "tegnap hajnalban"), ("2027-10-26", "2027-10-25", "", "tegnap"),
])
def test_spoken_time(today, day, part, expected):
    assert fade.spoken(date.fromisoformat(day), date.fromisoformat(today), part) == expected


def test_every_day_of_three_years_has_words_without_a_date():
    for age in range(1100):
        for start in (date(2028, 2, 29), date(2027, 1, 1), date(2026, 12, 31)):
            for span in ("day", "week", "month"):
                if span == "day" or age >= 14:
                    words = fade.spoken(start - timedelta(age), start, span=span)
                    assert words and not any(c.isdigit() for c in words)


def test_day_parts():
    assert [fade.day_part(h) for h in (0, 3, 5, 9, 12, 14, 18, 22)] == ["éjjel", "hajnalban", "reggel", "délelőtt", "délben", "délután", "este", "éjjel"]


def note(day, text, importance=2, **more):
    return dict(id=f"{day}/{text}", date=str(day), text=text, importance=importance, edited=False, open=False, **more)


def shown(notes, today=FRIDAY, size=5000):
    return fade.render(dict(notes=notes), size, today)


def test_detail_by_age():
    for age, count in ((0, 5), (1, 5), (2, 5), (3, 3), (9, 3)):
        day = FRIDAY - timedelta(age)
        lines = shown([note(day, f"Emlék {i}", 1 + (i > 2)) for i in range(5)]).splitlines()
        assert len(lines) == count, age
        assert any("Emlék 4" in line for line in lines)


def test_boundaries_of_weeks_and_months():
    days = [note(date(2026, 11, 1) + timedelta(n), f"n{n}") for n in range(50)]
    def split(today):
        return {p: len(n) for p, n in fade.periods(dict(notes=days), today).items()}
    assert split(date(2026, 12, 6)) == {"2026-10": 1, "2026-W45": 7, "2026-W46": 7, "2026-W47": 7, "2026-W48": 7}  # 1 November is in October's last week.
    assert split(date(2026, 12, 12))["2026-W48"] == 7 and "2026-W49" not in split(date(2026, 12, 9))
    assert "2026-W49" in split(date(2026, 12, 10))  # The Sunday was four days ago.
    assert "2026-11" not in split(date(2026, 12, 12)) and split(date(2026, 12, 13))["2026-11"] == 28
    # Over the new year: the week of 31 December belongs to its Thursday.
    new_year = [note(date(2026, 12, 28) + timedelta(n), f"u{n}") for n in range(7)]
    assert set(fade.periods(dict(notes=new_year), date(2027, 1, 7))) == {"2026-W53"}
    assert set(fade.periods(dict(notes=new_year), date(2027, 1, 17))) == {"2026-12"}


def test_recent_memories_keep_their_share():
    old = [note(date(2026, 1, 1) + timedelta(n), f"Nagyon régi, nagyon fontos emlék a {n}. napról", 3) for n in range(200)]
    fresh = [note(FRIDAY - timedelta(1), f"Friss apróság {n}", 1) for n in range(8)]
    text = shown(old + fresh, size=1500)
    assert len(text) <= 1500 and text.count("Friss apróság") == 8 and "Nagyon régi" in text
    pinned = [dict(n, pinned=True) for n in old]
    text = shown(pinned + fresh, size=1500)
    assert len(text) <= 1500 and text.count("Friss apróság") == 8  # Not even many pinned ones.
    assert len(shown(old, size=1500)) > 1300  # What a group leaves is used by the others.
    assert shown(old + fresh, size=5) == ""


@pytest.mark.parametrize("text,good", [
    ("Peti sárkányt épített a nagyapjával.", True), ("Zsófi sárkányt épített.", False), ("Peti 12 sárkányt épített.", False),
    ("Peti repülőgépet vásárolt magának Bécsben.", False), ("Peti tegnap sárkányt épített.", False),
    ("Peti és a nagyapja sárkányt építettek.", True), ("Petinek nagyon hiányzott valamilyen különleges ajándék.", False),
])
def test_condensed_sentences_need_support(text, good):
    assert fade.supported(text, ["Peti a nagyapjával sárkányt épített."], ["Peti", "Zsófi"]) is good


# The nightly work

@pytest.fixture
def robot(tmp_path, monkeypatch):
    clock = dict(now=datetime(2026, 12, 25, 0, 30))

    class Day(date):
        @classmethod
        def today(cls):
            return date(clock["now"].year, clock["now"].month, clock["now"].day)

    monkeypatch.setattr(memory_digest, "date", Day)
    monkeypatch.setattr(memory_digest, "local_ts", lambda: clock["now"].astimezone().isoformat(timespec="seconds"))
    config = {"history": {"dir": tmp_path / "history"}, "plugins": {"family_memory": {"file": str(tmp_path / "family.json")}}}
    history = HistoryStore(config)
    path = tmp_path / "memories.json"

    class Robot:
        def start(self):
            self.job = MemoryDigest(config, history, self.llm, path)

        def notes(self, notes, household="home"):
            data = json.loads(path.read_text()) if path.exists() else {"households": {}}
            data["households"][household] = dict(notes=notes, digested_days=[])
            atomic_json(path, data)

        def entry(self, household="home"):
            return json.loads(path.read_text())["households"][household]

        def night(self, days=1):
            clock["now"] += timedelta(days)
            self.job.run()

        def page(self, household="home"):
            return self.job.page(household)["notes"]

        calls = property(lambda self: self.llm.response_no_stream.call_count)

    it = Robot()
    it.clock, it.history, it.path, it.llm = clock, history, path, Mock()
    it.llm.response_no_stream.side_effect = lambda system, prompt: answer(prompt)
    it.start()
    yield it
    history.close()


def answer(prompt):
    """Two sentences, the first two notes each in one of them. A model that behaves."""
    lines = [line.split(") ", 1)[1] for line in prompt.splitlines()]
    return json.dumps([dict(text=lines[0], importance=3, **{"from": [1, 3]}), dict(text=lines[1], importance=2, **{"from": [2]})])


def week(monday, count=6, name="Emlék"):
    return [note(date.fromisoformat(monday) + timedelta(n % 7), f"{name} szól valamiről: {chr(65 + n) * 3}") for n in range(count)]


def test_a_week_is_condensed_once(robot):
    robot.notes(week("2026-12-07"))
    before = robot.path.read_bytes()
    robot.job.run()
    robot.job.run()
    assert robot.calls == 1
    assert robot.job.backup.read_bytes() == before
    entry = robot.entry()
    assert len(entry["notes"]) == 6 and entry["notes"][0]["text"].endswith("AAA")  # The originals, where an older server reads them.
    assert [e["kind"] for e in entry["fade_log"]] == ["done"]
    page = robot.page()
    assert [n["group"] for n in page] == ["fading"] * 2 + ["silent"] * 3
    assert page[0]["when"] == "két hete" and [s["date"] for s in page[0]["sources"]] == ["dec. 7.", "dec. 9."]
    text = robot.job.prompt("home")
    assert text.count("\n") == 1 and "dec" not in text
    for _ in range(3):
        robot.night()
    assert robot.calls == 1
    assert [e["kind"] for e in robot.entry()["fade_log"]] == ["done", "nothing"]
    assert robot.job.page("home")["log"][0]["when"] == "dec. 26. – dec. 28."
    assert robot.job.page("home")["log"][1]["text"] == "dec. 7. – dec. 13.: 6 emlékből 2 rövid maradt."


def test_nothing_to_do_costs_no_call(robot):
    robot.notes(week("2026-12-07", 4) + [note(FRIDAY, f"Mai {n}") for n in range(8)])
    robot.job.run()
    assert robot.calls == 0 and len(robot.job.prompt("home").splitlines()) == 12


def test_missed_nights_are_caught_up_a_few_at_a_time(robot):
    robot.notes([n for start in ("2026-06-01", "2026-07-06", "2026-08-03", "2026-09-07", "2026-10-05", "2026-11-30") for n in week(start)])
    robot.job.run()
    assert robot.calls == 4
    assert {r["period"] for r in robot.entry()["faded"]} == {"2026-W49", "2026-10", "2026-09", "2026-08"}  # The newest first.
    robot.night()
    robot.night()
    assert robot.calls == 6


def test_month_takes_the_place_of_its_weeks(robot):
    robot.clock["now"] = datetime(2026, 11, 26, 1)
    robot.notes(week("2026-11-02") + week("2026-11-09"))
    robot.job.run()
    assert {r["period"] for r in robot.entry()["faded"]} == {"2026-W45", "2026-W46"}
    pinned = next(n for n in robot.page() if n["sources"])
    robot.job.mark("home", pinned["id"], "pin")
    robot.clock["now"] = datetime(2026, 12, 12, 1)
    robot.job.run()
    assert robot.calls == 2
    robot.night()
    assert robot.calls == 3
    records = robot.entry()["faded"]
    assert sorted(len(r["notes"]) for r in records) == [1, 2] and records[0]["notes"][0]["id"] == pinned["id"]
    assert all("Emlék" in line for line in robot.job.prompt("home").splitlines()) and "múlt hónapban" in robot.job.prompt("home")
    prompt = robot.llm.response_no_stream.call_args.args[1]
    assert len(prompt.splitlines()) == 12 - len(pinned["sources"])  # Made from the originals, without the pinned one's.


@pytest.mark.parametrize("bad", [TimeoutError(), "nem tudom", "{}", '[{"text":"Emlék szól valamiről: AAA","importance":2}]',
                                 '[{"text":"Zsófi elment a Holdra.","importance":3,"from":[1]}]', '[{"text":"Emlék","importance":2,"from":[99]}]'])
def test_failing_model_leaves_everything_as_it_was(robot, bad):
    robot.notes(week("2026-12-07") + week("2026-11-30"))
    before = robot.job.prompt("home")
    robot.llm.response_no_stream.side_effect = [bad] * 10 if isinstance(bad, str) else bad
    robot.job.run()
    robot.job.run()
    assert robot.calls == 1  # Neither again nor for the other week tonight.
    assert robot.job.prompt("home") == before and "faded" not in robot.entry()
    for _ in range(8):
        robot.night()
    assert robot.calls == 6  # Three nights for each week, then its notes stay.
    kinds = [e["kind"] for e in robot.entry()["fade_log"]]
    assert kinds.count("gave_up") == 2 and kinds.count("failed") == 4
    robot.llm.response_no_stream.side_effect = lambda system, prompt: answer(prompt)
    assert robot.job.fade("home", force=True) == "done"  # The owner's button.


def test_restart_in_the_middle_does_not_ask_again(robot):
    robot.notes(week("2026-12-07"))

    def die(*_):
        raise KeyboardInterrupt
    robot.llm.response_no_stream.side_effect = die
    with pytest.raises(KeyboardInterrupt):
        robot.job.run()
    robot.start()
    robot.job.run()
    assert robot.calls == 1
    robot.llm.response_no_stream.side_effect = lambda system, prompt: answer(prompt)
    robot.night()
    assert robot.calls == 2 and robot.entry()["faded"]
    text = robot.job.prompt("home")
    robot.start()
    assert robot.job.prompt("home") == text


def test_waits_for_talk_and_for_the_summary(robot):
    robot.notes(week("2026-12-07"))
    robot.job.busy = lambda: True
    robot.job.run()
    assert robot.calls == 0 and robot.job.fade("home", force=True) == "busy"
    robot.job.busy = lambda: False
    robot.history.append(dict(ts="2026-12-24T18:00:00", household="home", user="Szia"))
    assert robot.job.fade("home", force=True) == "waiting"
    robot.llm.response_no_stream.side_effect = ["[]", answer("\n".join(f"{n}. (2) Emlék szól valamiről: {c * 3}" for n, c in enumerate("ABC")))]
    robot.job.run()
    assert robot.calls == 2 and robot.entry()["faded"]


@pytest.mark.parametrize("touch", ["edit", "pin", "quiet"])
def test_what_a_person_touched_stays(robot, touch):
    notes = week("2026-12-07", 7)
    robot.notes(notes)
    first = notes[0]["id"]
    robot.job.change("home", first, dict(text="Kézzel írt.")) if touch == "edit" else robot.job.mark("home", first, touch)
    robot.job.run()
    assert notes[0]["text"] not in robot.llm.response_no_stream.call_args.args[1] and "Kézzel" not in robot.llm.response_no_stream.call_args.args[1]
    row = next(n for n in robot.page() if n["id"] == first)
    assert row["used"] is (touch != "quiet") and (row["group"] == "silent") is (touch == "quiet")
    # And the same for a condensed sentence, in the next weeks, too.
    faded = next(n for n in robot.page() if n["sources"])
    robot.job.change("home", faded["id"], dict(text="Ezt én írtam.")) if touch == "edit" else robot.job.mark("home", faded["id"], touch)
    row = next(n for n in robot.page() if n["id"] == faded["id"])
    robot.night(40)
    robot.job.reset("home", "2026-12-07")  # Not even with a new summary of the day.
    after = next(n for n in robot.page() if n["id"] == faded["id"])
    assert after["text"] == row["text"] and after["sources"] == row["sources"] and after["used"] is (touch != "quiet")
    if touch == "quiet":
        robot.job.mark("home", faded["id"], "back")
        assert next(n for n in robot.page() if n["id"] == faded["id"])["used"]


def everything(robot):
    return robot.path.read_text() + robot.job.backup.read_text() + robot.job.prompt("home")


def test_deleting_a_condensed_memory_deletes_its_originals(robot):
    robot.notes(week("2026-12-07"))
    for day in ("07", "09"):
        robot.history.append(dict(ts=f"2026-12-{day}T12:00:00", household="home", user="AAA CCC"))
    entry = robot.entry()
    atomic_json(robot.path, {"households": {"home": dict(entry, digested_days=["2026-12-07", "2026-12-09"])}})
    robot.job.run()
    gone = next(n for n in robot.page() if len(n["sources"]) == 2)
    robot.job.change("home", gone["id"])
    assert "AAA" not in everything(robot) and "CCC" not in everything(robot)
    assert "BBB" in robot.job.prompt("home")  # The other sentence needs no new call.
    robot.job.digest("home", "2026-12-07", force=True)  # The talks of that day are not read again.
    for _ in range(40):
        robot.night()
    assert "AAA" not in everything(robot) and robot.calls == 2  # The month, from what is left.
    assert "AAA" not in robot.llm.response_no_stream.call_args.args[1]


def test_deleting_an_original_removes_what_was_made_from_it(robot):
    robot.notes(week("2026-12-07"))
    robot.job.run()
    robot.job.change("home", robot.entry()["notes"][0]["id"])
    assert "AAA" not in everything(robot)
    assert "CCC" in robot.job.prompt("home")  # Its other original stands for itself until the next night.
    robot.night()
    assert "AAA" not in robot.llm.response_no_stream.call_args.args[1] and robot.calls == 2


def test_an_older_server_deletes(robot):
    robot.notes(week("2026-12-07"))
    robot.job.run()
    data = json.loads(robot.path.read_text())
    assert all({"id", "date", "text", "importance", "edited"} <= n.keys() for n in data["households"]["home"]["notes"])
    data["households"]["home"]["notes"] = [n for n in data["households"]["home"]["notes"] if "AAA" not in n["text"]]
    atomic_json(robot.path, data)
    assert "AAA" not in robot.job.prompt("home") and "AAA" not in json.dumps(robot.page())
    robot.night()
    assert "AAA" not in robot.path.read_text()


def test_deleted_while_the_model_works(robot):
    robot.notes(week("2026-12-07"))
    first = robot.entry()["notes"][0]["id"]

    def slow(system, prompt):
        robot.job.change("home", first)
        return answer(prompt)
    robot.llm.response_no_stream.side_effect = slow
    robot.job.run()
    assert "AAA" not in everything(robot) and "faded" not in robot.entry()


def test_deleted_today_stays_deleted_after_midnight(robot):
    robot.clock["now"] = datetime(2026, 12, 25, 15)
    robot.history.append(dict(ts="2026-12-25T10:00:00", household="home", user="A titok"))
    robot.llm.response_no_stream.side_effect = None
    robot.llm.response_no_stream.return_value = '[{"text":"Titok volt.","importance":2,"when":"délelőtt"},{"text":"Jót játszottak.","importance":2,"when":"este"}]'
    robot.job.digest("home", "2026-12-25", force=True, partial=True)
    gone, kept = robot.entry()["notes"]
    assert gone["when"] == "délelőtt" and kept["when"] == ""  # Nobody talked in the evening.
    robot.job.change("home", gone["id"])
    robot.history.append(dict(ts="2026-12-25T19:00:00", household="home", user="Új mese"))
    robot.llm.response_no_stream.return_value = '[{"text":"Új mesét hallgattak.","importance":2,"when":"este"}]'
    robot.night()
    prompt = robot.llm.response_no_stream.call_args.args[1]
    assert "titok" not in prompt and "Új mese" in prompt
    assert [n["text"] for n in robot.entry()["notes"]] == ["Jót játszottak.", "Új mesét hallgattak."]
    assert "tegnap este: Új mesét" in robot.job.prompt("home")


def test_restore_the_originals(robot):
    robot.notes(week("2026-12-07"))
    robot.job.run()
    row = next(n for n in robot.page() if len(n["sources"]) == 2)
    robot.job.mark("home", row["id"], "restore")
    assert all(text in robot.job.prompt("home") for text in ("AAA", "BBB", "CCC"))
    for _ in range(40):
        robot.night()
    assert robot.calls == 2 and "AAA" not in robot.llm.response_no_stream.call_args.args[1]  # The month, without the restored ones.
    assert "AAA" in robot.job.prompt("home")
    faded = next(n for n in robot.page() if n["note"] == "Már elhalványult.")
    robot.job.mark("home", faded["id"], "back")
    assert next(n for n in robot.page() if n["id"] == faded["id"])["used"]
    with pytest.raises(ValueError):
        robot.job.mark("home", faded["id"], "restore")
    with pytest.raises(KeyError):
        robot.job.mark("home", "nincs", "pin")


def test_run_out_requests(robot):
    robot.notes([dict(note("2026-12-20", "Peti sárkányt kért."), open=True), note("2026-12-20", "Sokat nevettek.")])
    row, = [n for n in robot.page() if n["group"] == "silent"]
    assert not row["used"] and "lejárt" in row["note"] and "sárkány" not in robot.job.prompt("home")
    robot.job.mark("home", row["id"], "back")
    assert "sárkány" in robot.job.prompt("home")


def test_two_households(robot):
    robot.notes(week("2026-12-07"))
    robot.notes(week("2026-12-07", name="Vendég"), "guest")
    robot.job.run()
    assert robot.calls == 2
    for call in robot.llm.response_no_stream.call_args_list:
        assert ("Emlék" in call.args[1]) != ("Vendég" in call.args[1])
    assert "Vendég" not in robot.job.prompt("home") and "Emlék" not in robot.job.prompt("guest")
    guest = robot.page("guest")[0]["id"]
    with pytest.raises(KeyError):
        robot.job.change("home", guest)
    with pytest.raises(KeyError):
        robot.job.mark("home", guest, "pin")


def test_the_clock_change_makes_no_second_night(robot, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Budapest")
    time.tzset()
    try:
        robot.clock["now"] = datetime(2027, 10, 31, 2, 10)
        robot.notes(week("2027-10-04"))
        for minutes in (0, 60, 60, 60):
            robot.clock["now"] += timedelta(minutes=minutes)
            robot.job.run()
        assert robot.calls == 1
        # Deleted at 2:30 in summer time; said at 2:10 in winter time, which is later.
        robot.job.path.write_text(json.dumps({"fading": 1, "households": {"home": dict(notes=[], digested_days=[], closed={"2027-10-31": "2027-10-31T02:30:00+02:00"})}}))
        robot.history.append(dict(ts="2027-10-31T02:10:00+01:00", household="home", user="Később"))
        robot.history.append(dict(ts="2027-10-31T02:10:00+02:00", household="home", user="Korábban"))
        robot.llm.response_no_stream.side_effect = None
        robot.llm.response_no_stream.return_value = "[]"
        robot.night()
        assert "Később" in robot.llm.response_no_stream.call_args.args[1] and "Korábban" not in robot.llm.response_no_stream.call_args.args[1]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_no_memory_text_in_the_log(robot, caplog):
    robot.notes(week("2026-12-07"))
    robot.llm.response_no_stream.side_effect = ['[{"text":"Zsófi a Holdon járt.","importance":3,"from":[1]}]']
    with caplog.at_level("DEBUG"):
        robot.job.run()
    assert "Holdon" not in caplog.text and "Emlék" not in caplog.text and "Condensing" in caplog.text


def test_unwritable_backup_stops_the_first_write(robot, monkeypatch):
    robot.notes(week("2026-12-07"))
    before = robot.path.read_bytes()
    monkeypatch.setattr(memory_digest.shutil, "copyfile", Mock(side_effect=OSError))
    robot.job.run()
    assert robot.path.read_bytes() == before and robot.calls == 0
    assert os.listdir(robot.path.parent).count("memories.before-fading.json") == 0
