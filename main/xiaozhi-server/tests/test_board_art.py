"""Pictures of the board: only harmless SVG, sizes, the draw operation, and covers that give nothing away."""
import re
import xml.etree.ElementTree as ET

import pytest

from core import board, kids
from core.board import faces, figures, parts, pictures, poses
from core.board.routes import MADE
from core.board.validation import ART, ASSETS, BACKS, Invalid, Scene
from core.kids import boards, library
from tools.board_parts import PARTS

SVG = "{http://www.w3.org/2000/svg}"
TAGS = {SVG + tag for tag in ("svg defs linearGradient radialGradient stop g path circle ellipse rect line polyline polygon").split()}
ATTRIBUTES = set("""viewBox id d cx cy r rx ry x y x1 y1 x2 y2 fx fy width height points transform fill fill-opacity fill-rule stroke
    stroke-width stroke-linecap stroke-linejoin stroke-opacity stroke-dasharray stroke-miterlimit opacity offset stop-color stop-opacity
    gradientUnits gradientTransform spreadMethod""".split())
FALLING = ("sky-rain", "sky-snow")  # twice as high as the scene
DRAW = {"op": "draw", "id": "pic", "back": "meadow", "parts": ["☀️ 80 15 25", "🐕 30 70 25 flip"], "alt": "Kutya a réten"}


@pytest.mark.parametrize("name", [*ART, *MADE])
def test_pictures_are_plain_shapes(name):
    text = MADE.get(name) or ART[name].read_text(encoding="utf-8")
    assert "<!" not in text and "<?" not in text and len(text) <= 16384
    root = ET.fromstring(text)
    assert root.tag == SVG + "svg" and (name.startswith(("part-", "set-")) or name in FALLING or root.get("viewBox") == "0 0 800 600")
    ids = {node.get("id") for node in root.iter()}
    for node in root.iter():
        assert node.tag in TAGS and node.attrib.keys() <= ATTRIBUTES, (node.tag, node.attrib.keys())
        for value in node.attrib.values():
            if "(" in value and not re.fullmatch(r"(?:\s*(?:translate|rotate|scale|matrix|skewX|skewY)\([-\d., e]+\))+", value):
                assert re.fullmatch(r"url\(#([\w-]+)\)", value) and value[5:-1] in ids


def test_picture_set():
    for mode in ("learn", "quiz", "riddle"):
        assert sum(name.startswith(mode + "-") for name in ART) == 10
    assert len(BACKS) == 16  # Twelve illustrations and four plain backdrops.
    files = {name for name in ART if name.startswith(("part-", "set-"))}
    used = {parts.file(name) for name in parts.EMOJIS.values()}
    assert files - used == {"part-table", "part-townhouse"} and used - files == {"part-bed"} and PARTS.keys() <= {name[5:] for name in files}
    assert not any(name.startswith("set-") for name in ASSETS["image"]) and (parts.ART / "LICENSE-fluent-emoji.txt").is_file()
    drawn = {name.partition("-")[2] for name in files} | {"bed"} | {f"{name}-{pose}" for name in faces.FACES for pose in poses.able(name)}
    assert parts.SHAPES.keys() == drawn  # Run tools/board_parts.py --shapes after a new part or pose.


def test_moods():
    assert all(mood in board.DRAWING for mood in faces.MOODS)
    named = re.search(r"mirror\. (\W+) smile a little", board.DRAWING)[1]
    assert {parts.EMOJIS[emoji] for emoji in named} == faces.FACES.keys()  # What the model is told is what we can draw.
    assert {parts.EMOJIS[emoji] for emoji in faces.CHARACTERS} == faces.FACES.keys() and {parts.EMOJIS[emoji] for emoji in faces.PEOPLE} == set(parts.TONED)
    assert set(faces.WORDS.values()) == set(faces.MOODS) and all(faces.fold(word) == word for word in faces.WORDS)
    for name in parts.TONED:  # The four colours are all there, and every tone is a picture of its own.
        assert len({MADE[f"part-{name}-{tone}-sad"] for tone in faces.SKIN}) == 3
    for name in faces.FACES:
        pictures = {ART["part-" + name].read_text(encoding="utf-8"), *(MADE[f"part-{name}-{mood}"] for mood in faces.MOODS)}
        assert len(pictures) == 6 and all(text.count('id="face"') == 1 for text in pictures)


