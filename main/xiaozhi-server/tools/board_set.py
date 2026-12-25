"""Take pictures of ordinary things over from Microsoft Fluent Emoji (MIT, github.com/microsoft/fluentui-emoji) as core/board/art/set-*.svg.

  python tools/board_set.py path/to/fluentui-emoji 🌋 🍞=bread 🥛=milk

Every picture goes through the same steps, nothing is corrected by hand: soft filters go, soft gradients become three flat tones with a clear edge and all
colours a little warmer and calmer, as in our own parts (art/README.md). Ids and numbers become short, and the picture is cut to a square like a part.
A picture that needs a mask or stays too large is named and not written. Then run tools/board_parts.py --shapes, and list new ones in core/board/parts.py."""
import colorsys
import json
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ART = Path(__file__).resolve().parents[1] / "core/board/art"
NS = "{http://www.w3.org/2000/svg}"
SHAPES = ("path", "rect", "circle", "ellipse", "line")
MOST = 16384
UNIT = 20  # their 32 units become 640, so that whole numbers are enough
LENGTHS = set("x y width height cx cy r rx ry x1 y1 x2 y2 fx fy stroke-width".split())
KEPT = LENGTHS | set("d fill fill-rule fill-opacity opacity stroke stroke-linecap stroke-linejoin stroke-opacity offset stop-color stop-opacity "
                     "gradientTransform gradientUnits transform id".split())
NAMED = {"white": "#FFFFFF", "black": "#000000"}


class Unfit(ValueError):
    pass


def short(number):
    return f"{number:.1f}".rstrip("0").rstrip(".") if abs(number) >= .05 else "0"


def scaled(text):
    return re.sub(r"-?\d*\.?\d+(?:e-?\d+)?", lambda n: f"{float(n[0]) * UNIT:.0f}", text)


def outline(d):
    """Whole numbers with as few separators as an SVG path needs."""
    return re.sub(r"\s+(?=-)|(?<=[A-Za-z])\s+|\s+(?=[A-Za-z])", "", scaled(d))


def transform(text):
    out = []
    for name, inner in re.findall(r"(\w+)\(([^)]*)\)", text):
        numbers = [float(n) for n in re.split(r"[\s,]+", inner.strip())]
        if name == "rotate":
            numbers[1:] = [n * UNIT for n in numbers[1:]]
        elif name == "matrix":
            numbers[4:] = [n * UNIT for n in numbers[4:]]
            out.append("matrix(" + " ".join([*(f"{n:.3f}" for n in numbers[:4]), *map(short, numbers[4:])]) + ")")
            continue
        elif name != "scale":
            numbers = [n * UNIT for n in numbers]
        out.append(f"{name}({' '.join(f'{n:.2f}' if name == 'scale' else short(n) for n in numbers)})")
    return "".join(out)


def rgb(colour):
    colour = NAMED.get(colour, colour)
    if not re.fullmatch("#[0-9A-Fa-f]{6}", colour):
        raise Unfit("colour " + colour)
    return [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]


def ours(channels):
    """Their colours are cool, with violet shadows: calmer there, and lit by our warm sun."""
    h, light, s = colorsys.rgb_to_hls(*channels)
    if .62 < h < .95:  # violet shadows and greys
        s *= .55
    r, g, b = colorsys.hls_to_rgb(h, min(1, light * 1.05), s)
    return "#" + "".join(f"{round(min(1, c * k) * 255):02X}" for c, k in zip((r, g, b), (1.03, 1, .92)))


