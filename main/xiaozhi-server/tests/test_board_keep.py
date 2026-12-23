"""Keeping drawings: the store, the tool with its question before a deletion, and the owner's page."""
import asyncio
import importlib
import json
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from core import board
from core.admin.services import Services
from core.agent_policy import AgentPolicy
from core.board import kept
from core.utils import spoken_history
from tests.test_admin_api import GUARD, run

CAT = {"op": "draw", "id": "pic", "back": "meadow", "parts": ["🐱 50 70 50"], "alt": "Cica a kertben"}
DOG = {"op": "draw", "id": "pic", "back": "yard", "parts": ["🐶 50 70 50"], "alt": "Kutya az udvaron"}
TODAY = date(2027, 3, 9)


def numbered(number):
    return dict(CAT, parts=[f"🐱 {number} 70 50"], alt=f"Cica {number}")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return kept.DrawingStore({})


def files(tmp_path):
    return sorted((tmp_path / "data/drawings").iterdir())


def test_an_entry_holds_the_drawing_and_nothing_else(store, tmp_path):
    status, row = store.keep("home", CAT, "Zsófi", TODAY)
    assert status == "kept" and store.list("home") == [row]
    assert row == dict(id=row["id"], title="Cica a kertben", date="2027-03-09", child="Zsófi", op=CAT)
    file, = files(tmp_path)
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


def test_the_same_drawing_is_kept_once(store):
    _, first = store.keep("home", CAT)
    assert store.keep("home", dict(CAT, id="other", alt="Cirmos")) == ("already", first)
    assert store.keep("home", dict(CAT, back="night"))[0] == "kept"
    assert len(store.list("home")) == 2


def test_a_full_store_drops_nothing(store):
    for number in range(kept.LIMIT):
        assert store.keep("home", numbered(number))[0] == "kept"
    status, rows = store.keep("home", DOG)
    assert status == "full" and [row["title"] for row in rows[:3]] == ["Cica 0", "Cica 1", "Cica 2"]
    assert store.keep("home", numbered(7))[0] == "already"
    assert len(store.list("home")) == kept.LIMIT
    assert store.delete("home", rows[0]["id"]) and not store.delete("home", rows[0]["id"])
    assert store.keep("home", DOG)[0] == "kept"


def test_households_and_robots_are_apart(store, tmp_path):
    _, row = store.keep("home", CAT)
    store.keep("../home", DOG)
    isolated = kept.DrawingStore({"_scope_root": str(tmp_path.resolve() / "data/devices/one")})
    isolated.keep("home", DOG)
    assert [r["title"] for r in store.list("home")] == ["Cica a kertben"]
    assert not store.delete("../home", row["id"])
    assert [r["title"] for r in isolated.list("home")] == ["Kutya az udvaron"]
    assert len(files(tmp_path)) == 2
    store.delete_household("home")
    assert store.list("home") == [] and len(store.list("../home")) == len(isolated.list("home")) == 1


@pytest.mark.parametrize("content", [b"{\"drawings\": [", b"[]", b"\xff\xfe", b"{\"drawings\": 3}"])
def test_a_damaged_file_is_set_aside(store, tmp_path, content, caplog):
    store.keep("home", CAT)
    file, = files(tmp_path)
    file.write_bytes(content)
    assert store.list("home") == [] and "set aside" in caplog.text
    store.keep("home", DOG)
    assert [f.read_bytes() for f in files(tmp_path) if "damaged" in f.name] == [content]
    assert [r["title"] for r in store.list("home")] == ["Kutya az udvaron"]
    store.delete_household("home")
    assert files(tmp_path) == []


def lock(monkeypatch, path):
    """No permission to read the file, also for a test that runs as root. Returns its bytes."""
    read = type(path).read_text

    def read_text(self, *args, **kwargs):
        if self.absolute() == path.absolute():
            raise PermissionError(13, "Permission denied")
        return read(self, *args, **kwargs)
    monkeypatch.setattr(type(path), "read_text", read_text)
    return path.read_bytes()


@pytest.mark.parametrize("call", [
    lambda s: s.list("home"), lambda s: s.keep("home", DOG), lambda s: s.delete("home", "any"), lambda s: s.delete_household("home"), lambda s: s.empty("home")])
def test_a_file_that_cannot_be_opened_is_never_touched(store, tmp_path, monkeypatch, call):
    store.keep("home", CAT)
    file, = files(tmp_path)
    before = lock(monkeypatch, file)
    with pytest.raises(kept.Unreadable):
        call(store)
    assert files(tmp_path) == [file] and file.read_bytes() == before


def test_a_damaged_file_that_cannot_be_set_aside_is_not_overwritten(store, tmp_path, monkeypatch):
    store.keep("home", CAT)
    file, = files(tmp_path)
    file.write_text("{")
    monkeypatch.setattr(kept.os, "replace", Mock(side_effect=PermissionError))
    with pytest.raises(kept.Unreadable):
        store.keep("home", DOG)
    assert files(tmp_path) == [file] and file.read_text() == "{"


