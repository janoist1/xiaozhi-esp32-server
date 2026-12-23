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
        self.conn = SimpleNamespace(device_id=device, voice_household=home, sentence_id="0", turn_count=0, config={},
                                    dialogue=SimpleNamespace(dialogue=self.messages), session_id=None, services=None)
        self.board = board.hub.board(device)
        self.board.subscribe()

    def say(self, text):
        self.conn.turn_count += 1
        self.conn.sentence_id = str(self.conn.turn_count)
        self.messages.append(SimpleNamespace(role="user", content=text, tool_calls=None))

    def answer(self, text):
        self.messages.append(SimpleNamespace(role="assistant", content=text, tool_calls=None))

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
    assert robot.call("delete", id=robot.rows[0]["id"]).startswith("not deleted yet")
    robot.answer("Biztosan töröljem a kiscicás rajzot?")
    robot.say("Igen, a cicásat!")
    assert not robot.call("delete").startswith("deleted") and len(robot.rows) == 2


def test_a_yes_that_could_mean_the_kitten(robot):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Kiscica"))
    ask(robot)
    robot.answer("Biztosan töröljem?")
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


def ask(robot, title="cicás"):
    robot.say("Töröld a cicás rajzot!")
    assert robot.call("delete", title=title).startswith("not deleted yet")


@pytest.mark.parametrize("yes", ["Igen!", "Igen, töröld!", "Igen, töröld ki!", "Persze, nyugodtan.", "Jó.", "Oké!", "Rendben!", "Na jó.", "Jó, törölheted.",
                                 "Aha!", "Ja!", "Ühüm!", "Okés!", "Igenis!", "Igen, kérem!", "Igen, köszönöm!", "Igen, légyszíves!", "Töröljük!",
                                 "Igen, azt!", "Igen, ezt!", "Igen, azt a rajzot!", "Igen, a cicás rajzot!",
                                 "Igen, a cicásat!", "Igen, a cicásat töröld!", "Igen, a cicásat töröld ki!", "Igen, töröld a cicás rajzot!", "[hang: talán Zsófi] Igen."])
def test_a_yes_to_the_question_deletes(robot, yes):
    robot.keep(CAT)
    robot.keep(DOG)
    ask(robot)
    robot.answer("Biztosan töröljem a cicás rajzot?")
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
    ask(robot)
    robot.answer("Biztosan töröljem?")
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
    robot.say("Töröld!")
    assert robot.call("delete", title=title).startswith("not deleted yet")
    robot.answer("Biztosan töröljem?")
    robot.say(said)
    assert not robot.call("delete", **({"title": title} if named else {})).startswith("deleted")
    assert len(robot.rows) == 1 + bool(other)


def test_a_yes_with_the_short_name(robot):
    robot.keep(dict(CAT, alt="Ló"))
    robot.keep(dict(DOG, alt="Lovag"))
    robot.say("Töröld a lovat!")
    robot.call("delete", title="ló")
    robot.answer("Biztosan töröljem a ló rajzát?")
    robot.say("Igen, a lovat!")
    assert robot.call("delete").startswith("deleted") and [row["title"] for row in robot.rows] == ["Lovag"]


@pytest.mark.parametrize("reply, asks", [
    ("Biztosan töröljem?", True), ("Letöröljem a cicát?", True), ("Kitörölhetem?", True), ("Tényleg kidobjam?", True), ("Dobjam ki?", True),
    ("Rajzoljak inkább egy kutyát?", False), ("Még nem töröltem ki. Rajzoljak egy kutyát?", False), ("Töröljem? Vagy játsszunk inkább?", False),
    ("Melyiket töröljem?", False), ("Törlöm.", False), ("Biztos vagy benne, hogy töröljem?", True), ("Szeretnéd kitörölni?", True),
    ("Akkor inkább ne töröljem?", False), ("Ne töröljem?", False), ("Szeretnéd, hogy ne töröljem?", False), ("Nem törlöm, jó?", False),
    ("Töröljem vagy maradjon?", False), ("Rajzoljak még egy törölközőt?", False), ("Nézzük meg a Kidobott szék rajzot?", False),
    ("Töröljek egy másikat?", False), ("Töröljem a másikat?", False),
    ("Töröljem a táblát?", False), ("Letöröljem a tábláról?", False), ("Töröljem az összeset?", False), ("Töröljem mindet?", False), ("Töröljem mind?", False),
    ("Visszahozzam, amit törölni akartál?", False), ("Biztosan töröljem? Igen vagy nem?", True), ("Biztosan töröljem, igen vagy nem?", True),
    ("Rajzoljak egy kutyát? Igen vagy nem?", False), ("Töröljem? Rajzoljak egy kutyát? Igen vagy nem?", False)])
def test_only_a_question_about_deleting_counts(robot, reply, asks):
    robot.keep(CAT)
    ask(robot)
    robot.answer(reply)
    robot.say("Igen!")
    assert robot.call("delete", title="cica").startswith("deleted") == asks


