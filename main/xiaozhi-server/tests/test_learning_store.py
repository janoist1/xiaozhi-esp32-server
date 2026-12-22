import json
from datetime import date

import pytest

from core.learning import catalog
from core.learning.store import LearningStore

HOME = "home"


@pytest.fixture
def store(tmp_path):
    return LearningStore(tmp_path / "learning.json")


@pytest.mark.parametrize("text, subject", [
    ("Tanuljunk matekot!", "matematika"), ("gyakoroljuk a nyelvtant", "magyar"), ("törit szeretnék", "tortenelem"),
    ("tanuljunk angolul", "angol"), ("fizikát tanulnék", "kornyezet"), ("mesélj egy sárkányról", None),
    ("Matek helyett most angol legyen!", "angol"), ("Inkább magyar legyen, ne matek!", "magyar"),
    ("tanuljunk magyar történelmet", "tortenelem"),
])
def test_find_subject(text, subject):
    assert catalog.find_subject(text) == subject


@pytest.mark.parametrize("text, grade", [
    ("elsős vagyok", 1), ("harmadikos vagyok", 3), ("ötödikes matek", 5), ("negyedik osztályba járok", 4),
    ("7. osztályos vagyok", 7), ("második osztály", 2), ("nyolc éves vagyok", None), ("a harmadik kérdés", None),
    ("Tanuljunk az elsősegélyről!", None), ("Szeretnék elsősorban angolul tanulni.", None), ("a 7-es busz", None),
    ("A tesóm elsős, én hatodikos vagyok.", 6), ("Harmadikba járok.", 3), ("5.-be járok", 5), ("a bátyám nyolcadikos", None),
])
def test_find_grade(text, grade):
    assert catalog.find_grade(text) == grade


def test_every_subject_covers_every_grade():
    for subject in catalog.SUBJECTS:
        for grade in catalog.GRADES:
            assert catalog.topics(subject, grade)


@pytest.mark.parametrize("age, grade", [(5, 0), (6, 1), (7, 1), (8, 2), (14, 8), (16, 10), (40, 10), (None, None)])
def test_grade_for_age(age, grade):
    assert catalog.grade_for_age(age) == grade


def test_child_round_trip_and_lookup(store):
    assert store.children(HOME) == []
    store.save_child(HOME, {"name": "Péti", "grade": 3, "subjects": ["angol", "matematika"]})
    child = store.child(HOME, "peti")
    assert (child["grade"], child["subjects"], child["enabled"], child["homework"]) == (
        3, ["matematika", "angol"], True, "explain")
    assert store.child("other", "Péti") is None


@pytest.mark.parametrize("change", [
    {"grade": 0}, {"grade": True}, {"grade": "3"}, {"subjects": ["alkímia"]}, {"subjects": "angol"}, {"subjects": [1]},
    {"enabled": 1}, {"homework": "never"}, {"name": ""}, {"name": "x" * 41}, {"name": 3}, {"extra": 1},
])
def test_invalid_child(store, change):
    with pytest.raises(ValueError):
        store.save_child(HOME, {"name": "Bence", "grade": 3} | change)
    assert not store.path.exists()


def test_duplicate_and_unknown_child(store):
    store.save_child(HOME, {"name": "Bence"})
    store.save_child(HOME, {"name": "Lili"})
    with pytest.raises(ValueError):
        store.save_child(HOME, {"name": "BENCE"})
    with pytest.raises(ValueError):
        store.save_child(HOME, {"name": "Lili"}, original="Bence")
    with pytest.raises(KeyError):
        store.save_child(HOME, {"name": "X"}, original="Nobody")
    with pytest.raises(KeyError):
        store.delete_child(HOME, "Nobody")


def test_rename_and_delete_carry_progress(store):
    store.save_child(HOME, {"name": "Bence"})
    item = {"subject": "matematika", "topic": "törtek", "status": "practice"}
    store.add_progress(HOME, "Bence", [item], day="2026-12-20")
    store.add_progress(HOME, "", [item], day="2026-12-20")
    store.save_child(HOME, {"name": "Benedek"}, original="bence")
    assert [r["child"] for r in store.progress(HOME, "Benedek")] == ["Benedek"]
    store.delete_child(HOME, "Benedek")
    assert [r["child"] for r in store.progress(HOME)] == [""]