def test_an_entry_that_is_not_valid_any_more_is_skipped_but_stays(store, tmp_path, caplog):
    store.keep("home", CAT, "Zsófi")
    file, = files(tmp_path)
    data = json.loads(file.read_text())
    old = dict(data["drawings"][0], id="old", op=dict(CAT, back="gone"))
    data["drawings"] += [old, "nonsense", dict(old, date="yesterday", op=CAT)]
    file.write_text(json.dumps(data))
    store.keep("home", DOG)
    assert [r["title"] for r in store.list("home")] == ["Cica a kertben", "Kutya az udvaron"]
    assert "3" in caplog.text and "Cica" not in caplog.text and "Zsófi" not in caplog.text
    assert old in json.loads(file.read_text())["drawings"]


def test_parallel_writes_lose_nothing(store):
    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(lambda n: kept.DrawingStore({}).keep("home", numbered(n % 20))[0], range(40)))
    assert done.count("kept") == 20 and len(store.list("home")) == 20


@pytest.mark.parametrize("title, fits", [
    ("cica", True), ("cicás", True), ("Cicát", True), ("cicás rajz", True), ("kertes cica", True), ("kert", True), ("cica kutya", False),
    ("kutya", False), ("ház", False), ("", True)])
def test_title_words(title, fits):
    assert kept.matches(title, "Cica a kertben") == fits


@pytest.mark.parametrize("said, title, fits", [
    ("lovas", "Lovag a várban", False), ("ló", "Lovag a várban", False), ("fa", "Farkas az erdőben", False), ("fagyi", "Ház és fa", False),
    ("hó", "Hold az égen", False), ("hó", "Hód", False), ("szivárvány", "Szív", False), ("láb", "Labdát rúg", False), ("Anna", "Annamária", False),
    ("cicát", "Cica", True), ("cicákkal", "Cica", True), ("cica", "Cicák", True), ("kertes", "Kert", True), ("kertben", "Kert", True), ("kerttel", "Kert", True),
    ("lovat", "Ló", True), ("lovas", "Ló", True), ("havas", "Hó", True), ("fás", "Fa", True), ("házas", "Ház", True), ("madarat", "Madár", True),
    ("lovagosat", "Lovag", True), ("vár", "Város", False), ("város", "Vár", False), ("városos", "Vár", False), ("váras", "Vár", True),
    ("hal", "Halom", False), ("halas", "Hal", True), ("kert", "Kerék", False), ("bab", "Baba", False), ("babás", "Bab", False), ("babás", "Baba", True),
    ("szék", "Szem", False), ("gomb", "Gomba", False), ("szél", "Szelet", False), ("fű", "Füst", False), ("tűzoltó", "Tűzoltóautó", True), ("robotos", "Robot", True)])
def test_a_word_fits_with_an_ending_only(said, title, fits):
    assert kept.matches(said, title) == fits


@pytest.mark.parametrize("said, title, fits", [
    ("cica", "Kiscica", True), ("cicás", "A kiscica alszik", True), ("cicát", "Kiscicák", True), ("vonat", "Gőzvonat", True), ("vonatos", "Gőzvonatok", True),
    ("hold", "Félhold", True), ("ló", "Hintaló", False), ("vár", "Homokvár", False), ("cica", "Cicanadrág", False), ("kutya", "Kiscica", False),
    ("lovas", "Kislovag", False), ("cica kutya", "Kiscica", False)])
def test_the_last_part_of_a_compound(said, title, fits):
    rows = [dict(id="1", title=title, child="", date="2027-03-09")]
    assert bool(kept.find(rows, title=said, compounds=True)) == fits
    assert not kept.find(rows, title=said) and not kept.matches(said, title, strict=True)


def test_find():
    rows = [dict(id=str(i), title=title, child=child, date=day) for i, (title, child, day) in enumerate([
        ("Cica", "Zsófi", "2027-03-08"), ("Cica a kertben", "", "2027-03-09"), ("Vár", "Bence", "2027-03-09")])]

    def ids(**wanted):
        return "".join(row["id"] for row in kept.find(rows, **wanted))
    assert ids() == "210" and ids(title="cicás") == "10" and ids(title="cica") == "0" and ids(key="1") == "1" and ids(key="9") == ids(key="9", title="cica") == ""
    assert ids(day=kept.day_of("yesterday", TODAY)) == "0" and ids(day=kept.day_of("2027-03-09")) == "21"
    assert ids(child="Zsófié") == "0" and ids(child="Bence", title="cicás") == "1"  # Perhaps his: nobody knows whose it is.
    with pytest.raises(ValueError):
        kept.day_of("kedd")


# --- the tool ---------------------------------------------------------------

@pytest.fixture
def robot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(board.hub, "boards", {})
    with patch.dict(sys.modules, {"config.logger": Mock()}):
        tool = importlib.import_module("plugins_func.functions.board_keep")
        yield Robot(tool)