def test_a_title_with_a_no_can_be_deleted_and_the_question_is_about_this_one(robot):
    robot.keep(dict(CAT, alt="Ne félj, cica!"))
    robot.keep(dict(DOG, alt="Kutya az udvaron"))
    for question, status in (("Töröljem a Kutya az udvaron rajzot?", "not deleted yet"), ("Biztosan töröljem a Ne félj, cica! rajzot?", "deleted:")):
        robot.say("Töröld a cicás rajzot!")
        robot.call("delete", title="cica")
        robot.answer(question)
        robot.say("Igen!")
        assert robot.call("delete", title="cica").startswith(status)
        robot.answer("Jó.")
    assert [row["title"] for row in robot.rows] == ["Kutya az udvaron"]


@pytest.mark.parametrize("other, question, gone", [
    ("Tó", "Biztosan töröljem a Cica a kertben rajzot?", True), ("Ló", "Valóban töröljem?", True), ("Ég", "Végleg töröljem?", True),
    ("Ős", "Biztosan töröljem?", True), ("Cica", "Töröljem a kertes cicát?", True), ("Kép", "Töröljem?", True),
    ("Cica", "Töröljem a Cica a kertben rajzot?", True), ("Cica", "Töröljem a Cica rajzot?", False), ("Cica", "Töröljem a cicás rajzot?", False),
    ("Cica", "Van egy Cica. Töröljem?", False), ("Kert", "Töröljem a Kert rajzot?", False), ("Kert", "Töröljem a kertes cicát?", True),
    ("Kutya", "Töröljem a kutyás rajzot?", False), ("Tó", "Töröljem a tavat?", False),
    ("Kiscica", "Van egy kiscicás. Azt töröljem?", False), ("Cica a kertben alszik", "Töröljem a Cica a kertben alszik rajzot?", False)])
def test_only_a_whole_word_is_the_name_of_another_drawing(robot, other, question, gone):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt=other))
    robot.say("Töröld a cicás rajzot!")
    robot.call("delete", id=robot.rows[0]["id"])
    robot.answer(question)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") == gone and len(robot.rows) == 2 - gone


@pytest.mark.parametrize("title, other, question, gone", [
    ("Cica", "Kutya", "A Cica marad. A kutyásat töröljem?", False), ("Cica", "Kutya az udvaron", "A Cica marad. A kutyásat töröljem?", False),
    ("Cica a kertben", "Kutya", "A Cica a kertben marad. A kutyásat töröljem?", False),
    ("Cica a kertben", "Kutya", "A Cica a kertben marad, a kutyásat töröljem?", False),
    ("Cica", "Kutya", "A Kutya marad. A cicásat töröljem?", True), ("Cica", "Kutya", "Van egy Kutya. Azt töröljem?", False),
    ("Cica", "Jó reggelt, kutya!", "Jó! Biztosan töröljem a Cica rajzot?", True), ("Ne félj, cica!", "Kutya", "A Kutya marad. A Ne félj, cica! rajzot töröljem?", True)])
def test_only_the_last_question_says_which_drawing(robot, title, other, question, gone):
    robot.keep(dict(CAT, alt=title))
    robot.keep(dict(DOG, alt=other))
    robot.say("Töröld a cicás rajzot!")
    robot.call("delete", id=robot.rows[0]["id"])
    robot.answer(question)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") == gone and len(robot.rows) == 2 - gone


def twins(robot, tmp_path, *changes):
    robot.keep(CAT)
    robot.keep(dict(DOG, alt="Cica a kertben"))
    file, = files(tmp_path)
    data = json.loads(file.read_text())
    for row, change in zip(data["drawings"], changes):
        row.update(change)
    file.write_text(json.dumps(data))
    robot.say("Töröld a cicás rajzot!")
    result = robot.call("delete", title="cica")
    assert result.startswith("2 fit") and all(row["id"] in result and row["date"] in result for row in robot.rows)
    robot.answer("Melyiket töröljem, a mait vagy a tegnapit?")
    robot.say("A tegnapit!")


@pytest.mark.parametrize("question, gone", [
    ("Töröljem a tegnapi rajzot, a Cica a kertben címűt?", True), ("Biztosan töröljem a tegnapi cicásat?", True), ("Biztosan töröljem?", False),
    ("Töröljem a Cica a kertben rajzot?", False), ("Töröljem a mai cicásat?", False), ("Töröljem a tegnapelőtti cicásat?", False),
    ("A tegnapi marad. A mait töröljem?", False), ("A tegnapi marad, a mait töröljem?", False), ("A mai marad. A tegnapit töröljem?", True)])
