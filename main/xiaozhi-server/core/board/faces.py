"""Moods of the characters in art/: the group "face" of a part is replaced by one drawn here. A new character needs its group, a line in FACES and
its emoji in CHARACTERS and board.js."""
import re

from core.utils.stop_phrases import fold

from . import poses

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
CHILDREN = "👦🧒👧👸"
CHARACTERS = CHILDREN + "🤖🧸🐱🐈🐶🐕🦊🐻🐰🐇🐲🐉🦖🦄⛄☃"
CAT_FACES = {"😸": "happy", "😿": "sad", "🙀": "surprised", "😾": "angry"}
# What the model may write for a mood, without accents. A Hungarian word can slip in from the child's sentence.
WORDS = {word: mood for mood, words in {
    "happy": "happy cheerful joyful excited smiling laughing happily vidam boldog mosolygos mosolygo nevetos neveto", "sad": "sad crying unhappy tearful szomoru siro sirva",
    "surprised": "surprised shocked amazed scared afraid frightened meglepett ijedt felos csodalkozo", "angry": "angry mad furious grumpy merges duhos haragos",
    "sleepy": "sleepy sleeping asleep tired almos alvo alszik faradt"}.items() for word in words.split()}
_EMOJI = re.compile("[\u2190-\u2bff\U0001f000-\U0001faff]")
_NOT = {"nem", "not", "no", "never", "without", "false"}
_LINKS = {"in", "of", "a", "az", "the", "his", "her", "its", "to", "sleep", "sleeping", "lying", "alszik", "fekszik", "van"}  # between "not" and a pose
# Feelings without a face of ours. Only these are reported: "robot 🤖 50 60 50" names what the picture does show.
UNSEEN = frozenset("proud bored shy confused embarrassed ashamed disgusted jealous nervous worried lonely curious calm loving disappointed guilty sick hungry "
                   "buszke unott unatkozo felenk szegyenlos zavart undorodo irigy feltekeny ideges aggodo aggodalmas maganyos kivancsi nyugodt szerelmes "
                   "csalodott beteg ehes".split())
FACE_EMOJIS = {emoji: mood for mood, emojis in {"happy": "😀😃😄😁😆😊🙂😂🤣", "sad": "😢😭☹🙁😞😔🥺", "surprised": "😮😲😯😱😨", "angry": "😠😡🤬",
                                                "sleepy": "😴😪🥱"}.items() for emoji in emojis}
# Base, shade, light and nose shade of the skin. A child is drawn in one of them; a skin tone on its emoji picks another.
SKIN = {"light": ("#F2C49A", "#CF9468", "#FFE0C2", "#DDA377"), "medium": ("#D9A066", "#AD6846", "#F6CDA6", "#B9754A"),
        "dark": ("#9A6240", "#6F4229", "#BC8258", "#7F4E33")}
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
        return [path(f"M{x - e * 1.15} {y}Q{x} {y + e * 1.7} {x + e * 1.15} {y}", stroke=ink, width=line * 1.25),
                path(f"M{x + s * e * .8} {y + e * .55}L{x + s * e * 1.3} {y + e}M{x + s * e * .25} {y + e * .85}L{x + s * e * .45} {y + e * 1.4}", stroke=ink, width=line * .8)]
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


def skinned(text, tone):
    known = {old: new for colours in SKIN.values() for old, new in zip(colours, SKIN[tone])}
    return re.sub("|".join(known), lambda colour: known[colour[0]], text)


def moods(art):
    """Name of a picture -> SVG text: every character in every mood, the children also in every skin tone."""
    pictures = {}
    for name in FACES:
        text = art["part-" + name].read_text(encoding="utf-8")
        if len(GROUP.findall(text)) != 1:
            raise ValueError(f"part-{name}: needs one group with the id face, without groups in it")
        looks = {f"part-{name}": text}
        if name in ("child", "girl", "princess"):
            looks |= {f"part-{name}-{tone}": skinned(text, tone) for tone in SKIN}
            pictures |= {look: drawn for look, drawn in looks.items() if look != f"part-{name}"}
        for mood in MOODS:
            drawn = f'<g id="face">{face(name, mood)}</g>'
            pictures |= {f"{look}-{mood}": GROUP.sub(lambda _: drawn, plain) for look, plain in looks.items()}
    return pictures


def _feeling(word, known):
    """The known word in this one, also as an adverb: "szomorúan"."""
    return word if word in known else next((stem for end in ("an", "en", "n") if word.endswith(end) and (stem := word[:-len(end)]) in known), None)


def _denied(before):
    """Whether the words before a pose take it back: "not in bed", "out of bed", "nem alszik bed". "not sad bed" does not."""
    while before and before[-1] in _LINKS:
        before = before[:-1]
    return bool(before) and before[-1] in _NOT | {"out", "nincs"}


def _pose(emoji, words):
    """(pose, words for one that this figure has no picture of)."""
    thing = {poses.BED: "bed", poses.BALL: "kick"}.get(_plain(emoji))  # The word stands on the bed or the ball itself: nothing is missing.
    found = [word for index, word in enumerate(words) if word in poses.WORDS and not _denied(words[:index]) and poses.WORDS[word] != thing]
    able = {"bed": CHARACTERS, "kick": poses.KICKING}
    can = [poses.WORDS[word] for word in found if _plain(emoji) in set(able[poses.WORDS[word]]) and drawable(emoji)]
    return (can[0], []) if can else (None, found[:1])