@pytest.mark.parametrize("written, tidy", [
    ("🤖 50 60 50", "🤖 50 60 50"), ("🤖 50 60 50 sad", "🤖 50 60 50 sad"), ("🤖 50 60 50 Álmos", "🤖 50 60 50 sleepy"), ("🤖 50 60 50 ÁLMOS", "🤖 50 60 50 sleepy"),
    ("🤖 50 60 50 sad,", "🤖 50 60 50 sad"), ("🤖 50 60 50 sad.", "🤖 50 60 50 sad"), ("🤖 50 60 50 very-sad", "🤖 50 60 50 sad"),
    ("🤖 sad 50 60 50", "🤖 50 60 50 sad"), ("🤖 50 60 50, sad flip", "🤖 50 60 50 flip sad"), ("🤖  50 60 50 (sad)", "🤖 50 60 50 sad"),
    ("🤖 50 60 50 spin a b c d e", "🤖 50 60 50"), ("🤖 50 60 50 😢", "🤖 50 60 50 sad"), ("🤖 50 60 50 <b>", "🤖 50 60 50"), ("🤖 50 60 50 flip constructor", "🤖 50 60 50 flip"),
    ("sad 🤖 50 60 50", "🤖 50 60 50 sad"), ("😾 50 60 50", "🐱 50 60 50 angry"), ("👧🏽 50 60 50 síró", "👧🏽 50 60 50 sad"),
    ("😢 🤖 50 60 50", "🤖 50 60 50 sad"), ("🤖 50 60 50 happy 😢", "🤖 50 60 50 happy"), ("🤖 50 60 50 almost happy", "🤖 50 60 50 happy"),
    ("🤖 50 60 50 no flip", "🤖 50 60 50"), ("🤖 50 60 50 without flip", "🤖 50 60 50"),
    ("🤖 😢 50 60 50 not sad", "🤖 50 60 50"), ("🤖 50 60 50 flip not sad", "🤖 50 60 50 flip"), ("🤖 50 60 50 nem túl szomorú", "🤖 50 60 50"),
    ("🐱 🐶 50 60 50", "🐱 50 60 50"), ("😿 50 60 50 not sad", "🐱 50 60 50"), ("🤖 50 60 50 flip not", "🤖 50 60 50"), ("🤖 50 60 50 never sad", "🤖 50 60 50"),
    ("🤖 50 60 50 sírva", "🤖 50 60 50 sad"), ("🤖 50 60 50 félős", "🤖 50 60 50 surprised"), ("🐱 50 60 50 alszik", "🐱 50 60 50 sleepy"), ("🤖 50 60 50 not very sad", "🤖 50 60 50"), ("🤖 50 60 50 mosolygó", "🤖 50 60 50 happy"), ("🐱 50 60 50 dühösen", "🐱 50 60 50 angry"),
    ("🤖 50 60 50 szomorúan", "🤖 50 60 50 sad"), ("🤖 50 60 50 nem szomorú", "🤖 50 60 50"),
    ("🤖 50 60 50 csodálkozó", "🤖 50 60 50 surprised"), ("🤖 50 60 50 flip=false", "🤖 50 60 50"), ("🤖 50 60 50 flip=true sad", "🤖 50 60 50 flip sad"),
    # Left alone, for the validation to refuse.
    ("A🤖 50 60 50 sad", None), ("🤖 50 60", None), ("🤖 50 60 50 5", None), ("🤖 -5 60 50", None), ("🤖 5.5 60 50", None), ("🤖 50 60 50 sad1", None),
    ("🤖 ٥ 60 50", None), ("robot 50 60 50 sad", None), ("🍯 sok", None), ("", None), ("🤖 50 60 50 " + "sad " * 40, None), (7, None), (None, None)])
def test_a_badly_written_mood_costs_nothing(written, tidy):
    assert faces.tidy(written) == (tidy or written)
    ops = faces.tidied([dict(DRAW, parts=[written])])
    if tidy:
        Scene().apply(ops)
    else:
        with pytest.raises(Invalid):
            Scene().apply(ops)


def test_words_the_picture_does_not_show():
    def words(*parts):
        return faces.undrawn([{"op": "clear"}, dict(DRAW, parts=list(parts))])
    assert words("🤖 50 60 50 büszke", "🐱 50 60 50 proud sad", "🐶 50 60 50 büszkén") == ["buszke", "proud", "buszken"]
    assert words("🐱 🐶 50 60 50", "🤖 <b>🦁 5 5 5 sad") == ["🐶", "🦁"]
    assert words("👧 🏽 50 60 50", "👧🏽 👧 50 60 50", "☃ ☃️ 50 60 50") == []
    assert words("robot 🤖 50 60 50 sad", "🐶 kutya 50 60 50", "🤖 50 60 50 sad 😢", "<script>😢 🐶 50 60 50", "🤖 50 60 50 not proud") == []
    assert words("🤖 50 60 50 flip very-sad", "🍎 9 9 9", "👧🏽 50 60 50 nem szomorú", "🤖 50") == []
    assert faces.undrawn(None) == faces.undrawn([1, {"op": "draw"}]) == []