def test_two_with_the_same_title_are_told_apart_by_the_day(robot, tmp_path, question, gone):
    twins(robot, tmp_path, {"date": (date.today() - timedelta(days=1)).isoformat()})
    result = robot.call("delete", title="cica", day="yesterday")
    assert result.startswith("not deleted yet") and "same title" in result
    robot.answer(question)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") == gone
    assert [row["op"]["back"] for row in robot.rows] == ["yard"] if gone else len(robot.rows) == 2


@pytest.mark.parametrize("question, gone", [("Töröljem Bence cicás rajzát?", True), ("Töröljem Zsófi cicás rajzát?", False), ("Töröljem a cicásat?", False),
                                            ("Bence rajza marad. Zsófiét töröljem?", False), ("Bence rajza marad, Zsófiét töröljem?", False),
                                            ("Zsófi rajza marad. Bencéét töröljem?", True)])
def test_two_with_the_same_title_are_told_apart_by_the_child(robot, tmp_path, question, gone):
    twins(robot, tmp_path, {"child": "Bence"}, {"child": "Zsófi"})
    assert robot.call("delete", title="cica", child="Bence").startswith("not deleted yet")
    robot.answer(question)
    robot.say("Igen!")
    assert robot.call("delete").startswith("deleted") == gone and len(robot.rows) == 2 - gone


def test_two_that_nobody_can_tell_apart_stay(robot, tmp_path):
    twins(robot, tmp_path)
    assert "parents" in robot.call("delete", id=robot.rows[0]["id"])
    robot.answer("Töröljem a mai cicás rajzot?")
    robot.say("Igen!")
    assert not robot.call("delete").startswith("deleted") and len(robot.rows) == 2


def test_a_day_without_the_year_fits_two(robot, tmp_path):
    twins(robot, tmp_path, {"date": "2025-03-09"}, {"date": "2026-03-09"})
    assert "parents" in robot.call("delete", id=robot.rows[0]["id"])
    robot.answer("Töröljem a március 9-i rajzot?")
    robot.say("Igen!")
    assert not robot.call("delete").startswith("deleted") and len(robot.rows) == 2


def test_the_question_fits_the_other_one_too(robot):
    """The same title, one from today and one from this day a year ago."""
    today = date.today()
    entry, twin = (dict(title="Cica", child=child, date=day) for child, day in (("Bence", today.isoformat()), ("Zsófi", f"{today.year - 1}{today.isoformat()[4:]}")))
    day = f"{'január február március április május június július augusztus szeptember október november december'.split()[today.month - 1]} {today.day}-i"
    for question, fits in (("a mait", True), (f"a {day} rajzot", False), (f"Zsófi {day} rajzát", False), ("Zsófi mai rajzát", False), ("Bence mai rajzát", True)):
        assert robot.tool._asked(f"Töröljem {question}?", entry, [twin]) == fits, question


@pytest.mark.parametrize("said, fits", [("a március 9-i rajzot", True), ("a március kilencedikei rajzot", True), ("a március 10-i rajzot", False),
                                        ("az április 9-i rajzot", False), ("a tegnapit", False)])
def test_a_day_in_words(robot, said, fits):
    assert robot.tool._says_day(said, date(2026, 3, 9)) == fits


def test_an_unknown_owner_is_said(robot):
    robot.keep(CAT)
    robot.say("Mutasd Bence rajzát!")
    for action in ("show", "list", "delete"):
        assert "Nobody noted whose" in robot.call(action, child="Bence")
        assert "Nobody noted whose" not in robot.call(action, title="cica")


def test_no_deletion_without_a_heard_question_or_a_new_sentence(robot):
    robot.keep(CAT)
    ask(robot)
    assert robot.call("delete", title="cica").startswith("not deleted: only one")  # Again in the same reply.
    robot.say("Igen!")
    assert robot.call("delete").startswith("not deleted yet")  # The question was never heard.
    ask(robot)
    robot.answer("Biztosan [félbeszakítva]")
    robot.say("Igen!")
    assert robot.call("delete", title="cica").startswith("not deleted yet")
    robot.answer("Biztosan töröljem?")
    robot.say("Mennyi az idő?")
    robot.answer("Három óra. Mit játsszunk?")
    robot.say("Igen!")
    assert robot.call("delete", title="cica").startswith("not deleted yet")
    robot.answer("Biztosan töröljem?")
    robot.say("Igen!")
    assert robot.call("delete", title="kutya").startswith("no kept drawing fits")  # A yes to another drawing.
    assert len(robot.rows) == 1


def test_never_all_by_voice(robot):
    robot.keep(CAT)
    robot.say("Töröld az összeset!")
    assert "parents" in robot.call("delete") and len(robot.rows) == 1


def test_the_yes_of_another_robot_counts_for_nothing(robot):
    robot.keep(CAT)
    ask(robot)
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
    ask(robot)
    robot.answer("Biztosan töröljem?")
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
        for body in ({"household": "home"}, {"household": "home", "id": "none"}, {"household": "other", "id": cat["id"]},
                     {"household": "home", "id": None}, {"confirm": "TÖRLÉS"}):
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