def drawable(emoji):
    """A figure of ours. Only a child has skin tones."""
    plain = _plain(emoji)
    return plain in set(CHILDREN) or plain in set(CHARACTERS) and plain == emoji.replace("\ufe0f", "")


def _mood(words):
    """(mood, feelings we cannot draw, whether a feeling was denied). "nem szomorú" is no mood."""
    moods, unseen, denied = [], [], False
    words = [word for word in words if word not in ("a", "very", "so", "too", "nagyon", "annyira", "tul")]  # "not very sad"
    for before, word in zip(["", *words], words):
        if before in _NOT:
            denied = denied or bool(_feeling(word, WORDS))
        elif known := _feeling(word, WORDS):
            moods.append(WORDS[known])
        elif _feeling(word, UNSEEN):
            unseen.append(word)
    return moods[0] if moods else None, unseen, denied


def _read(part):
    """(the part in our form, feelings we cannot draw), or None for what the validation should refuse."""
    if not isinstance(part, str) or len(part) > 120:
        return None
    tokens, numbers, words = part.split(), [], []
    emojis = [token for token in tokens if _EMOJI.search(token)]
    if not emojis:
        return None
    emoji = next((e for e in emojis if _plain(e) in set(CHARACTERS)), emojis[0])  # "😢 🤖" is a robot.
    tokens.remove(emoji)
    others = [other for other in emojis if other != emoji]
    for token in tokens:
        if re.fullmatch(r"[0-9]{1,3}[,;.]?", token):
            numbers.append(token.rstrip(",;."))
        elif any(ch.isdigit() for ch in token):
            return None
        else:
            words += fold(token).split()
    if len(numbers) != 3:
        return None
    mood, unseen, denied = _mood(words)
    others = [_plain("".join(_EMOJI.findall(other)))[:4] for other in others]
    if not denied:
        mood = mood or next((FACE_EMOJIS[other] for other in others if other in FACE_EMOJIS), None)
    unseen += [other for other in others if other and other != _plain(emoji) and other not in FACE_EMOJIS]  # "🐱 🐶 50 60 50" has room for one.
    if emoji in CAT_FACES:
        emoji, mood = "🐱", mood or (None if denied else CAT_FACES[emoji])
    pose, unable = _pose(emoji, words)
    unseen += unable
    denied_flip = words[-2:] in [["flip", no] for no in _NOT] or {("flip", "no"), ("flip", "false")} & set(zip(words, words[1:]))
    flip = not denied_flip and any(word == "flip" and before not in _NOT for before, word in zip(["", *words], words))
    return " ".join(filter(None, (emoji, *numbers, "flip" if flip else None, mood, pose))), unseen


def _plain(emoji):
    return re.sub("[\ufe0f\U0001f3fb-\U0001f3ff]", "", emoji)


def tidy(part):
    """However the model wrote it, a part as "emoji x y size[ flip][ mood][ pose]": "🤖 sad 50 60 50", "🤖 50 60 50 Álmos, flip". Words that mean nothing here
    are left out. What has no three numbers stays as it is, for the validation to refuse."""
    read = _read(part)
    return read[0] if read else part


def undrawn(ops):
    """The feelings and poses in the model's own parts that the picture does not show: "🤖 50 60 50 proud", "🐱 50 60 50 kick"."""
    if not isinstance(ops, list):
        return []
    drawings = [op for op in ops if isinstance(op, dict) and op.get("op") == "draw" and isinstance(op.get("parts"), list)]
    reads = [read for op in drawings for read in map(_read, op["parts"]) if read]
    kicks = sum(part.endswith(" kick") for part, _ in reads) - sum(str(part).endswith(" kick") for op in map(_drawn, drawings) for part in op["parts"])
    return list(dict.fromkeys([word for _, unseen in reads for word in unseen] + ["a second kick"] * (kicks > 0)))[:5]  # Two kickers and one ball: one stands.


def _drawn(op):
    parts, back = [tidy(part) for part in op["parts"]], op.get("back")
    if not (parts and isinstance(back, str) and _valid(parts)):
        return dict(op, parts=parts)
    parts = arranged(poses.tucked(parts, set(CHARACTERS), back), back)
    return dict(op, parts=parts, back=poses.backdrop(back, parts))


def _valid(parts):
    from .validation import PART
    return all(isinstance(part, str) and PART.fullmatch(part) for part in parts)


def tidied(ops):
    """The same operations with tidy parts, sleepers in their beds and the ball at the foot. Anything unexpected is left to the validation."""
    if not isinstance(ops, list):
        return ops
    return [_drawn(op) if isinstance(op, dict) and op.get("op") == "draw" and isinstance(op.get("parts"), list)
            else op for op in ops]


def arranged(parts, back):
    """Valid parts with the bed, the ball and the rain in the right place."""
    return poses.arrange(parts, set(CHARACTERS), back)


def faceless(ops):
    """The emojis that got a mood but have no face of ours to show it. For valid, tidy operations."""
    found = []
    for part in (part for op in ops if op["op"] == "draw" for part in op["parts"]):
        emoji, *words = part.split(" ")
        if set(words) & set(MOODS) and not drawable(emoji) and emoji not in found:
            found.append(emoji)
    return found