@pytest.mark.parametrize("parts, arranged", [
    # The sleeper lies in the bed it was put on, and 💤 leaves its face free.
    (["🛏️ 50 65 60", "🐻 45 50 40 sleepy"], ["🐻 50 62 66 sleepy bed"]),
    (["🛏️ 50 80 60", "🐻 45 60 40 sleepy", "💤 45 40 30"], ["🐻 50 64 66 sleepy bed", "💤 78 36 20"]),
    (["🧸 50 60 70 bed"], ["🧸 50 60 70 bed"]), (["🧸 20 80 25 bed"], ["🧸 20 80 25 bed"]), (["🛏 50 60 60", "🧸 50 60 40 bed sad"], ["🧸 50 57 66 sad bed"]), (["🐱 50 40 60 bed"], ["🐱 50 57 66 bed"]),
    (["🛏 50 60 70", "🧸 40 50 40 sleepy", "👧🏽 60 50 40 sleepy"], ["🧸 27 65 60 sleepy bed", "👧🏽 73 65 60 sleepy bed"]),
    (["👧 40 65 50 sleepy bed", "👦 60 65 50 sleepy bed"], ["👧 30 65 50 sleepy bed", "👦 70 65 50 sleepy bed"]),
    (["👧 90 65 50 bed", "👦 95 65 50 bed", "🧸 99 70 40 bed"], ["👧 23 70 40 bed", "👦 54 70 40 bed", "🧸 85 70 40 bed"]),
    # A bed elsewhere was meant for the sleeper.
    (["🛏 20 60 40", "🐱 75 60 50 sleepy bed"], ["🐱 75 57 66 sleepy bed"]), (["🛏 25 60 40", "🐱 80 70 30 bed", "🛏 50 60 40"], ["🛏 36 65 40", "🐱 68 65 40 bed"]),
    # The three bears: the beds nobody sleeps in stay.
    (["🛏 20 65 40", "🛏 50 65 40", "🛏 80 65 40", "👧 52 55 30 sleepy"], ["🛏 19 65 40", "👧 50 65 40 sleepy bed", "🛏 81 65 40"]), (["🛏 20 65 50", "🛏 50 65 50", "🛏 80 65 50", "👧 50 60 40 bed", "🐻 82 60 40 bed"], ["🛏 19 70 40", "👧 50 70 40 bed", "🐻 81 70 40 bed"]),
    (["🛏 20 65 40", "🛏 50 65 40", "🛏 80 65 40", "🐻 20 60 30 bed", "🧸 50 60 30 bed", "👧 80 60 30 bed"], ["🐻 20 65 40 bed", "🧸 50 65 40 bed", "👧 80 65 40 bed"]),
    # A large rain cloud stays inside.
    (["🌧️ 50 22 60"], ["🌧️ 50 25 60"]), (["🌧️ 50 5 40"], ["🌧️ 50 17 40"]),
    (["🛏 20 60 40", "🐱 80 70 40 sleepy"], ["🛏 20 60 40", "🐱 80 70 40 sleepy"]), (["🛏 50 60 50", "🐱 50 40 30 happy"], ["🛏 50 60 50", "🐱 50 40 30 happy"]),
    (["🛏 50 60 50", "🐢 50 60 40 sleepy"], ["🛏 50 60 50", "🐢 50 60 40 sleepy"]),
    (["🐰 50 70 40", "🌧️ 50 40 40"], ["🌧️ 50 22 40", "🐰 50 70 40"]),
    (["☁️ 30 20 30", "🌧️ 50 20 40", "🏠 50 70 40"], ["🌧️ 50 20 40", "🏠 50 70 40"]),
    # A toy or a second figure on the bed stays in sight, wherever the model listed it.
    (["🛏 50 65 60", "🧸 35 55 20", "👧 50 55 45 sleepy"], ["👧 50 62 66 sleepy bed", "🧸 35 55 20"]),
    (["🧸 35 55 20", "👧 50 55 45 sleepy bed"], ["👧 50 57 66 sleepy bed", "🧸 35 55 20"]),
    (["🛏 50 60 60", "🧒 50 60 40 sleepy kick"], ["🛏 50 60 60", "🧒 50 60 40 sleepy kick", "⚽ 65 68 9"]),
    # A white cloud goes only where it covers the rain, and a row of weather signs stays a row.
    (["☁️ 15 20 20", "🌧️ 60 20 30"], ["🌧️ 60 20 30", "☁️ 15 20 20"]), (["☀️ 20 50 25", "☁️ 50 50 25", "🌧️ 80 50 25"], ["☀️ 20 50 25", "☁️ 50 50 25", "🌧️ 80 50 25"]),
    # The sun does not hang in the tree.
    (["☀️ 20 20 30", "🌧️ 60 22 40"], ["🌧️ 60 22 40", "☀️ 84 16 30"]), (["🌧️ 80 22 40", "☀️ 20 20 40"], ["🌧️ 80 22 40", "☀️ 52 20 40"]),
    # Another ball is the ball, and a full drawing gets none.
    (["👦 40 65 50 kick", "🏀 70 85 15"], ["👦 40 65 50 kick", "🏀 59 74 11"]), (["👦 40 65 50 kick", *["🍎 9 9 9"] * 15], ["👦 40 65 50 kick", *["🍎 9 9 9"] * 15]),
    # The ball flies from the foot, to the side where the model put it.
    (["👦 40 65 50 kick", "⚽ 70 85 15"], ["👦 40 65 50 kick", "⚽ 59 74 11"]), (["⚽ 10 85 15", "👧 50 65 50 happy kick"], ["⚽ 31 74 11", "👧 50 65 50 flip happy kick"]),
    (["👦 40 65 50 kick"], ["👦 40 65 50 kick", "⚽ 59 74 11"]), (["👦 95 65 60 kick", "⚽ 99 85 15"], ["👦 72 65 60 kick", "⚽ 94 76 13"]),
    (["👦 20 65 40 kick", "👧 80 65 40 kick", "⚽ 52 85 15"], ["👦 20 65 40", "👧 80 65 40 flip kick", "⚽ 65 73 9"]),
    (["🤖 50 60 50 focizó"], ["🤖 50 60 50 kick", "⚽ 65 77 11"]),
    (["🐱 50 60 50 kick", "⚽ 70 85 15"], ["🐱 50 60 50", "⚽ 70 85 15"]), (["👦 40 65 50", "⚽ 70 85 15"], ["👦 40 65 50", "⚽ 70 85 15"])])