class Robot:
    def __init__(self, tool, device="a", home="home"):
        self.tool = tool
        self.messages = []
        self.conn = SimpleNamespace(device_id=device, voice_household=home, sentence_id="0", turn_count=0, client_abort=False, config={},
                                    dialogue=SimpleNamespace(dialogue=self.messages), session_id=None, services=None)
        self.board = board.hub.board(device)
        self.board.subscribe()

    def say(self, text):
        self.conn.turn_count += 1
        self.turn()
        self.messages.append(SimpleNamespace(role="user", content=text, tool_calls=None))

    def turn(self):
        self.conn.previous_sentence_id, self.conn.sentence_id = self.conn.sentence_id, str(int(self.conn.sentence_id) + 1)

    def answer(self, *parts, whole=True):
        """The reply goes out in parts, as the voice sends it."""
        self.messages.append(SimpleNamespace(role="assistant", content=" ".join(parts), tool_calls=None))
        for part in parts:
            spoken_history.spoken(self.conn, part)
        if whole:
            spoken_history.finished(self.conn, self.conn.sentence_id)

    def question(self, **wanted):
        """What the server asks before it deletes."""
        self.say("Töröld azt a rajzot!")
        told = asyncio.run(self.tool.board_keep(self.conn, action="delete", **wanted))
        assert told.action == self.tool.Action.RESPONSE and told.result.startswith("not deleted yet"), told.result
        return told.response

    def ask(self, **wanted):
        self.answer(self.question(**(wanted or {"title": "cicás"})))

    def call(self, action, **wanted):
        return asyncio.run(self.tool.board_keep(self.conn, action=action, **wanted)).result

    def draw(self, op):
        self.board.times.clear()
        self.say("Rajzolj!")
        assert self.tool.put(self.conn, self.board, [dict(op)])[0] == "queued"
        self.answer("Tessék!")

    def keep(self, op):
        self.draw(op)
        self.say("Tedd el a rajzot!")
        result = self.call("keep")
        self.answer("Eltettem!")
        return result

    @property
    def rows(self):
        return kept.DrawingStore({}).list("home")


def test_keep_then_show_and_go_on_drawing(robot):
    assert robot.keep(CAT).startswith("kept:")
    assert robot.call("keep").startswith("it was kept already")
    robot.draw(DOG)
    robot.say("Mutasd a cicás rajzot!")
    assert robot.call("show", title="cicás", day="today").startswith("queued")
    assert list(robot.board.scene.items.values()) == [CAT]
    robot.say("Rajzolj mellé egy kutyát!")
    both = dict(CAT, parts=[*CAT["parts"], *DOG["parts"]])
    robot.tool.put(robot.conn, robot.board, [both])
    assert robot.call("keep").startswith("kept:") and [row["op"] for row in robot.rows] == [CAT, both]


def test_nothing_on_the_board_and_nothing_kept(robot):
    robot.say("Tedd el a rajzot!")
    assert robot.call("keep").startswith("not kept: there is no drawing")
    assert robot.call("show", title="cica") == robot.call("list") == "nothing is kept yet. Say so."
    robot.board.publish(1, [dict(CAT, id="scene")])  # The server's own picture in a tale.
    assert "tale" in robot.call("keep") and robot.rows == []


def test_several_fit_and_none_fits(robot):
    for number in range(5):
        robot.keep(numbered(number))
    robot.say("Mutasd a cicás rajzot!")
    result = robot.call("show", title="cicás")
    assert result.startswith("5 fit") and result.count('"id"') == 3 and "Cica 4" in result and "Cica 1" not in result
    assert "no kept drawing fits" in robot.call("show", title="sárkány")
    assert robot.call("show", id=robot.rows[1]["id"]).startswith("queued")
    assert robot.board.scene.items["pic"]["alt"] == "Cica 1"
    assert robot.call("list").startswith("5 kept")
    assert robot.call("show", day="kedd").startswith("invalid")


def test_the_kitten_is_found_but_not_deleted_by_half_its_name(robot):
    robot.keep(dict(CAT, alt="Kiscica"))
    robot.keep(DOG)
    robot.say("Mutasd a mai cicás rajzomat!")
    assert robot.call("list", title="cicás").startswith("1 kept")
    assert robot.call("show", title="cicás", day="today").startswith("queued")
    robot.say("Töröld a cicás rajzot!")
    result = robot.call("delete", title="cicás")
    assert result.startswith("no kept drawing fits") and "Kiscica" in result
    robot.ask(id=robot.rows[0]["id"])
    robot.say("Igen, a cicásat!")
    assert not robot.call("delete").startswith("deleted") and len(robot.rows) == 2


def test_a_yes_that_could_mean_the_kitten(robot):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Kiscica"))
    robot.ask()
    robot.say("Igen, a cicásat!")
    assert not robot.call("delete").startswith("deleted") and len(robot.rows) == 2


