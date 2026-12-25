"""The stage of a drawing: feet on the ground, sizes that fit, faces in sight, one light. And that the scene itself keeps the model's numbers."""
import json
import random
import re

import pytest

from core.board import Board, faces, parts, stage
from core.board.routes import MADE, STATIC
from core.board.validation import ART, BACKS, Invalid


def staged(back, *written):
    op = faces.tidied([{"op": "draw", "id": "pic", "back": back, "parts": list(written), "alt": "x"}])[0]
    return stage.staged(op)["stage"]


def pieces(back, *written):
    return {piece["emoji"]: piece for piece in staged(back, *written)["pieces"] if not piece.get("over")}


def box(piece):
    """Left, top, right and bottom in percent."""
    name = piece.get("art", "")
    words = name.split("-")
    shape = parts.SHAPES.get("-".join(words[::len(words) - 1] if len(words) > 1 else words)) or parts.SHAPES.get(words[0], parts.FONT)
    left, top, right, bottom = (n / 100 - .5 for n in shape)
    return piece["x"] + left * piece["size"] * .75, piece["y"] + top * piece["size"], piece["x"] + right * piece["size"] * .75, piece["y"] + bottom * piece["size"]


def test_feet_stand_on_the_ground():
    for back in stage.GROUND:
        for y in (10, 50, 90):
            dog = pieces(back, f"🐶 40 {y} 40")["🐶"]
            far, near = stage.GROUND[back]
            assert far <= box(dog)[3] <= near + .1 and dog["shadow"][1] == pytest.approx(box(dog)[3], abs=.2), (back, y)
    assert "shadow" not in pieces("space", "🐶 40 40 40")["🐶"] and pieces("space", "🐶 40 40 40")["🐶"]["y"] == 40


def test_a_thing_has_the_size_of_its_kind():
    found = pieces("meadow", "🏠 65 50 20", "🐶 28 70 40", "🐱 50 80 60")
    heights = {emoji: box(piece)[3] - box(piece)[1] for emoji, piece in found.items()}
    assert heights["🏠"] > .9 * heights["🐶"]  # Farther away, and with room for the sun above it.
    assert heights["🏠"] > 1.8 * 20 * .66 and heights["🐱"] < 1.5 * heights["🐶"]
    assert pieces("meadow", "❤️ 50 50 60")["❤️"]["size"] == 60  # A sign is left alone, and so is somebody who is alone.
    assert pieces("meadow", "🐶 50 60 60")["🐶"]["size"] == 60


def test_nobody_hides_a_face():
    for back in ("meadow", "room", "city"):
        found = pieces(back, "🐶 45 70 45", "🐱 50 72 45", "👧 55 68 45")
        order = sorted(found.values(), key=lambda piece: box(piece)[3])
        for rear in order:
            for front in order[order.index(rear) + 1:]:
                assert abs(front["x"] - rear["x"]) > rear["size"] * .75 * .24, (back, rear, front)


def test_relations():
    said = pieces("meadow", "🏠 60 50 50", "🐱 10 90 15 on 1")
    assert said["🐱"]["y"] < said["🏠"]["y"] and abs(said["🐱"]["x"] - said["🏠"]["x"]) < 15
    seen = pieces("city", "🏠 80 45 45", "🐱 80 20 15")
    assert box(seen["🐱"])[3] < box(seen["🏠"])[1] + 10 and "shadow" not in seen["🐱"]
    held = staged("meadow", "👦 50 65 50 holds 2", "🎁 10 60 20")["pieces"]
    assert [piece.get("art") for piece in held] == ["child-hold", "gift", "child-hold-hands"] and abs(held[1]["x"] - held[0]["x"]) < 3
    hidden = staged("forest", "🌳 50 50 60", "🦊 50 70 35 behind 1")["pieces"]
    assert [piece["art"] for piece in hidden] == ["fox", "tree"] and hidden[0]["x"] != hidden[1]["x"]
    staged("meadow", "🐱 50 50 30 on 2", "🐶 50 50 30 on 1")  # In a ring: nobody sits.
    staged("meadow", "🐱 50 50 30 on 2", "🐶 50 50 30 on 3", "🦊 50 50 30 holds 1")


def test_breakfast_is_on_a_table():
    found = staged("room", "👨 18 55 50", "👧 62 62 38", "🍞 35 85 14", "🥛 50 84 12")["pieces"]
    names = [piece.get("art") for piece in found]
    assert names == ["girl-hold", "man-hold", "table", "bread", "milk"]
    assert "table" not in [piece.get("art") for piece in staged("room", "🍞 35 85 14")["pieces"]]