def test_a_pose_brings_its_bed_or_ball(parts, arranged):
    ops = faces.tidied([dict(DRAW, parts=parts)])
    assert ops[0]["parts"] == arranged
    Scene().apply(ops)
    assert faces.tidied(ops) == ops  # The model repeats what it reads in its prompt when it adds something.


def test_a_sleepy_figure_goes_to_bed():
    def drawn(back, *parts):
        return faces.tidied([dict(DRAW, back=back, parts=list(parts))])[0]["parts"]
    assert drawn("night", "🐻 50 65 55 sleepy", "💤 68 40 20") == ["🐻 50 59 66 sleepy bed", "💤 78 31 20"]
    assert drawn("room", "🧸 50 65 55 sleepy") == ["🧸 50 59 66 sleepy bed"] and drawn("night", "🐻 50 65 55") == ["🐻 50 65 55"]
    assert drawn("night", "🤖 25 65 50 sleepy", "🐱 75 70 40 happy")[1] == "🐱 75 70 40 happy"
    for back, *parts in (("forest", "🦊 50 65 55 sleepy", "💤 68 40 20"), ("night", "🐻 50 65 55 sleepy", "🌳 20 50 60"), ("room", "👦 50 65 55 sleepy", "📖 60 70 15")):
        assert drawn(back, *parts) == parts
    assert boards._scene("night | 🐻 50 65 55 sleepy | A maci elaludt a réten")["parts"] == ["🐻 50 65 55 sleepy"]


def test_the_backdrop_does_not_repeat_the_house():
    def back(name, *parts):
        return faces.tidied([dict(DRAW, back=name, parts=list(parts))])[0]["back"]
    assert back("yard", "🏠 50 60 50") == back("castle", "🏰 50 60 50") == "meadow"
    assert back("yard", "🐶 50 60 50") == "yard" and back("night", "🏠 50 60 50") == "night" and back(["yard"], "🏠 50 60 50") == ["yard"]
    assert back("sea", "🐟 9 70 15", "🦈 50 65 50") == "underwater"  # Not on the beach.
    assert back("sea", "🐬 50 35 30") == back("sea", "👦 50 70 50", "🐟 70 80 15") == back("sea", "🦈 5") == "sea"
    for above in (["⛵ 70 30 25", "🐋 40 70 50"], ["👧 20 70 25", "🐬 60 60 50"], ["🎣 20 40 25", "🐟 60 70 50"], [" 1 2 50"], []):
        assert back("sea", *above) == "sea"
    with pytest.raises(Invalid):
        Scene().apply(faces.tidied([dict(DRAW, back="sea", parts=[" 1 2 50"])]))
    room = faces.tidied([dict(DRAW, back="room", parts=["🐶 50 70 40", "🌧️ 25 40 20", "☁️ 25 40 20"])])[0]
    assert room["parts"] == ["🐶 50 70 40", "🌧️ 25 40 20", "☁️ 25 40 20"]