def test_when_nothing_fits_the_nearest_are_named(robot, tmp_path):
    for number in range(4):
        robot.keep(numbered(number))
    file, = files(tmp_path)
    data = json.loads(file.read_text())
    data["drawings"][0]["date"] = (date.today() - timedelta(days=1)).isoformat()
    data["drawings"][1]["child"] = "Bence"
    file.write_text(json.dumps(data))
    robot.say("Mutasd a sárkányos rajzot!")

    def named(action="show", title="sárkány", **wanted):
        result = robot.call(action, title=title, **wanted)
        assert result.startswith("no kept drawing fits")
        return "".join(str(n) for n in range(4) if f"Cica {n}" in result)
    assert named() == named("list") == named("delete") == "123"  # The three newest.
    assert named(day="yesterday") == "0" and named(child="Bence") == "1"
    assert named(child="Bence", day="2020-01-01") == "1" and named(day="2020-01-01") == "123"
    for action in ("show", "delete"):
        assert named(action, title="", id="deadbeef") == "123"


def test_a_full_store_names_the_oldest(robot, monkeypatch):
    monkeypatch.setattr(kept, "LIMIT", 4)
    for number in range(4):
        robot.keep(numbered(number))
    result = robot.keep(DOG)
    assert result.startswith("not kept: all 4") and all(f"Cica {n}" in result for n in range(3)) and "Cica 3" not in result


@pytest.mark.parametrize("yes", ["Igen!", "Igen, töröld!", "Igen, töröld ki!", "Persze, nyugodtan.", "Jó.", "Oké!", "Rendben!", "Na jó.", "Jó, törölheted.",
                                 "Aha!", "Ja!", "Ühüm!", "Okés!", "Igenis!", "Igen, kérem!", "Igen, köszönöm!", "Igen, légyszíves!", "Töröljük!",
                                 "Igen, azt!", "Igen, ezt!", "Igen, azt a rajzot!", "Igen, a cicás rajzot!",
                                 "Igen, a cicásat!", "Igen, a cicásat töröld!", "Igen, a cicásat töröld ki!", "Igen, töröld a cicás rajzot!", "[hang: talán Zsófi] Igen."])
def test_a_yes_to_the_question_deletes(robot, yes):
    robot.keep(CAT)
    robot.keep(DOG)
    robot.ask()
    robot.say(yes)
    assert robot.call("delete", title="cica").startswith("deleted")
    assert [row["op"] for row in robot.rows] == [DOG]
    assert not robot.call("delete", title="kutya").startswith("deleted")  # One yes, one drawing.
    assert len(robot.rows) == 1


@pytest.mark.parametrize("said", ["Nem!", "Ne töröld!", "Igen? Miért?", "Rajzolj egy házat!", "Igen, a kutyásat!", "Ööö...", "Igen, mindet!",
                                  "Jó, még egy rajzot!", "Igen, még egy rajzot!", "Jó a rajz!", "Jó az a cica!", "Igen, jó az a cica!", "Rendben, akkor most egy kép",
                                  "Rendben, akkor...", "Jó éjszakát!", "Jó napot!", "Igen, a kutyásat töröld!", "Igen, a", "Igen, azt a", "Igen, rajzot!",
                                  "Igen, azt a kutyás rajzot!", "Dehogy!", "Inkább ne!", "Persze, hogy ne!", "Igen, de ne!", "Aha, mégse!", "Igen, a másikat!"])
def test_anything_else_deletes_nothing(robot, said):
    robot.keep(CAT)
    robot.ask()
    robot.say(said)
    assert robot.call("delete", title="cica").startswith("not deleted") and len(robot.rows) == 1


@pytest.mark.parametrize("title, said, other", [
    ("Éjszakai vár", "Jó éjszakát!", ""), ("Éjszakai vár", "Igen, jó éjszakát!", ""), ("Nap és hold", "Jó napot!", ""),
    ("Ló", "Igen, a lovagosat!", "Lovag"), ("Ló", "Igen, a lovagosat!", ""), ("Fa", "Igen, a farkasosat!", ""), ("Hó", "Igen, töröld a holdasat!", ""),
    ("Ne félj, cica!", "Ne töröld!", ""), ("Ne félj, cica!", "Ne, ne töröld ki!", ""), ("Nem alszik a cica", "Nem töröld!", ""),
    ("Mégse alszik", "Mégse töröld!", ""), ("Inkább alszik", "Inkább töröld!", ""), ("Vár", "Igen, a várost!", ""), ("Cica", "Igen, a cicásat!", "Cica a kertben")])
@pytest.mark.parametrize("named", [True, False])
def test_a_yes_that_may_mean_something_else_deletes_nothing(robot, title, said, other, named):
    robot.keep(dict(CAT, alt=title))
    if other:
        robot.keep(dict(DOG, alt=other))
    robot.ask(title=title)
    robot.say(said)
    assert not robot.call("delete", **({"title": title} if named else {})).startswith("deleted")
    assert len(robot.rows) == 1 + bool(other)


def test_a_yes_with_the_short_name(robot):
    robot.keep(dict(CAT, alt="Ló"))
    robot.keep(dict(DOG, alt="Lovag"))
    robot.ask(title="ló")
    robot.say("Igen, a lovat!")
    assert robot.call("delete").startswith("deleted") and [row["title"] for row in robot.rows] == ["Lovag"]