def tones(gradient, least):
    """A soft gradient as three flat tones. One that fades out keeps two steps of its opacity: a light or a shade with an edge."""
    stops = [(float(s.get("offset", 0)), rgb(s.get("stop-color", "black")), float(s.get("stop-opacity", 1))) for s in gradient]
    stops.sort(key=lambda stop: stop[0])

    def at(place):
        for (a, one, o1), (b, two, o2) in zip(stops, stops[1:]):
            if place <= b:
                k = max(0, min(1, (place - a) / (b - a))) if b > a else 1
                return [p + (q - p) * k for p, q in zip(one, two)], o1 + (o2 - o1) * k
        return stops[-1][1:]
    clear = any(opacity < 1 for *_, opacity in stops)
    bands = ((0, .3, .12), (.3, .62, .45), (.62, 1, .8))
    out = []
    for start, end, place in bands:
        colour, opacity = at(place) if stops[0][0] <= place else stops[0][1:]
        for edge in (start, end):
            stop = {"offset": short(edge * 100) + "%", "stop-color": ours(colour)}
            if clear:
                stop["stop-opacity"] = f"{opacity * .8:.2f}"
            out.append(stop)
    if clear and max(float(stop["stop-opacity"]) for stop in out) < least:
        return None  # Hardly seen.
    if len({tuple(stop.items())[1:] for stop in out}) == 1:
        return out[:1]
    return out[1:-1]


def points(d):
    """Places on an outline of absolute M, L, H, V, C and Z, close enough for its box."""
    x = y = 0
    for command, inner in re.findall(r"([A-Za-z])([^A-Za-z]*)", d):
        n = [float(v) for v in re.findall(r"-?\d*\.?\d+", inner)]
        if command in "ML":
            for x, y in zip(n[::2], n[1::2]):
                yield x, y
        elif command == "H":
            x = n[-1]
            yield x, y
        elif command == "V":
            y = n[-1]
            yield x, y
        elif command == "C":
            for i in range(0, len(n), 6):
                a, b, c, e, f, g = n[i:i + 6]
                for k in range(1, 9):
                    t = k / 8
                    u = 1 - t
                    yield (u**3 * x + 3 * u * u * t * a + 3 * u * t * t * c + t**3 * f, u**3 * y + 3 * u * u * t * b + 3 * u * t * t * e + t**3 * g)
                x, y = f, g
        elif command not in "Zz":
            raise Unfit("outline with " + command)


def box(shapes):
    xs, ys = [], []
    for tag, a in shapes:
        if tag == "path":
            for x, y in points(a["d"]):
                xs.append(x)
                ys.append(y)
        elif tag == "rect" and "transform" not in a:
            x, y = float(a.get("x", 0)), float(a.get("y", 0))
            xs += [x, x + float(a["width"])]
            ys += [y, y + float(a["height"])]
        elif tag in ("circle", "ellipse") and "transform" not in a:
            x, y, rx, ry = float(a["cx"]), float(a["cy"]), float(a.get("rx", a.get("r", 0))), float(a.get("ry", a.get("r", 0)))
            xs += [x - rx, x + rx]
            ys += [y - ry, y + ry]
    if not xs:
        raise Unfit("no plain outline")
    return min(xs), min(ys), max(xs), max(ys)