def test_light():
    assert staged("meadow", "🌙 80 15 20", "🐶 40 70 40") | {"pieces": 0} == {"back": "meadow-night", "light": "night", "falls": "", "pieces": 0}
    evening = staged("lake", "🌇 50 20 30", "🐶 40 70 40")
    assert evening["back"] == "lake-evening" and evening["water"] == "lake" and len(evening["pieces"]) == 1  # The emoji is the light, not a picture in the sky.
    rain = staged("meadow", "🌧️ 50 15 30", "🐶 40 70 40")
    assert (rain["back"], rain["light"], rain["falls"]) == ("meadow-rain", "rain", "rain")
    assert staged("room", "🌙 80 15 20")["light"] == "" and staged("winter", "🐶 40 70 40")["falls"] == "snow"
    assert staged("meadow", "☀️ 80 15 20")["back"] == "meadow-sunless" and staged("meadow", "🌧️ 50 20 30", "🌈 50 50 50")["back"] == "meadow"


def test_everything_that_is_asked_for_exists():
    """Anything the validation lets through gets a stage with pictures that exist and places in reach."""
    dice = random.Random(7)
    emojis = [*parts.KINDS, "👧🏿", "👨🏽", "❤️", "⬆️", "👨‍👩‍👧", "🎵"]
    words = ["", " flip", " happy", " sad run", " sit", " flip angry wave", " jump", " hold", " sleepy bed", " kick", " on 1", " behind 2", " holds 3", " happy holds 1"]
    for back in sorted(BACKS):
        for _ in range(60):
            written = [f"{dice.choice(emojis)} {dice.randint(0, 100)} {dice.randint(0, 100)} {dice.randint(3, 120)}{dice.choice(words)}" for _ in range(dice.randint(1, 16))]
            found = staged(back, *written)
            light = found["light"] and "-" + found["light"]
            assert "story-" + found["back"] in MADE or "story-" + found["back"] in ART
            assert not found["falls"] or "sky-" + found["falls"] in MADE
            for piece in found["pieces"]:
                assert 0 <= piece["x"] <= 100 and 0 <= piece["y"] <= 100 and 0 < piece["size"] <= 200, (back, written, piece)
                if "art" in piece:
                    layers = [f"-{layer}" for layer in piece.get("alive", ())] + (["-still"] if "tail" in piece.get("alive", ()) else [])
                    for layer in ["", *layers]:
                        name = f"part-{piece['art']}{layer}{light}"
                        assert name in MADE or name in ART, (back, written, name)


def test_the_sun_and_the_moon_are_seen_whole():
    def hidden(back, *written):
        found = staged(back, *written)
        discs = [piece for piece in found["pieces"] if piece.get("art") in ("sun", "moon", "crescent")]
        assert discs, (back, written)
        return [other["emoji"] for disc in discs for other in found["pieces"] if other not in discs and "shadow" in other
                and stage._covers(box(other), disc["x"], disc["y"], disc["size"])], found["back"]
    assert hidden("meadow", "🏠 65 50 55", "🐶 28 70 40") == ([], "meadow-sunless")
    assert hidden("city", "🏢 15 42 60", "🚒 35 74 40") == ([], "city-sunless")
    assert hidden("night", "🏰 22 45 60") == ([], "night-sunless")
    assert hidden("castle", "🌙 70 25 20", "🐲 70 40 50 jump")[0] == []
    assert staged("meadow", "🐶 28 70 40")["back"] == "meadow"  # Nothing in its way: the sun stays where it was drawn.


def test_far_things_are_on_the_far_shore():
    assert box(pieces("lake", "🌋 78 32 40")["🌋"])[3] < 46 and box(pieces("sea", "🌋 90 32 40")["🌋"])[3] < 31


@pytest.mark.parametrize("dog,cat,turned", [
    ("🐶 30 70 40 run", "🐱 72 72 30 run", (True, True)),
    ("🐶 72 70 40 run", "🐱 30 72 30 run", (False, False)),
    ("🐶 30 70 40 run", "🐱 72 72 30 flip run", (False, True)),
    ("🐶 30 70 40 run", "🐱 72 72 30", (False, False)),
])
def test_who_chases_runs_after_the_other(dog, cat, turned):
    drawn = pieces("meadow", dog, cat)
    assert tuple(bool(drawn[emoji].get("flip")) for emoji in "🐶🐱") == turned


def test_a_dragon_in_the_air_flies():
    flying, sitting = pieces("castle", "🐲 50 30 45")["🐲"], pieces("castle", "🐲 50 70 45")["🐲"]
    assert flying["art"] == "dragon-jump" and box(flying)[3] < 60 and "shadow" not in flying and sitting["art"] == "dragon"