def change(tmp_path, *changes):
    file, = files(tmp_path)
    data = json.loads(file.read_text())
    for row, new in zip(data["drawings"], changes):
        row.update(new)
    file.write_text(json.dumps(data))


@pytest.mark.parametrize("title, child, day, question", [
    ("Cica a kertben", "Bence", TODAY - timedelta(1), "Bence tegnapi rajzának ez a címe: Cica a kertben. Biztosan töröljem?"),
    ("Alma és körte", "", TODAY, "A mai rajznak ez a címe: Alma és körte. Biztosan töröljem?"),
    ("Ne félj, cica!", "", TODAY, "A mai rajznak ez a címe: Ne félj, cica! Biztosan töröljem?"),
    ("Ki az?", "Zsófi", date(2027, 2, 9), "Zsófi február kilencedikei rajzának ez a címe: Ki az? Biztosan töröljem?"),
    ("5 cica", "", date(2026, 4, 9), "Az április kilencedikei rajznak ez a címe: 5 cica. Biztosan töröljem?"),
    ("Ház.", "", date(2027, 1, 1), "A január elsejei rajznak ez a címe: Ház. Biztosan töröljem?"),
    ("Tó", "", date(2026, 8, 23), "Az augusztus huszonharmadikai rajznak ez a címe: Tó. Biztosan töröljem?"),
    ("Tó", "", date(2026, 10, 2), "Az október másodikai rajznak ez a címe: Tó. Biztosan töröljem?"),
    ("Ki az? 🐱 Jaj… (Cirmos)", "", TODAY, "A mai rajznak ez a címe: Ki az? Jaj Cirmos. Biztosan töröljem?"),
    ("?!", "", TODAY, "Biztosan töröljem a mai rajzot?"), ("🐱", "Bence", TODAY, "Biztosan töröljem Bence mai rajzát?")])
def test_the_question_is_the_servers_own(robot, monkeypatch, title, child, day, question):
    monkeypatch.setattr(robot.tool, "date", Mock(wraps=date, today=lambda: TODAY))
    row = dict(title=title, child=child, date=day.isoformat())
    assert robot.tool._question(row) == question


@pytest.mark.parametrize("child, days, said, gone", [
    ("", 1, "Igen, a tegnapit!", True), ("", 1, "Igen, a tegnapi rajzot!", True), ("", 1, "Igen, a tegnapit töröld ki!", True), ("", 0, "Igen, a mait!", True),
    ("Bence", 1, "Igen, Bencéét!", True), ("Bence", 1, "Igen, Bence rajzát!", True), ("Bence", 1, "Igen, Bence tegnapi rajzát!", True),
    ("", 1, "Igen, a mait!", False), ("", 0, "Igen, a tegnapit!", False), ("", 1, "Igen, a tegnapelőttit!", False), ("Bence", 1, "Igen, Zsófiét!", False),
    ("", 1, "Igen, Bencéét!", False), ("Bence", 1, "Igen, Zsófi tegnapi rajzát!", False), ("Bence", 1, "Igen, Bence mai rajzát!", False),
    ("", 1, "Igen, a tegnapi...", False), ("", 1, "Jó a tegnapi rajz!", False), ("", 0, "Igen, a mai nap jó volt!", False),
    ("", 1, "Nem a tegnapit!", False), ("Bence", 1, "Igen, Bence, játsszunk!", False)])
def test_a_yes_with_the_day_or_the_child(robot, tmp_path, child, days, said, gone):
    robot.keep(CAT)
    robot.keep(DOG)
    change(tmp_path, {"child": child, "date": (date.today() - timedelta(days=days)).isoformat()}, {"child": "Zsófi"})
    robot.ask()
    robot.say(said)
    assert robot.call("delete").startswith("deleted") == gone and len(robot.rows) == 2 - gone


def test_a_yes_with_the_date(robot, monkeypatch):
    entry = dict(title="Cica", child="", date="2027-02-09")
    monkeypatch.setattr(robot.tool, "date", Mock(wraps=date, today=lambda: TODAY))
    for said, yes in (("február kilencedikeit", True), ("február kilencedikei rajzot", True), ("március kilencedikeit", False), ("februárit", False)):
        assert robot.tool._agrees(f"Igen, a {said}!", entry, []) == yes, said


@pytest.mark.parametrize("title", ["Ne félj, cica!", "Ki az? Cica... Miau!", "Nem alszik a cica", "Törölt cica"])
def test_any_title_can_be_deleted(robot, title):
    robot.keep(dict(CAT, alt=title))
    robot.keep(dict(DOG, alt="Tó"))
    first, second = robot.question(title="cica").split(": ", 1)
    robot.answer("Hmm, gondolkodom", first, second)  # In segments, behind a filler.
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") and [row["title"] for row in robot.rows] == ["Tó"]


