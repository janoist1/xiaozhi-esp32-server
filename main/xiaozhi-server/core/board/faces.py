"""Moods of the characters in art/: the group "face" of a part is replaced by one drawn here. A new character needs its group and one line below."""
import re

MOODS = ("happy", "sad", "surprised", "angry", "sleepy")
INK, WHITE, TEAR, ROSE, RED, THROAT = "#163935", "#FFFEFA", "#4AA8C7", "#F39C89", "#E8604C", "#7A2436"
# Part -> from the middle to an eye, middle x, eye y, eye size, mouth y, half width of the mouth, cheeks (0: none).
FACES = {
    "robot": (43, 205, 228, 20, 272, 25, 0), "child": (33, 399.5, 167, 15, 203, 19, 12), "girl": (33, 399.5, 167, 15, 203, 19, 12),
    "princess": (33, 399.5, 167, 15, 203, 19, 12), "teddy": (59, 567, 202, 20, 280, 26, 20), "bear": (59, 572, 200, 20, 280, 26, 20),
    "cat": (59, 572, 204, 23, 274, 24, 0), "dog": (55, 572, 194, 20, 280, 28, 0), "fox": (59, 572, 200, 19, 290, 20, 0),
    "rabbit": (57, 572, 204, 21, 276, 22, 19), "dragon": (56, 572, 190, 22, 286, 32, 0), "dinosaur": (58, 572, 184, 22, 284, 34, 0),
    "unicorn": (62, 572, 200, 21, 288, 22, 18), "snowman": (40, 572, 176, 16, 238, 26, 15),
}
GROUP = re.compile(r'<g id="face">(?:(?!</?g\b).)*</g>', re.S)


def path(d, fill="none", stroke=None, width=6):
    line = f' stroke="{stroke}" stroke-width="{width:.1f}" stroke-linecap="round" stroke-linejoin="round"' if stroke else ""
    return f'<path fill="{fill}"{line} d="{re.sub(r"-?[0-9.]+", lambda n: f"{float(n[0]):.1f}", d)}"/>'


def oval(x, y, rx, ry, fill):
    return f'<ellipse cx="{x:.1f}" cy="{y:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" fill="{fill}"/>'


def eye(x, y, e, s, mood, ink, glint, white):
    """One eye with its brow. s is -1 or 1 and points away from the nose."""
    line = max(5, e * .36)
    if mood == "surprised":
        return [oval(x, y, e * 1.3, e * 1.55, "#5B6C78"), oval(x, y, e * 1.1, e * 1.35, white), oval(x, y, e * .7, e * .88, ink), oval(x - e * .25, y - e * .35, e * .28, e * .32, glint),
                path(f"M{x - s * e} {y - e * 2.1}Q{x} {y - e * 2.7} {x + s * e} {y - e * 2}", stroke=ink, width=line)]
    if mood == "sleepy":
        return [path(f"M{x - e} {y}Q{x} {y + e * 1.1} {x + e} {y}", stroke=ink, width=line * 1.1),
                path(f"M{x + s * e * .85} {y + e * .25}L{x + s * e * 1.35} {y + e * .6}", stroke=ink, width=line * .8)]
    if mood == "happy":
        return [oval(x, y, e * .85, e * 1.15, ink), oval(x - e * .25, y - e * .38, e * .32, e * .36, glint),
                oval(x + e * .25, y + e * .4, e * .15, e * .17, glint)]
    sad = mood == "sad"  # The lid and the brow fall away from the nose, or towards it.
    near, far, brow_near, brow_far = (-1.15, -.45, -1.95, -1.15) if sad else (-.2, -1.05, -.65, -1.75)
    return [path(f"M{x - s * e * .8} {y + e * near}L{x + s * e * .85} {y + e * far}"
                 f"C{x + s * e * 1.05} {y + e * 1.5} {x - s * e * .95} {y + e * 1.6} {x - s * e * .8} {y + e * near}Z", ink),
            oval(x - e * .15, y + e * .1, e * .24, e * .26, glint),
            path(f"M{x - s * e * 1.05} {y + e * brow_near}L{x + s * e * 1.2} {y + e * brow_far}", stroke=ink, width=line * (1 if sad else 1.35))]


def mouth(x, y, w, mood, ink, inside, tongue):
    line = max(5, w * .27)
    if mood == "happy":
        smile = path(f"M{x - w} {y - w * .3}Q{x} {y} {x + w} {y - w * .3}Q{x + w * .9} {y + w * .95} {x} {y + w * .95}"
                     f"Q{x - w * .9} {y + w * .95} {x - w} {y - w * .3}Z", inside, inside, 5)
        return [smile, oval(x, y + w * .62, w * .45, w * .24, tongue)] if tongue else [smile]
    if mood in ("surprised", "sleepy"):
        return [oval(x, y + w * .3, w * .5, w * .65, inside) if mood == "surprised" else oval(x, y + w * .2, w * .4, w * .34, inside)]
    return [path(f"M{x - w * .85} {y + w * .55}Q{x} {y - w * .55} {x + w * .85} {y + w * .55}", stroke=ink, width=line)]


def tear(x, y, d, fill, glint):
    return [path(f"M{x} {y}Q{x + d} {y + d * 1.5} {x} {y + d * 2.1}Q{x - d} {y + d * 1.5} {x} {y}Z", fill),
            oval(x - d * .15, y + d * 1.4, d * .15, d * .25, glint)]


def face(name, mood):
    apart, middle, y, e, my, w, cheek = FACES[name]
    screen = name == "robot"  # Light on a dark display.
    ink, glint, white, inside, tongue = ("#38E1FF", "#DFF4E9", "#1F6B8C", "#38E1FF", None) if screen else (INK, WHITE, WHITE, THROAT, ROSE)
    out = []
    for s in (-1, 1):
        x = middle + s * apart
        if cheek:
            out.append(oval(x + s * e * .9, y + e * 1.75, cheek * (1.15 if mood == "happy" else 1), cheek * .6, RED if mood == "angry" else ROSE))
        out += eye(x, y, e, s, mood, ink, glint, white)
    out += mouth(middle, my, w, mood, ink, inside, tongue)
    if mood == "sad":
        for s, drop in ((-1, 1.5), (1, 1.9)):
            out += tear(middle + s * (apart + e * .35), y + e * drop, e * .8, "#DFF4E9" if screen else TEAR, ink if screen else "#DFF4E9")
    return "".join(out)


def moods(art):
    """Name of a picture -> SVG text, for every character in every mood."""
    pictures = {}
    for name in FACES:
        text = art["part-" + name].read_text(encoding="utf-8")
        for mood in MOODS:
            drawn = f'<g id="face">{face(name, mood)}</g>'
            pictures[f"part-{name}-{mood}"], found = GROUP.subn(lambda _: drawn, text)
            if found != 1:
                raise ValueError(f"part-{name}: needs one group with the id face, without groups in it")
    return pictures