def test_poses():
    assert poses.SLEEPERS.keys() == faces.FACES.keys() and {"part-bed", "part-girl-dark-sad-kick", "part-robot-kick", "part-bear-sleepy-bed"} <= MADE.keys()
    assert {parts.EMOJIS[emoji] for emoji in poses.KICKING} == poses.KICKERS.keys()
    for pose in poses.POSES:
        assert pose == "hold" or re.search(rf"\b{pose}\b", board.DRAWING)
    assert faces.undrawn([dict(DRAW, parts=["🐱 50 60 50 kick", "👸 50 60 50 kick", "🦁 5 60 50 bed", "👦 50 60 50 not kick"])]) == ["kick", "bed"]
    two = ["👦 20 65 40 kick", "👧 80 65 40 kick", "⚽ 52 85 15"]  # One ball: one of them stands.
    assert faces.undrawn([dict(DRAW, parts=two)]) == ["a second kick"] and faces.undrawn([dict(DRAW, parts=[*two, "⚽ 30 85 15"])]) == []
    assert faces.undrawn([dict(DRAW, parts=["🛏️ 50 60 60 bed", "⚽ 70 85 15 kick"])]) == [] and faces.undrawn([dict(DRAW, parts=["⚽ 70 85 15 bed"])]) == ["bed"]
    assert faces.faceless([dict(DRAW, parts=["🐻 50 60 50 sad bed", "🦁 50 60 50 bed", "🤖 50 60 50 kick"])]) == []


def test_no_sun_in_the_rain():
    for back in BACKS - {"night", "winter"}:  # Every picture with a day sky has a rainy one.
        assert ('id="sky"' in ART["story-" + back].read_text(encoding="utf-8")) == (back in poses.WET), back
    for back in poses.WET:
        text = MADE[f"story-{back}-rain"]
        assert "part-sun" not in text and "#FFC93C" not in text.split('id="part-cloud')[0] and "#7893A3" in text
    assert all("part-sun" not in MADE[f"story-{back}-sunless"] for back in poses.SUNNY)
    assert sum("part-sun" in ART["story-" + back].read_text(encoding="utf-8") for back in poses.WET) == 5


def test_every_pose_with_its_layers_and_lights():
    for name in faces.FACES:
        for pose in ("", *("-" + pose for pose in poses.able(name))):
            whole = f"part-{name}-sad{pose}"
            layers = [layer for layer in pictures.LAYERS if whole + "-" + layer in MADE]
            wags = poses.has_tail(name, pose[1:])
            assert layers == [*(["tail", "still"] if wags else []), "lids", *(["hands"] if pose == "-hold" else []), "rim"], whole
            for layer in ["", *("-" + layer for layer in layers)]:
                assert ET.fromstring(MADE[whole + layer]).get("viewBox") == ET.fromstring(MADE[whole]).get("viewBox")
                assert len({MADE[f"{whole}{layer}{light}"] for light in ("", "-night", "-evening", "-rain", "-winter")}) == (1 if layer == "-rim" else 5)
    assert figures.ABLE.keys() >= {"child", "girl", "robot", "cat", "dog", "dragon"}
    assert MADE["part-sun-night"] == MADE["part-sun-rain"] and "#FFD56B" in MADE["part-house-night"]  # It shines, and somebody is at home.
    for nothing in ("part-dog-night-sad part-dog-sad-sad part-sun-run part-apple-lids part-dog-wave-hands story-room-night story-meadow-rain-night "
                    "sky sky-hail part- constructor").split() + [""]:
        assert nothing not in MADE, nothing


@pytest.mark.parametrize("written, tidy", [
    ("👦 50 60 40 fut", "👦 50 60 40 run"), ("🐲 50 30 40 flying", "🐲 50 30 40 jump"), ("👧 50 60 40 happy waving", "👧 50 60 40 happy wave"),
    ("🐱 50 20 15 on 2", "🐱 50 20 15 on 2"), ("👧 holds #3 50 60 40 happy", "👧 50 60 40 happy holds 3"), ("🦊 50 60 40 flip Behind 12", "🦊 50 60 40 flip behind 12"),
    ("🐱 50 20 15 on 0", "🐱 50 20 15 on 0"), ("🐱 50 20 15 on", "🐱 50 20 15"), ("🐱 50 20 15 on 2 on 3", "🐱 50 20 15 on 2 on 3"), ("🐱 50 60 40 sit", "🐱 50 60 40")])