@pytest.mark.parametrize("asked", [
    "Töröljem a cicás rajzot?", "Töröljem a tegnapi cicás rajzot?", "Biztosan töröljem?", "Töröljem Zsófi rajzát?", "Töröljem az ébresztőt?",
    "Töröljem mindkettőt?", "A mai rajznak ez a címe: Cica az erdőben. Biztosan töröljem?"])
@pytest.mark.parametrize("after", [True, False])
def test_a_question_of_the_model_never_counts(robot, asked, after):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Cica az erdőben"))
    question = robot.question(id=robot.rows[0]["id"])
    robot.answer(*([question] if after else []), asked)
    robot.say("Igen!")
    assert robot.call("delete").startswith("not deleted yet") and len(robot.rows) == 2


def test_text_behind_the_question_ends_it(robot):
    robot.keep(CAT)
    robot.answer(robot.question(title="cica"), "Jó, akkor nem törlöm.")
    robot.say("Igen!")
    assert robot.call("delete").startswith("not deleted yet") and len(robot.rows) == 1


def test_a_question_that_was_not_heard_to_its_end(robot):
    robot.keep(CAT)
    question = robot.question(title="cica")
    assert robot.call("delete", title="cica").startswith("not deleted: only one")  # Again in the same reply.
    robot.say("Igen!")
    assert robot.call("delete").startswith("not deleted yet")  # Not a word of it was said.
    robot.answer(question, whole=False)
    robot.say("Igen!")
    assert robot.call("delete").startswith("not deleted yet")  # Said, but not to the end.
    robot.answer(question)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted")


def test_a_question_whose_voice_broke_off(robot):
    robot.keep(CAT)
    question = robot.question(title="cica")
    robot.conn.broken_speech = robot.conn.sentence_id
    robot.answer(question)
    assert spoken_history.spoken_texts(robot.conn, robot.conn.sentence_id) == [question]  # For the others it was said.
    robot.say("Igen!")
    robot.answer(asyncio.run(robot.tool.board_keep(robot.conn, action="delete")).response)  # Asked again.
    assert len(robot.rows) == 1
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted")


def other_turn(robot):
    robot.say("Mennyi az idő?")
    robot.answer("Három óra. Mit játsszunk?")


def unasked(robot):
    robot.turn()  # An announcement that a new sentence cut off, or a wake word.


def abort(robot):
    robot.conn.client_is_speaking = False
    spoken_history.on_abort(robot.conn)


def reconnect(robot):
    robot.conn = Robot(robot.tool).conn
    robot.conn.dialogue.dialogue = robot.messages


@pytest.mark.parametrize("between", [other_turn, unasked, abort, reconnect])
def test_anything_in_between_ends_the_question(robot, between):
    robot.keep(CAT)
    robot.ask()
    between(robot)
    robot.say("Igen!")
    assert robot.call("delete", title="cica").startswith("not deleted yet") and len(robot.rows) == 1


@pytest.mark.parametrize("seconds, gone", [(55, True), (65, False)])
def test_a_late_yes(robot, monkeypatch, seconds, gone):
    robot.keep(CAT)
    robot.ask()
    robot.say("Igen!")
    now = spoken_history.time.monotonic() + seconds
    monkeypatch.setattr(spoken_history, "time", SimpleNamespace(monotonic=lambda: now))
    assert robot.call("delete").startswith("deleted") == gone


@pytest.mark.parametrize("before, gone", [(5, True), (600, False)])
def test_a_wake_word_makes_an_old_question_no_newer(robot, monkeypatch, before, gone):
    """Without a greeting it only ends the old turn a second time."""
    robot.keep(CAT)
    robot.ask()
    now = spoken_history.time.monotonic() + before
    monkeypatch.setattr(spoken_history, "time", SimpleNamespace(monotonic=lambda: now))
    spoken_history.finished(robot.conn, robot.conn.sentence_id)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") == gone


@pytest.mark.parametrize("change_it", [lambda conn: setattr(conn, "sentence_id", "newer"), lambda conn: setattr(conn, "client_abort", True)])
def test_an_abort_while_the_list_is_read_stops_the_deletion(robot, monkeypatch, change_it):
    robot.keep(CAT)
    robot.ask()
    robot.say("Igen!")
    listed = kept.DrawingStore.list

    def slow(self, home):
        change_it(robot.conn)
        return listed(self, home)
    with monkeypatch.context() as patched:
        patched.setattr(kept.DrawingStore, "list", slow)
        assert robot.call("delete").startswith("stale")
    assert len(robot.rows) == 1


def test_a_yes_to_another_drawing(robot):
    robot.keep(CAT)
    robot.ask()
    robot.say("Igen!")
    assert robot.call("delete", title="kutya").startswith("no kept drawing fits") and len(robot.rows) == 1