def taken_over(text, least):
    """The picture in our form. least: lights and shades fainter than this are left out."""
    root = ET.fromstring(text)
    gradients = {node.get("id"): node for node in root.iter() if node.tag.endswith("Gradient")}
    shapes = []

    def walk(node, opacity=1.0, soft=False):
        for child in node:
            tag = child.tag.removeprefix(NS)
            if tag == "defs":
                continue
            if child.get("mask") or tag == "g" and child.get("clip-path"):
                raise Unfit("needs a mask")
            if tag == "g" and child.get("transform"):
                raise Unfit("moved group")
            inner = opacity * float(child.get("opacity", 1))
            blurred = soft or "filter" in child.attrib and "_f_" in child.get("filter")  # A blurred light or shade: flat and fainter here.
            if tag == "g":
                walk(child, inner, blurred)
            elif tag in SHAPES:
                a = {k: v for k, v in child.attrib.items() if k in KEPT and k not in ("opacity", "id")}
                a.setdefault("fill", "none")  # as their root says
                if a["fill"] == "none" and float(a.get("stroke-width", 1)) < .4:
                    continue  # a hairline
                if blurred:
                    inner *= .5
                if blurred and least > .3:
                    continue
                if inner < .99:
                    a["opacity"] = f"{inner:.2f}"
                shapes.append((tag, a))
            else:
                raise Unfit(tag)
    walk(root)
    used, defs, out = {}, [], []
    drawn = {key: tones(gradient, least) for key, gradient in gradients.items()}
    for tag, a in shapes:
        fill, stroke = (a.get(side, "none")[5:-1] for side in ("fill", "stroke"))
        if drawn.get(fill, True) is None or drawn.get(stroke, True) is None:
            continue
        a = {k: outline(v) if k == "d" else scaled(v) if k in LENGTHS else transform(v) if k == "transform" else v for k, v in a.items()}
        for side in ("fill", "stroke"):
            value = a.get(side)
            if value and value.startswith("url("):
                key = value[5:-1]
                if key not in used:
                    used[key] = f"{'abcdefghijklmnopqrstuvwxyz'[len(used) % 26]}{len(used) // 26 or ''}"
                a[side] = f"url(#{used[key]})"
            elif value and value != "none":
                a[side] = ours(rgb(value))
        out.append((tag, a))
    for key, name in used.items():
        gradient = gradients[key]
        radial = gradient.tag.endswith("radialGradient")
        turned = gradient.get("gradientTransform")
        a = {"id": name, "gradientUnits": "userSpaceOnUse"}
        for k, v in gradient.attrib.items():
            if k in LENGTHS:
                a[k] = v if turned and radial else scaled(v)
        if turned:
            # Their round gradients are a unit circle that the transform makes large: only the transform grows.
            a["gradientTransform"] = re.sub(r"scale\(([^)]*)\)", lambda m: "scale(" + scaled(m[1]) + ")", transform(turned)) if radial else transform(turned)
        inner = "".join("<stop " + attributes(stop) + "/>" for stop in drawn[key])
        kind = "radialGradient" if radial else "linearGradient"
        defs.append(f"<{kind} {attributes(a)}>{inner}</{kind}>")
    left, top, right, bottom = box(out)
    side = max(right - left, bottom - top) * 1.04
    view = " ".join(short(n) for n in ((left + right - side) / 2, (top + bottom - side) / 2, side, side))
    body = "".join(f"<{tag} {attributes(a)}/>" for tag, a in out)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}"><defs>{"".join(defs)}</defs>{body}</svg>\n'


def attributes(a):
    return " ".join(f'{k}="{v}"' for k, v in a.items())


def main(repo, emojis):
    index = {}
    for about in Path(repo).glob("assets/*/metadata.json"):
        found = [*about.parent.glob("Color/*.svg"), *about.parent.glob("Default/Color/*.svg")]
        if found:
            index[json.loads(about.read_text(encoding="utf-8"))["glyph"].replace("\ufe0f", "")] = found[0]
    failed = 0
    for wanted in emojis:
        emoji, _, called = wanted.partition("=")
        try:
            source = index.get(emoji.replace("\ufe0f", ""))
            if not source:
                raise Unfit("not in the set")
            for least in (.1, .25, .4, .6, 1):  # A detailed one gives up its faintest lights until it is small enough.
                text = taken_over(source.read_text(encoding="utf-8"), least)
                if len(text) <= MOST:
                    break
            if len(text) > MOST:
                raise Unfit(f"{len(text)} bytes")
            name = "set-" + (called or re.sub("[^a-z0-9]+", "", source.stem.split("_color")[0].lower()))
            (ART / f"{name}.svg").write_text(text, encoding="utf-8")
            print(emoji, name, len(text))
        except Unfit as why:
            failed += 1
            print(emoji, "FAILED:", why)
    shutil.copy(Path(repo) / "LICENSE", ART / "LICENSE-fluent-emoji.txt")
    return failed


if __name__ == "__main__":
    sys.exit(bool(main(sys.argv[1], sys.argv[2:])))