def test_poses_and_relations_are_read(written, tidy):
    assert faces.tidy(written) == tidy
    assert faces.undrawn([dict(DRAW, parts=["🐶 50 60 40 sit"])]) == []


def test_a_relation_follows_its_part():
    ops = faces.tidied([dict(DRAW, parts=["🐱 50 20 15 on 3", "🌧️ 50 20 30", "🏠 50 50 50", "🐶 10 70 30 behind 4", "🦊 10 70 30 on 9"])])
    assert ops[0]["parts"] == ["🌧️ 50 20 30", "🐱 50 20 15 on 3", "🏠 50 50 50", "🐶 10 70 30", "🦊 10 70 30"]  # Its number has moved, and who names itself or nobody means nothing.
    Scene().apply(ops)


def test_a_pose_that_is_taken_back():
    for words in ("not in bed", "out of bed", "nem alszik bed", "not bed", "nem kick", "nincs az ágyban"):
        assert faces.tidy("👧 50 60 50 " + words) == "👧 50 60 50" and faces.undrawn([dict(DRAW, parts=["👧 50 60 50 " + words])]) == []
    assert faces.tidy("👧 50 60 50 sleeping in bed") == "👧 50 60 50 sleepy bed" and faces.tidy("👧 50 60 50 not sad bed") == "👧 50 60 50 bed"


def test_a_skin_tone_with_something_the_picture_does_not_show():
    def read(part):
        return faces.tidy(part), faces.undrawn([dict(DRAW, parts=[part])])
    assert read("👸🏽 50 60 50 proud kick") == ("👸🏽 50 60 50", ["proud", "kick"])
    assert read("🤖 👦🏽 50 60 50 sad kick") == ("🤖 50 60 50 sad kick", ["👦"])  # The second figure by its name, without the tone.
    assert read("👧🏿 👦🏽 50 60 50 flip proud bed") == ("👧🏿 50 60 50 flip bed", ["proud", "👦"])
    assert read("👧🏽 👧🏽 50 60 50 kick") == ("👧🏽 50 60 50 kick", []) and read("🛏️ 🏽 50 60 50 bed") == ("🛏️ 50 60 50", [])


def test_unexpected_operations_are_left_to_the_validation():
    for ops in (None, "x", [1], [{"op": "draw"}], [{"op": "draw", "parts": "🤖"}], [{"op": ["draw"]}]):
        assert faces.tidied(ops) == ops


def test_pictures_that_show_no_feeling():
    def named(*parts):
        return faces.faceless([{"op": "clear"}, dict(DRAW, parts=list(parts))])
    assert named("🦁 50 60 50 sad", "🦁 20 60 50 sad", "🐢 50 60 50 flip happy", "🤖 50 60 50 sad", "🍎 9 9 9", "🐶 9 9 9 flip") == ["🦁", "🐢"]
    assert named("👧🏽 50 60 50 sad", "☃️ 50 60 50 sad", "👸🏿 5 5 5 angry") == []


def test_only_reviewed_pictures_are_served():
    import asyncio
    from aiohttp.test_utils import make_mocked_request
    from core.board import routes

    def get(name):
        request = make_mocked_request("GET", f"/board/static/art/{name}.svg", match_info={"name": name})
        return asyncio.run(routes.art(request))
    found = get("part-sun")
    assert found.status == 200 and found.headers["Content-Type"] == "image/svg+xml" and "default-src 'none'" in found.headers["Content-Security-Policy"]
    sad = get("part-robot-sad")
    assert sad.status == 200 and sad.body == MADE["part-robot-sad"].encode() and sad.headers["Content-Type"] == "image/svg+xml"
    assert get("story-meadow-rain").status == get("part-bear-sleepy-bed").status == 200
    assert get("story-forest-rain").status == get("part-cat-kick").status == get("part-sun-sad").status == get("part-robot-bored").status == 404
    assert [get(name).status for name in ("README", "../validation", "part-nothing", "")] == [404] * 4