def test_only_the_drawing_in_the_question_goes(robot, tmp_path):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Cica a kertben"))
    change(tmp_path, {"child": "Bence", "date": (date.today() - timedelta(days=1)).isoformat()}, {"child": "Zsófi"})
    robot.say("Töröld a cicás rajzot!")
    assert robot.call("delete", title="cica").startswith("2 fit") and not robot.conn.drawing_to_delete
    robot.answer("Bencéét töröljem?")
    robot.say("Igen!")
    assert robot.call("delete").startswith("2 fit")  # A yes to the model's question.
    robot.ask(title="cica", day="yesterday")
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") and [row["child"] for row in robot.rows] == ["Zsófi"]


@pytest.mark.parametrize("title, question", [
    ("Cica", "A mai rajznak ez a címe: Cica. Nem jegyeztem fel, kié. Biztosan töröljem?"),
    ("Ki az?", "A mai rajznak ez a címe: Ki az? Nem jegyeztem fel, kié. Biztosan töröljem?"),
    ("🐱", "Nem jegyeztem fel, kié a mai rajz. Biztosan töröljem?")])
def test_a_drawing_without_a_name_beside_a_named_one(robot, tmp_path, title, question):
    robot.keep(dict(CAT, alt=title))
    robot.keep(dict(DOG, alt=title))
    change(tmp_path, {}, {"child": "Bence"})
    assert "kié" not in robot.question(id=robot.rows[1]["id"])
    robot.ask(id=robot.rows[0]["id"])
    assert robot.messages[-1].content == question
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") and [row["child"] for row in robot.rows] == ["Bence"]


def test_a_missing_name_is_said_only_beside_the_same_title_and_day(robot, tmp_path):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt=CAT["alt"]))
    for other in ({"child": "Bence", "date": "2025-03-09"}, {"child": "Bence", "title": "Tó"}):
        change(tmp_path, {}, dict({"date": date.today().isoformat(), "title": CAT["alt"]}, **other))
        assert "kié" not in robot.question(id=robot.rows[0]["id"])


def test_two_that_nobody_can_tell_apart_stay(robot, tmp_path):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Cica a kertben"))
    robot.say("Töröld a cicás rajzot!")
    assert "parents" in robot.call("delete", id=robot.rows[0]["id"]) and not robot.conn.drawing_to_delete
    change(tmp_path, {"date": "2025-03-09"}, {"date": "2024-03-09"})
    assert robot.question(id=robot.rows[0]["id"]).startswith("A kétezer-huszonöt március kilencedikei rajznak")
    change(tmp_path, {"date": "2025-03-09"}, {"date": "2024-03-10"})
    assert robot.question(id=robot.rows[0]["id"]).startswith("A március kilencedikei rajznak")


def test_an_unknown_owner_is_said(robot):
    robot.keep(CAT)
    robot.say("Mutasd Bence rajzát!")
    for action in ("show", "list"):
        assert "Nobody noted whose" in robot.call(action, child="Bence")
        assert "Nobody noted whose" not in robot.call(action, title="cica")


def test_never_all_by_voice(robot):
    robot.keep(CAT)
    robot.say("Töröld az összeset!")
    assert "parents" in robot.call("delete") and len(robot.rows) == 1


def test_the_yes_of_another_robot_counts_for_nothing(robot):
    robot.keep(CAT)
    robot.ask()
    other = Robot(robot.tool, device="b")
    other.answer("Kérsz egy mesét?")
    other.say("Igen!")
    assert not other.call("delete", title="cica").startswith("deleted") and len(robot.rows) == 1
    stranger = Robot(robot.tool, device="c", home="other")
    stranger.say("Mutasd a cicás rajzot!")
    assert stranger.call("show", title="cica") == "nothing is kept yet. Say so."


def test_a_failed_write_is_never_called_kept(robot, monkeypatch, caplog):
    monkeypatch.setattr(kept, "atomic_json", Mock(side_effect=OSError("Cica a kertben")))
    assert robot.keep(CAT).startswith("failed") and "Cica" not in caplog.text
    robot.conn.voice_household = None
    assert robot.call("list").startswith("failed")


def test_drawings_that_cannot_be_read_are_not_called_none(robot, tmp_path, monkeypatch):
    robot.keep(CAT)
    robot.draw(DOG)
    file, = files(tmp_path)
    key = robot.rows[0]["id"]
    robot.ask()
    robot.say("Igen!")
    with monkeypatch.context() as patched:
        before = lock(patched, file)
        for action, wanted in (("delete", {}), ("delete", {"id": key}), ("list", {}), ("show", {"title": "cica"}), ("keep", {})):
            result = robot.call(action, **wanted)
            assert result.startswith("unreadable") and "nothing is kept" not in result, action
            assert files(tmp_path) == [file] and file.read_bytes() == before
    assert len(robot.rows) == 1


def test_a_reply_that_was_overtaken_shows_nothing(robot, monkeypatch):
    robot.keep(CAT)
    robot.draw(DOG)
    listed = kept.DrawingStore.list

    def slow(self, home):
        robot.conn.sentence_id = "newer"
        return listed(self, home)
    monkeypatch.setattr(kept.DrawingStore, "list", slow)
    assert robot.call("show", title="cica").startswith("stale")
    assert list(robot.board.scene.items.values()) == [DOG]


