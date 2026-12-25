"""Every picture the page can ask for, made from the files in art/ when it is first wanted: "part-dog-happy-run-tail-night" is the tail alone of a happy
running dog at night. A name is part-NAME, then at most one each of skin tone, mood, pose, layer and light, in this order; or story-NAME with a weather
or a light; or one of the pictures that lie over a scene (falling rain and snow, stars, waves)."""
import colorsys
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from functools import lru_cache

from . import faces, figures, parts, poses
from .validation import ART

ET.register_namespace("", "http://www.w3.org/2000/svg")
G = "{http://www.w3.org/2000/svg}g"
LAYERS = ("tail", "still", "lids", "hands", "rim")  # still: without the tail. lids: closed eyes, shown for a moment over the open ones. rim: moonlight behind it
LIGHTS = ("night", "evening", "rain", "winter")
DARK = ("castle", "city", "forest", "lake", "meadow", "mountain", "sea", "town", "yard", "winter")  # backdrops that have a night and an evening
GLOW = {"sun", "moon", "star", "candle", "bulb", "crescent", "snore", "volcano", "heart"}  # they bring their own light
WINDOWS = {  # what shines in the dark
    "house": "#163F45 #8DD3D5", "townhouse": "#8DD3D5 #C7EDEE", "castle": "#79CADD #66BDCF", "skyscraper": "#D3F0F5", "school": "#A9DDEB #4AA8C7",
    "town": "#42657A #35657A #365571 #315870", "yard": "#163F45 #8DD3D5"}
LID = {"robot": "#1B2A52", "teddy": "#D99145", "snowman": "#F3F9FB"}
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="{}">{}</svg>'


FIGURE, FACE = .3, .1  # how much of the light a figure takes, and its face and skin: they are what the picture is about