def test_draw_operation():
    assert Scene().apply([DRAW]).items["pic"] == DRAW
    Scene().apply([dict(DRAW, parts=["👨‍👩‍👧 0 100 120", "❤️ 5 5 3", "⬆️ 50 50 10", "🏴󠁧󠁢󠁥󠁮󠁧󠁿 1 1 9"][:3])])
    Scene().apply([dict(DRAW, parts=["🤖 50 60 50 sad", "🤖 50 60 50 flip sad", "🍎 50 60 50 sad", "🐻 50 60 50 flip sleepy bed", "👦 9 9 9 kick"])])
    bad = [[], "☀️ 1 1 9", ["☀️ 1 1 9"] * 17, [1], ["sun 1 1 9"], ["<b> 1 1 9"], ["☀️ 1 1"], ["☀️ 101 1 9"], ["☀️ 1 1 2"], ["☀️ 1 1 121"],
           ["☀️ -1 1 9"], ["☀️ 1.5 1 9"], ["☀️ 1 1 9 spin"], ["☀️ 1 1 9 <b>"], ["☀️ 1 1 9 sad1"], ["☀️ 1 1 9  sad"], ["☀️ 1 1 9 sad 5"], ["☀️ 1 1 9 sad flip"], ["🤖 1 1 9 kick sad"], ["🤖 1 1 9 kick bed"], ["☀️ 1 1 9 Sad"], ["🤖 sad 1 1 9"], ["☀️ 1 1 9\n"], ["\u200d 1 1 9"], ["☀️ ١ 1 9"], ["A☀️ 1 1 9"], ["☀️" * 9 + " 1 1 9"]]
    for change in [*({"parts": parts} for parts in bad), {"back": "moonbase"}, {"back": "../x"}, {"back": ["sky"]}, {"alt": ""}, {"url": "x"}]:
        with pytest.raises(Invalid):
            Scene().apply([{**DRAW, **change}])
    with pytest.raises(Invalid):  # A picture has no parts to point at.
        Scene().apply([{"op": "image", "id": "x", "asset": "learn-water", "alt": "Víz"}, {"op": "highlight", "target": "x", "part": 1}])


def test_every_prepared_question_has_a_cover():
    riddles, quizzes = library.everything("riddle"), library.everything("quiz")
    assert {"riddle-" + item["category"] for item in riddles} == {name for name in ART if name.startswith("riddle-")}
    assert {item["id"] for item in quizzes} == kids.quiz_covers().keys()
    assert set(kids.quiz_covers().values()) == {name for name in ASSETS["image"] if name.startswith("quiz-")}
    question, solved = boards.riddle_ops(riddles[0]), boards.riddle_ops(riddles[0], solved=True)
    assert [op["asset"] for op in question if op["op"] == "image"] == ["riddle-" + riddles[0]["category"]]
    assert not any(op["op"] == "image" for op in solved)
    for ops in (question, solved, boards.quiz_ops(quizzes[0], ("a", "b", "c")), boards.quiz_ops(quizzes[0], (), solved=True)):
        Scene().apply(ops)
    # An unknown category or question just has no picture.
    assert boards.cover("riddle-other", "x") == boards.cover("", "x") == []


# What a cover shows, in Hungarian. No question with that cover may ask for it.
SHOWN = {
    "riddle-animals": "bokor mancsnyom bogyó", "riddle-household": "lepel szőnyeg", "riddle-wordplay": "kirakó buborék szalag",
    "riddle-food": "búra tálca abrosz gőz", "riddle-nature": "hátizsák távcső domb fű", "riddle-weather_seasons": "mutató oszlop",
    "riddle-body": "figura keret", "riddle-objects": "ajándék doboz masni", "riddle-logic": "labirintus sövény égő",
    "riddle-people_jobs": "kötény kabát fogas szerszámosláda",
    "quiz-animals": "kalap távcső nagyító mancsnyom", "quiz-nature": "palánta cserép hőmérő asztal", "quiz-home": "óra tál polc",
    "quiz-world": "bőrönd földgömb iránytű térkép", "quiz-history": "láda tekercs pajzs gyertya sisak", "quiz-science": "mikroszkóp lombik",
    "quiz-arts": "paletta ecset könyv függöny", "quiz-body": "táska ragtapasz kötszer maci", "quiz-space": "távcső kupola csillag",
    "quiz-tech": "fogaskerék égő tervrajz csavarhúzó rugó",
}