@pytest.mark.parametrize("named, certain, name", [(True, True, "Zsófi"), (True, False, ""), (False, True, "")])
def test_only_a_certain_name_is_kept(robot, monkeypatch, named, certain, name):
    monkeypatch.setattr(robot.tool.listener, "resolve", lambda *a: SimpleNamespace(name="Zsófi", named=named, certain=certain))
    robot.keep(CAT)
    assert robot.rows[0]["child"] == name


def test_one_grant_for_both_board_tools():
    for grants in (frozenset(), frozenset({"board_show"})):
        policy = AgentPolicy(grants=grants)
        assert policy.allows("server_plugin", "board_keep") == policy.allows("server_plugin", "board_show") == bool(grants)
    assert not AgentPolicy(demo=True).allows("server_plugin", "board_keep")


# --- the owner's page -------------------------------------------------------

@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    svc = Services({"plugins": {"family_memory": {"file": str(tmp_path / "family.json")}}})
    yield svc
    svc.close()


def test_the_owner_sees_and_deletes_drawings(services):
    _, cat = services.drawings.keep("home", CAT, "Zsófi", TODAY)
    services.drawings.keep("home", DOG, today=TODAY)
    services.drawings.keep("other", DOG)

    async def check(client):
        seen = await client.json("/api/drawings")
        assert [d["title"] for d in seen["home"]["drawings"]] == ["Kutya az udvaron", "Cica a kertben"] and len(seen["other"]["drawings"]) == 1
        assert seen["home"]["drawings"][1] == dict(id=cat["id"], title="Cica a kertben", date="2027-03-09", child="Zsófi", emojis="🐱")
        one = {"household": "home", "id": cat["id"]}
        assert (await client.delete("/api/drawings", json=one)).status == 403
        for body in ({"household": "home", "id": "none"}, {"household": "other", "id": cat["id"]}):
            response = await client.delete("/api/drawings", headers=GUARD, json=body)
            assert response.status == 404 and json.loads(response.text)["error"] == "Ez a rajz már nincs meg."
        for body in ({"household": "home"}, {"household": "home", "id": None}, {"confirm": "TÖRLÉS"}):
            assert (await client.delete("/api/drawings", headers=GUARD, json=body)).status == 400
        assert (await client.delete("/api/drawings", headers=GUARD, json=one)).status == 200
        assert len((await client.json("/api/drawings"))["home"]["drawings"]) == 1
        assert (await client.delete("/api/drawings", headers=GUARD, json={"household": "home", "confirm": "TÖRLÉS"})).status == 200
        seen = await client.json("/api/drawings")
        assert "home" not in seen and len(seen["other"]["drawings"]) == 1
        client.peer = "192.0.2.1"
        assert (await client.get("/api/drawings")).status == 403
    run(services, check)


def test_the_owner_is_told_when_there_is_nothing_to_delete(services, tmp_path):
    services.families = lambda: {"home": []}
    store = services.drawings
    assert services.kept_drawings() == {"home": {"empty": True, "drawings": []}}
    _, row = store.keep("home", CAT)
    assert not services.kept_drawings()["home"]["empty"]
    file, = files(tmp_path)
    file.write_text(json.dumps({"household": "home", "drawings": [dict(row, op=dict(CAT, back="gone"))]}))
    assert services.kept_drawings()["home"] == {"empty": False, "drawings": []}  # Skipped, but still in the file.
    file.write_text("{")
    assert services.kept_drawings()["home"] == {"empty": False, "drawings": []}  # Set aside.
    services.forget_drawings({"household": "home", "confirm": "TÖRLÉS"})
    _, row = store.keep("home", CAT)
    store.delete("home", row["id"])
    assert services.kept_drawings()["home"]["empty"]


def test_a_household_named_by_a_bare_number_and_a_file_that_cannot_be_opened(services, tmp_path, monkeypatch):
    config = tmp_path / "households.yaml"
    config.write_text("households: {12: {}, home: {}, other: {}}\ndevices: {'02:00:00:00:00:01': {household: 34}}\n")
    services.config = {"server": {"auth": {"households_file": str(config)}}}
    _, row = services.drawings.keep("home", CAT)
    services.drawings.keep("other", DOG)
    before = lock(monkeypatch, services.drawings._path("home"))

    async def check(client):
        seen = await client.json("/api/drawings")
        assert {"12", "34", "home", "other"} <= set(seen) and seen["12"] == {"empty": True, "drawings": []}
        assert seen["home"] == {"empty": False, "unreadable": True, "drawings": []}
        for body in ({"household": "home", "id": row["id"]}, {"household": "home", "confirm": "TÖRLÉS"}):
            response = await client.delete("/api/drawings", headers=GUARD, json=body)
            assert response.status == 503 and "nem olvashatók" in json.loads(response.text)["error"]
            assert services.drawings._path("home").read_bytes() == before and len(files(tmp_path)) == 2
        assert [d["title"] for d in seen["other"]["drawings"]] == ["Kutya az udvaron"]
    run(services, check)