def overlap(big, spot):
    """How much of the big thing is behind the other."""
    (left, top, right, bottom), (l, t, r, b) = box(big), box(spot)
    return max(0, min(right, r) - max(left, l)) * max(0, min(bottom, b) - max(top, t)) / ((right - left) * (bottom - top))


@pytest.mark.parametrize("back,written", [("castle", ["🐲 50 22 40"]), ("castle", ["🐲 50 25 60 happy jump"]), ("castle", ["🏰 50 55 60", "🐲 50 20 45"]),
                                          ("meadow", ["🏰 50 60 60", "🐲 50 22 40"]), ("night", ["🏰 50 50 80", "🐲 45 15 50 flip", "🌙 80 15 20"])])
def test_what_flies_above_a_castle_leaves_it_in_sight(back, written):
    found = pieces(back, *written)
    dragon, castle = found["🐲"], found["🏰"]  # Also when it was only in the backdrop, which cannot move.
    assert overlap(castle, dragon) <= .21 and "shadow" not in dragon and box(dragon)[1] >= 0
    assert box(dragon)[3] - box(dragon)[1] > 22 and box(castle)[3] - box(castle)[1] > 27 and box(dragon)[1] < box(castle)[1] - 10
    name = staged(back, *written)["back"]
    assert name.startswith("castle-empty") == (back == "castle" and "🏰" not in written[0]) and "part-castle" not in (MADE["story-" + name] if "empty" in name else "")


def test_a_small_flyer_moves_no_castle():
    assert staged("castle", "🦋 50 60 12")["back"] == "castle" and staged("castle", "🐲 50 70 45")["back"] == "castle"


def test_the_shadow_stays_with_who_moves():
    for written in (["🦊 60 80 30 behind 2", "🌳 50 50 70"], ["🏠 60 90 60", "🐱 60 20 20 on 1", "🐶 20 90 40"], ["👧 45 58 65 happy holds 2", "🎁 60 68 25"],
                    ["🚗 50 60 40", "🐱 50 30 20 on 1", "🌙 50 20 30"], ["🐶 60 80 30 behind 2", "🏠 50 50 70", "☀️ 50 20 30"]):
        for back in ("forest", "meadow", "night", "city"):
            for emoji, piece in pieces(back, *written).items():
                if "shadow" in piece:
                    assert piece["shadow"][:2] == [pytest.approx(piece["x"], abs=.2), pytest.approx(box(piece)[3], abs=.2)], (back, written, emoji)
            carried = pieces(back, *written)
            assert all("shadow" not in carried[emoji] for emoji in "🐱🎁" if emoji in carried)


def test_a_house_seen_from_its_corner_stands_on_its_whole_base():
    for flip in ("", " flip"):
        house = pieces("night", "🏠 50 68 58" + flip, "🐱 50 32 28 on 1")["🏠"]
        assert box(house)[3] > 80  # Alone with who sits on it, it stands in front, not on the far slope.
        low = max(house["base"], key=lambda point: point[1])
        assert 0 < low[1] - box(house)[3] < 4 and (low[0] < house["x"]) == (not flip)


def test_flip_turns_every_pose_around():
    for pose in ("run", "jump", "wave", "sit"):
        for emoji in ("🐶", "🐲", "👧", "🤖"):
            left, right = pieces("meadow", f"{emoji} 50 70 40 {pose}")[emoji], pieces("meadow", f"{emoji} 50 70 40 flip {pose}")[emoji]
            assert right == left | {"flip": True}
    css = (STATIC / "board.css").read_text()  # The box of a mirrored part must not become its origin: it would jump aside.
    assert not re.search(r"\.scene g[^{]*{[^}]*transform-box", css)


def test_the_scene_keeps_what_the_model_wrote():
    board = Board()
    viewer = board.subscribe()
    op = {"op": "draw", "id": "pic", "back": "meadow", "parts": ["🐶 28 10 40 happy"], "alt": "Kutya"}
    assert board.publish(1, [{"op": "clear"}, op]) == "queued" and board.scene.items["pic"] == op
    sent = json.loads(board.log[-1][2])["ops"][1]
    assert sent["parts"] == op["parts"] and sent["stage"]["pieces"][0]["y"] > 40
    again = [op for frame in board.replay(99) for op in json.loads(frame)["ops"] if op["op"] == "draw"]
    assert again == [sent] and viewer
    with pytest.raises(Invalid):  # The model cannot set the stage itself.
        board.publish(2, [sent])
    assert stage.staged({"op": "text", "id": "t", "text": "🐱🐶 Barátok"})["art"] == {"🐱": "cat", "🐶": "dog"}