def tint(colour, light, share=1):
    r, g, b = (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, bright, s = colorsys.rgb_to_hls(r, g, b)
    if light in ("night", "rain"):
        r, g, b = colorsys.hls_to_rgb(h, bright, s * (.95 if light == "night" else .85))
    times, plus = {"night": ((.78, .78, .92), (.01, .02, .08)), "evening": ((1, .84, .74), (.03, 0, .05)),
                   "rain": ((.9, .93, .96), (0, .005, .015)), "winter": ((.94, .97, 1), (.02, .025, .04))}[light]
    lit_ = (min(1, c * k + p) * 255 for c, k, p in zip((r, g, b), times, plus))
    return "#" + "".join(f"{round(int(colour[i:i + 2], 16) * (1 - share) + c * share):02X}" for i, c in zip((1, 3, 5), lit_))


def lit(text, light, name, lids=False):
    """The picture in another light. Windows shine at night and in the evening."""
    if name in faces.FACES:
        skins = {colour for tone in faces.SKIN.values() for colour in tone} if name in parts.TONED else ()
        start, face, end = re.split(r'(<g id="face">.*?</g>)', text, maxsplit=1, flags=re.S) if '<g id="face">' in text and not lids else (text, "", "")
        return "".join(re.sub("#[0-9A-Fa-f]{6}", lambda colour: tint(colour[0], light, FACE if colour[0] in skins else share), part)
                       for part, share in ((start, FIGURE), (face, FACE), (end, FIGURE)))
    shining = WINDOWS.get(name, "").split() if light in ("night", "evening") else []
    return re.sub("#[0-9A-Fa-f]{6}", lambda colour: "#FFD56B" if colour[0] in shining else tint(colour[0], light), text)


def _branch(node, name):
    """The way from a node down to the group with this id, or None."""
    if node.get("id") == name:
        return [node]
    for child in node:
        if way := _branch(child, name):
            return [node, *way]
    return None


def only(text, name):
    root = ET.fromstring(text)
    way = _branch(root, name)
    if not way:
        return None
    for node, child in zip(way, way[1:]):
        node[:] = [child]
    return ET.tostring(root, encoding="unicode")


def without(text, name):
    root = ET.fromstring(text)
    way = _branch(root, name)
    if way:
        way[-2].remove(way[-1])
    return ET.tostring(root, encoding="unicode")


def _lids(name, mood, tone):
    apart, middle, y, e, *_ = faces.FACES[name]
    skin = faces.SKIN[tone or "medium"][0] if name in parts.TONED else LID.get(name) or figures.FUR[name][0]
    ink, wide = ("#38E1FF", 1.45) if name == "robot" else (faces.INK, 1.25)
    out = ""
    for side in (-1, 1):
        x, big = middle + side * apart, wide * (1.2 if mood == "surprised" else 1)
        out += faces.oval(x, y, e * big, e * big * 1.25, "#C08A55" if name == "dog" and side > 0 else skin)
        out += faces.path(f"M{x - e} {y + e * .1}Q{x} {y + e * 1.1} {x + e} {y + e * .1}", stroke=ink, width=max(5, e * .36))
    return out


def _figure(name, tone, mood, pose, layer):
    text = ART["part-" + name].read_text(encoding="utf-8")
    if tone:
        text = faces.skinned(text, tone)
    inner = _lids(name, mood, tone or ("light" if name == "princess" else None)) if layer == "lids" else faces.face(name, mood) if mood else None
    if inner:
        text = faces.GROUP.sub(lambda _: f'<g id="face">{inner}</g>', text)
    if pose == "bed":
        text = poses.in_bed(name, text)
    elif pose == "kick":
        text = poses.kicking(name, text)
    elif pose:
        shoe = figures.group(ART["part-child"].read_text(encoding="utf-8"), "foot")
        left, top, side = figures.view(name, pose, text)
        skins = {**faces.SKIN, **(dict.fromkeys(faces.SKIN, faces.SKIN[tone]) if tone else {})}
        text = SVG.format(f"{left} {top} {side} {side}", figures.drawn(name, pose, text, shoe, skins))
    if layer in ("still", "rim"):
        text = without(text, "tail") if poses.has_tail(name, pose) else text
        return text if layer == "still" else re.sub("#[0-9A-Fa-f]{6}", "#CFE3FF", text)
    return only(text, "face" if layer == "lids" else layer) if layer else text


def _part(words):
    name, *rest = words
    file = parts.file(name)
    if file not in ART and name != "bed":
        return None
    face = name in faces.FACES
    found = {}
    for kind, allowed in (("tone", faces.SKIN if name in parts.TONED else ()), ("mood", faces.MOODS if face else ()), ("pose", poses.able(name)),
                          ("layer", LAYERS if face else ()), ("light", LIGHTS)):
        found[kind] = rest.pop(0) if rest and rest[0] in allowed else None
    if rest or found["layer"] in ("tail", "still") and not poses.has_tail(name, found["pose"]) or found["layer"] == "hands" and found["pose"] != "hold":
        return None
    light = found.pop("light")
    text = _figure(name, **found) if face else ART[file].read_text(encoding="utf-8") if file in ART else poses.EMPTY_BED
    return lit(text, light, name, found["layer"] == "lids") if text and light and name not in GLOW and found["layer"] != "rim" else text


def _story(words):
    name, *rest = words
    if "story-" + name not in ART:
        return None
    text = ART["story-" + name].read_text(encoding="utf-8")
    if name == "castle" and rest[:1] == ["empty"]:  # The castle and its shadow gone, for one that the stage puts there itself.
        text, rest = without(re.sub(r'<ellipse[^>]*/>\s*(?=<g id="part-castle")', "", text), "part-castle"), rest[1:]
    if len(rest) > 1:
        return None
    if not rest:
        return text
    if rest[0] == "rain" and name in poses.WET:
        return poses.rainy(text)
    if rest[0] == "sunless" and name in poses.SUNNY:
        return poses.sunless(text)
    if rest[0] in ("night", "evening") and name in DARK:
        text = poses.sunless(text)
        if rest[0] == "night":
            text = re.sub(r'(<linearGradient id="sky"[^>]*>).*?(?=</linearGradient>)',
                          r'\1<stop stop-color="#18224F"/><stop offset=".7" stop-color="#43468C"/><stop offset="1" stop-color="#7A6BB0"/>', text, flags=re.S)
            head, sky, ground = re.split(r'(<linearGradient id="sky".*?</linearGradient>)', text, maxsplit=1, flags=re.S) if 'id="sky"' in text else ("", "", text)
            return lit(head, "night", name) + sky + lit(ground, "night", name)
        text = re.sub(r'(<linearGradient id="sky"[^>]*>).*?(?=</linearGradient>)',
                      r'\1<stop stop-color="#8D86D8"/><stop offset=".55" stop-color="#FFB9A0"/><stop offset="1" stop-color="#FFE9A8"/>', text, flags=re.S)
        return lit(text, "evening", name)
    return None


def _spread(count, low, high):
    """Places that look strewn and are the same every time."""
    return [(round((i * 211.3 + 37) % 800), round(low + (i * 97.7 + 13) % (high - low))) for i in range(count)]


def _sky(words):
    """Pictures that lie over the whole scene. What falls is drawn twice, one below the other, so that the page can move it without an end."""
    if words == ["rain"]:
        drops = "".join(f"M{x} {y + row}l-7 30" for row in (0, 600) for x, y in _spread(34, 0, 570))
        body = f'<path fill="none" stroke="#E6F3F5" stroke-width="4" stroke-linecap="round" opacity=".5" d="{drops}"/>'
    elif words == ["snow"]:
        body = "".join(f'<circle cx="{x}" cy="{y + row}" r="{4 + i % 3 * 2}" fill="#FFFEFA" opacity=".9"/>' for row in (0, 600) for i, (x, y) in enumerate(_spread(30, 0, 600)))
    elif words in (["stars", "1"], ["stars", "2"]):
        half = int(words[1])
        spots = [(x, y) for x, y in _spread(34, 14, 200) if (x - 178) ** 2 + (y - 132) ** 2 > 125 ** 2][half - 1::2]  # not on the moon
        body = "".join(f'<path fill="#FFE9A8" d="M{x} {y - r}Q{x + 1} {y - 1} {x + r} {y}Q{x + 1} {y + 1} {x} {y + r}Q{x - 1} {y + 1} {x - r} {y}Q{x - 1} {y - 1} {x} {y - r}Z"/>'
                       if r > 6 else f'<circle cx="{x}" cy="{y}" r="3" fill="#FFFEFA"/>' for i, (x, y) in enumerate(spots) for r in ((13, 4, 4, 9, 4)[i % 5],))
        return SVG.format("0 0 800 600", body)
    elif words[0] == "waves" and words[1:] in (["lake"], ["sea"]):
        low, high = (292, 372) if words[1] == "lake" else (246, 316)
        spots = _spread(9, low, high)
        return SVG.format("0 0 800 600", '<path fill="none" stroke="#FFFEFA" stroke-width="4" stroke-linecap="round" opacity=".65" d="'
                          + "".join(f"M{x} {y}q14 -7 28 0t28 0" for x, y in spots) + '"/>')
    else:
        return None
    return SVG.format("0 0 800 1200", body)


@lru_cache(maxsize=512)
def made(name):
    """SVG text, or None for a name that means nothing."""
    kind, *words = name.split("-")
    maker = {"part": _part, "story": _story, "sky": _sky}.get(kind)
    return maker(words) if maker and words else None


class Pictures(Mapping):
    """Name -> SVG text. Iterating gives the pictures without a layer or a light."""

    def __getitem__(self, name):
        text = made(name)
        if text is None:
            raise KeyError(name)
        return text

    def __iter__(self):
        for name in faces.FACES:
            tones = ("", *("-" + tone for tone in faces.SKIN)) if name in parts.TONED else ("",)
            yield from (f"part-{name}{tone}{mood}{pose}" for tone in tones for mood in ("", *("-" + m for m in faces.MOODS))
                        for pose in ("", *("-" + p for p in poses.able(name))) if tone or mood or pose)
        yield "part-bed"
        yield from (f"story-{back}-rain" for back in poses.WET)
        yield from (f"story-{back}-sunless" for back in poses.SUNNY)
        yield from ("story-castle-empty", "story-castle-empty-sunless", "story-castle-empty-night", "story-castle-empty-evening")
        yield from (f"story-{back}-{light}" for back in DARK for light in ("night", "evening"))
        yield from ("sky-rain", "sky-snow", "sky-stars-1", "sky-stars-2", "sky-waves-lake", "sky-waves-sea")

    def __len__(self):
        return sum(1 for _ in self)