def test_covers_do_not_show_an_answer():
    assert SHOWN.keys() == {name for name in ART if name.startswith(("riddle-", "quiz-"))}
    covers = [(item, "riddle-" + item["category"]) for item in library.everything("riddle")]
    covers += [(item, kids.quiz_covers()[item["id"]]) for item in library.everything("quiz")]
    for item, cover in covers:
        answers = set(re.findall(r"\w+", " ".join([item["answer"], *item["accept"]]).lower()))
        assert not answers & set(SHOWN[cover].split()), (item["id"], cover)
        # The page can be inspected: name and alt text depend on the category only, and the solution's picture is not there yet.
        riddle = cover.startswith("riddle-")
        ops = boards.riddle_ops(item, len(item["hints"])) if riddle else boards.quiz_ops(item, [item["answer"], *item["wrong"]])
        assert [op for op in ops if op["op"] in ("image", "draw", "svg")] == [
            {"op": "image", "id": "cover", "asset": cover, "alt": "Rejtély" if riddle else "Kvíz"}]
        assert not answers & set(re.findall(r"[^\W_]+", cover)), (item["id"], cover)
        assert not any(op.get("id") in ("answer", "why") for op in ops)


def test_a_picture_waits_for_the_voice(monkeypatch):
    from threading import RLock
    from types import SimpleNamespace as NS
    monkeypatch.setattr(board.hub, "boards", {})
    target = board.hub.board("a")
    conn = NS(device_id="a", session_id=None, sentence_id="new", voiced_sid="old", turn_count=3, _turn_lock=RLock(), _pending_board=None)
    assert not boards.hold(conn, target, [DRAW])  # Nobody watches: the tool says so instead.
    target.subscribe()
    target.owner = "another connection"
    assert not boards.hold(conn, target, [DRAW])
    target.owner = None
    assert boards.hold(conn, target, [{"op": "clear"}, DRAW]) and boards.hold(conn, target, [{"op": "text", "id": "t", "text": "Kutya"}])
    for bad in ([dict(DRAW, back="nowhere")], [], [{"op": "text", "id": f"t{i}", "text": "x"} for i in range(31)]):
        with pytest.raises(Invalid):
            boards.hold(conn, target, bad)
    assert not target.scene.items
    boards.heard(conn, "old")
    assert not target.scene.items
    boards.heard(conn, "new")
    assert list(target.scene.items) == ["pic", "t"] and conn._pending_board is None
    assert not boards.hold(conn, target, [DRAW])  # The voice is on, so the next picture goes straight out.


@pytest.mark.parametrize("mark, scene", [
    ("forest | 🐻 35 70 45 | 🍯 60 80 20 flip | Maci az erdőben", dict(op="draw", back="forest", parts=["🐻 35 70 45", "🍯 60 80 20 flip"], alt="Maci az erdőben")),
    ("forest | 🐻 35 70 45 sad flip | Szomorú maci", dict(op="draw", back="forest", parts=["🐻 35 70 45 flip sad"], alt="Szomorú maci")),
    ("forest | 🐻 35 70 45 sad, | 🐰 Álmos 60 70 40 | Szomorú maci", dict(op="draw", back="forest", parts=["🐻 35 70 45 sad", "🐰 60 70 40 sleepy"], alt="Szomorú maci")),
    ("forest|🐻 35 70 45|🍯 sok|Maci", dict(op="draw", back="forest", parts=["🐻 35 70 45"], alt="Maci")),
    ("nowhere | 🐻 35 70 45 | Maci", dict(op="text", text="🐻 Maci")), ("🐻🌲 Maci", dict(op="text", text="🐻🌲 Maci")),
    ("forest | Maci", dict(op="text", text="Maci")), ("forest | <script> | <b>", None), ("", None), (" | ", None)])
def test_a_tale_marker_becomes_a_scene(mark, scene):
    """A bad field costs only itself, a bad drawing falls back to emojis with the caption."""
    assert boards._scene(mark) == (scene and dict(scene, id="scene"))


def test_story_scenes_can_be_drawn(monkeypatch):
    from types import SimpleNamespace as NS
    shown = []
    monkeypatch.setattr(boards, "publish", lambda conn, ops: shown.append(ops))
    conn = NS(sentence_id="s", voiced_sid=None, client_abort=False, story_active=True, kids_tale=True)
    text = "".join(map(boards.marks(conn, "s").push, ["Volt egy maci. [", "[forest | 🐻 35 70 45 | Maci az erd", "őben]", "] Elindult."]))
    assert text.split() == ["Volt", "egy", "maci.", "Elindult."] and not shown
    boards.heard(conn, "s")
    assert shown == [[{"op": "clear"}, dict(op="draw", id="scene", back="forest", parts=["🐻 35 70 45"], alt="Maci az erdőben")]]
    Scene().apply(shown[0])
    assert board.DRAWING in boards.STORY_INSTRUCTION and board.SCENERY.keys() == BACKS
    assert boards._scene(boards.STORY_INSTRUCTION.split("[[")[1].split("]]")[0])["op"] == "draw"  # Our own example is a good one.