def test_progress_replaces_same_topic_same_day(store):
    item = {"subject": "matematika", "topic": "Törtek", "status": "practice"}
    store.add_progress(HOME, "Bence", [item], day="2026-12-20")
    store.add_progress(HOME, "Bence", [dict(item, topic="törtek", status="good")], day="2026-12-20")
    store.add_progress(HOME, "Bence", [item], day="2026-12-21")
    rows = store.progress(HOME, "Bence")
    assert [(r["day"], r["status"]) for r in rows] == [("2026-12-21", "practice"), ("2026-12-20", "good")]
    store.delete_progress(HOME, rows[0]["id"])
    assert len(store.progress(HOME)) == 1
    with pytest.raises(KeyError):
        store.delete_progress(HOME, rows[0]["id"])


def test_two_stores_share_one_lock(tmp_path):
    assert LearningStore(tmp_path / "a.json").lock is LearningStore(tmp_path / "a.json").lock


def test_scoped_store_rejects_a_symlink(tmp_path):
    (tmp_path / "other.json").write_text('{"households": {}}')
    scoped = LearningStore(tmp_path.resolve() / "learning.json", scoped=True)
    assert scoped.children(HOME) == []
    (tmp_path / "learning.json").symlink_to(tmp_path / "other.json")
    with pytest.raises(ValueError):
        scoped.children(HOME)


def test_old_rows_expire_and_the_list_is_capped(store):
    row = dict(subject="angol", topic="színek", status="new")
    store.add_progress(HOME, "Lili", [row], day="2020-01-01")
    assert store.progress(HOME) == []
    for i in range(110):
        store.add_progress(HOME, "Lili", [dict(row, topic=f"szavak {i}")])
    assert len(store.progress(HOME)) == 100 and "2020-01-01" not in store.path.read_text()


def test_purge_removes_rows_from_disk(store):
    def row(topic, day):
        return dict(id="a", child="Lili", subject="angol", topic=topic, status="new", day=day)

    today = date.today().isoformat()
    store.path.write_text(json.dumps({"households": {HOME: {"children": [], "progress": [
        row("színek", today), row("színek", "2020-01-01"), row("színek", "garbage"), row("színek", "2999-01-01"),
        row("Kossuth utca 12", today), "x"]}, "other": {"children": []}}}))
    store.purge()
    assert store.path.read_text().count("angol") == 1 and len(store.progress(HOME)) == 1
    store.path.write_text("{")
    store.purge()  # Logged, never raised.
    assert store.path.read_text() == "{"


def test_caps_and_damaged_households_on_read(store):
    rows = [dict(id=str(i), child="", subject="angol", topic=f"szavak {i}", status="new", day=date.today().isoformat())
            for i in range(101)]
    store.path.write_text(json.dumps({"households": {
        HOME: {"children": [{"name": f"Gyerek {chr(65 + i)}"} for i in range(13)], "progress": rows},
        "a": {"children": 5, "progress": 7}, "b": "x"}}))
    store.purge()
    assert len(json.loads(store.path.read_text())["households"][HOME]["progress"]) == 100
    assert len(store.children(HOME)) == 12 and store.progress(HOME)[-1]["topic"] == "szavak 1"
    assert store.children("a") == store.progress("a") == []


def test_unwritable_text_elsewhere_does_not_break_a_read(store):
    row = dict(id="a", child="", subject="angol", topic="színek", status="new")
    before = json.dumps({"households": {
        HOME: {"children": [], "progress": [dict(row, day="2020-01-01"), dict(row, day=date.today().isoformat())]},
        "other": {"children": [{"name": "\ud800"}], "progress": []}}})
    store.path.write_text(before)
    assert len(store.progress(HOME)) == 1
    assert store.path.read_text() == before and [p.name for p in store.path.parent.iterdir()] == ["learning.json"]
