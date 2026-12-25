"""What our figures do besides looking happy or sad: lie in a bed, kick a ball, and the poses of figures.py. And rain on a backdrop, which hides its sun.

Like the moods, every pose is a finished picture made from art/: part-bear-sleepy-bed, part-child-kick, story-meadow-rain. These two poses bring their
thing with them. The model puts beds and balls anywhere, so arrange() lays a sleeper into the bed and the ball in front of the foot."""
import re

from . import figures

# Character -> middle x and y of the chin, and how much larger than drawn it lies in the bed.
SLEEPERS = {
    "robot": (200, 332, .95), "child": (400, 240, 1.45), "girl": (400, 240, 1.45), "princess": (400, 240, 1.35), "man": (400, 240, 1.45), "woman": (400, 240, 1.35), "teddy": (567, 328, 1), "bear": (572, 327, 1),
    "cat": (572, 324, 1), "dog": (572, 329, 1), "fox": (572, 323, .95), "rabbit": (572, 326, .82), "dragon": (572, 329, .9), "dinosaur": (572, 337, .85),
    "unicorn": (572, 329, .82), "snowman": (572, 262, 1.05),
}
# Character -> the turn of its group "leg", and the place of the ball from the middle, in sizes. The leg on the right swings to the right.
KICKERS = {"child": ("rotate(-52 431 366)", .5, .19), "girl": ("rotate(-52 431 366)", .5, .19), "robot": ("rotate(-42 236 410)", .4, .34)}
KICKING = "👦🧒👧🤖"
POSES = ("bed", "kick", *figures.POSES)
# What the model may write for a pose, without accents.
WORDS = {word: pose for pose, words in {
    "bed": "bed inbed agyban", "kick": "kick kicks kicking focizo focizik", "run": "run runs running fut szalad", "sit": "sit sits sitting ul",
    "wave": "wave waves waving integet", "jump": "jump jumps jumping fly flies flying ugrik repul", "hold": "hold holding hug hugs hugging olel tart"}.items() for word in words.split()}
BED, BALL, SNORE, RAIN = "🛏", "⚽", "💤", ("🌧", "⛈", "🌦")
OTHER_BALLS = ("🏀", "🏐", "🏈", "🏉", "🎾", "⚾", "🥎")
MOST = 16  # parts in a drawing
WET = ("meadow", "sky", "yard", "town", "city", "castle", "mountain", "sea", "lake")  # backdrops with a day sky
SWIMMERS, SEABED = tuple("🦈🐟🐠🐡🐙🦑🐳🐋🐬"), tuple("🦀🦐🦞🐚🪸🪼🫧")
SHOWN = {"yard": ("🏠", "🏡"), "castle": ("🏰",)}  # what a backdrop shows large
INDOORS = ("room", "hall")
BEDTIME = ("night", "room")  # where a sleepy figure goes to bed
NIGHT_SKY = ("🌙", "🌛", "🌜", "🌕", "⭐", "🌟", "✨")
SUNNY = ("meadow", "city", "castle", "sea", "lake", "night")  # with a sun or a moon that can be taken away
TAILED = ("cat", "dog", "fox", "rabbit", "dragon", "dinosaur", "unicorn")  # with a group "tail"


def _p(fill, d):
    return f'<path fill="{fill}" d="{d}"/>'


# Seen from its foot, so that every face stays upright. Drawn on 600x600: behind the sleeper, and in front.
BEHIND = (
    _p("#54331F", "M66 520V196Q66 112 150 92Q300 56 450 92Q534 112 534 196V520Z") + _p("#8A5535", "M66 520V196Q66 112 150 92Q300 56 450 92Q510 106 520 160Q420 104 300 104Q110 104 96 230V520Z")
    + _p("#A9693F", "M112 520V214Q112 150 176 136Q300 112 424 136Q488 150 488 214V520Z")
    + _p("#A9CFDA", "M112 250Q104 196 160 188Q300 170 440 188Q496 196 488 250Q482 310 496 366Q500 396 452 396H148Q100 396 104 366Q118 310 112 250Z")
    + _p("#DFEFF1", "M112 250Q104 196 160 188Q300 170 420 186Q470 196 464 250Q458 310 470 350Q474 376 430 378H140Q104 380 104 366Q118 310 112 250Z"))
BEFORE = (
    _p("#367EB3", "M74 408Q84 372 150 366Q230 352 300 356Q370 352 450 366Q516 372 526 408L548 540H52Z") + _p("#4AA8C7", "M74 408Q84 372 150 366Q230 352 300 356Q370 352 420 360Q470 420 462 540H52Z")
    + _p("#A9DDEB", "M92 440Q100 420 124 420Q108 470 106 526H74Z")
    + "".join(f'<circle cx="{x}" cy="{y}" r="11" fill="#FFC93C"/>' for x, y in ((176, 452), (262, 474), (344, 446), (424, 480), (490, 450)))
    + _p("#C5DDE6", "M70 424Q64 366 150 358Q230 342 300 348Q370 342 450 358Q536 366 530 424Q440 396 300 400Q160 396 70 424Z")
    + _p("#FFFEFA", "M70 412Q70 366 150 358Q230 342 300 348Q370 342 450 358Q520 366 528 404Q440 380 300 384Q160 380 70 412Z")
    + _p("#54331F", "M44 520Q44 502 62 502H538Q556 502 556 520V568Q556 580 544 580H56Q44 580 44 568Z") + _p("#8A5535", "M44 520Q44 502 62 502H538Q550 502 554 512Q540 546 500 552H44Z")
    + _p("#A9693F", "M60 516H420Q400 530 360 530H60Z"))
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="{}">{}</svg>'
OUTER = re.compile(r"^<svg[^>]*>|</svg>\s*$")


EMPTY_BED = SVG.format("22 22 556 562", BEHIND + BEFORE)


def in_bed(name, text):
    """The inner svg cuts the figure off under the blanket: a child is longer than the bed."""
    x, chin, scale = SLEEPERS[name]
    view = " ".join(f"{n / scale:.1f}" for n in (x * scale - 300, chin * scale - 352, 600, 402))
    return SVG.format("22 22 556 562", f'{BEHIND}<svg x="0" y="0" width="600" height="402" viewBox="{view}">{OUTER.sub("", text)}</svg>{BEFORE}')


def sunless(text):
    """The same backdrop without its sun or moon and the glow around it, for a drawing that brings its own or has no room for it there."""
    return re.sub(r'<g id="part-(?:sun|moon)">.*?</g>\s*|<circle [^>]*url\(#(?:glow|dawn|halo)\)[^>]*/>\s*', "", text, flags=re.S)


def rainy(text):
    """The same backdrop without its sun, under a grey sky, with grey clouds, streaks of rain and a little darker."""
    text = sunless(text)
    text = re.sub(r'(<linearGradient id="sky"[^>]*>).*?(?=</linearGradient>)', r'\1<stop stop-color="#7893A3"/><stop offset="1" stop-color="#C3D3D6"/>', text, flags=re.S)
    grey = {"#FFFEFA": "#CBD6DB", "#FFF6E0": "#DDE5E8", "#FFE8CD": "#CBD6DB", "#C5E6EB": "#A3B5BE", "#F6B7B0": "#A3B5BE", "#F2B1AB": "#A3B5BE"}
    text = re.sub(r'<g id="part-cloud.*?</g>', lambda cloud: re.sub("|".join(grey), lambda colour: grey[colour[0]], cloud[0]), text, flags=re.S)
    streaks = "".join(f"M{x + row % 2 * 50 + (x * 7 + row * 31) % 40} {row * 74 + (x * 3 + row * 17) % 50}l-9 30" for row in range(8) for x in range(20, 780, 104))
    return re.sub(r"</svg>\s*$", f'<path fill="#1B2A52" opacity=".1" d="M0 0H800V600H0Z"/><path fill="none" stroke="#DFEFF1" stroke-width="5" stroke-linecap="round" opacity=".4" d="{streaks}"/></svg>', text)


def has_tail(name, pose):
    """Whether the page can wag it: a tail of its own that no blanket hides."""
    return name in TAILED and pose != "bed"


def wet(back, emojis):
    """Whether it rains on this backdrop. A rainbow needs the sun."""
    return back in WET and bool(emojis & set(RAIN)) and "🌈" not in emojis


def able(name):
    """The poses a figure has pictures of."""
    return tuple(pose for pose in POSES if pose == "bed" and name in SLEEPERS or pose == "kick" and name in KICKERS or pose in figures.ABLE.get(name, ()))


def kicking(name, text):
    if text.count('<g id="leg">') != 1:
        raise ValueError(f"{name}: needs one group with the id leg")
    return text.replace('<g id="leg">', f'<g transform="{KICKERS[name][0]}">')


def backdrop(back, parts):
    """The backdrop, or a better one: the meadow when the model draws what the backdrop already shows (a second house in the yard), and underwater
    when a big fish would lie on the beach and nothing in the picture belongs above the water. Parts must be valid."""
    parts = [Thing(part) for part in parts]
    main = max(parts, key=lambda part: part.size)
    if back == "sea" and main.plain in SWIMMERS and main.y > 45 and all(part.plain in SWIMMERS + SEABED for part in parts):
        return "underwater"
    return "meadow" if any(part.plain in SHOWN.get(back, "") for part in parts) else back


def _clamp(value, low, high):
    return round(min(max(value, low), high))


RELATIONS = ("on", "behind", "holds")


def taken_apart(parts):
    """The parts, each with the other part that its relation names. Numbers begin at 1. One that names itself or nothing means nothing."""
    parts = [Thing(part) for part in parts]
    for part in parts:
        if part.words[-2:-1] and part.words[-2] in RELATIONS:
            part.how, number = part.words[-2], int(part.words[-1])
            del part.words[-2:]
            if 1 <= number <= len(parts) and parts[number - 1] is not part:
                part.other = parts[number - 1]
    return parts


def _together(parts):
    """The parts as text again, with the numbers of where the others are now."""
    return [str(part) + (f" {part.how} {parts.index(part.other) + 1}" if part.other in parts else "") for part in parts]


class Thing:
    """One tidy part, "emoji x y size[ flip][ mood][ pose][ relation]", taken apart."""
    how = other = None

    def __init__(self, text):
        self.emoji, x, y, size, *self.words = text.split(" ")
        self.x, self.y, self.size = int(x), int(y), int(size)
        self.plain = self.emoji.replace("\ufe0f", "")

    def __str__(self):
        return " ".join([self.emoji, *map(str, (self.x, self.y, self.size)), *self.words])

    def on(self, other):
        return abs(self.x - other.x) <= other.size * .45 and abs(self.y - other.y) <= other.size * .75

    def covers(self, other):
        """Whether two clouds or a cloud and a sun touch. They are wider than high; x is in percent of the width, y of the height."""
        both = (self.size + other.size) / 2
        return abs(self.x - other.x) / .75 < both * .85 and abs(self.y - other.y) < both * .6


def tucked(parts, characters, back):
    """A sleepy figure at night or in a room lies in a bed, unless something in the picture may be where it sleeps or what it does (a tree, a tent, a book).
    Not for tales, which say themselves where somebody sleeps. Parts must be valid and tidy."""
    parts = taken_apart(parts)
    if back in BEDTIME and all(_base(part) in characters or part.plain in (SNORE, *NIGHT_SKY) for part in parts):
        for part in parts:
            if "sleepy" in part.words and not set(POSES) & set(part.words):
                part.words.append("bed")
    return _together(parts)


def arrange(parts, characters, back):
    """The same parts with every sleeper in the bed it was put on, the ball in front of the foot that kicks it, and the rain in the sky.
    Parts must be valid and tidy."""
    parts = taken_apart(parts)
    _beds(parts, characters)
    _balls(parts)
    if back not in INDOORS:
        parts = _rain(parts, back)
    return _together(parts)


def _rain(parts, back):
    """Rain clouds go high up and behind everything, so that no drop falls in front of a house."""
    clouds = [part for part in parts if part.plain in RAIN]
    others = [part for part in parts if part not in clouds]
    if not clouds:
        return parts
    row = {part.plain for part in others if abs(part.y - clouds[0].y) <= 10 and not part.covers(clouds[0])}
    if row & {"☀", "🌞"} and row & {"☁", "⛅", "🌤", "🌥"}:
        return parts  # Signs of the weather side by side.
    for cloud in clouds:
        cloud.y = max(min(cloud.y, 22), round(cloud.size * .42))  # A large one stays inside the picture.
    for sun in others:
        if back == "meadow" and sun.plain in ("☀", "🌞") and sun.size <= 45 and sun.x < 50 and sun.y < 45:  # On the tree. The sky is free beside it.
            sun.x, sun.y = max((52, 84), key=lambda x: min(abs(x - cloud.x) for cloud in clouds)), max(16, sun.size // 2)
    return clouds + [part for part in others if part.plain != "☁" or not any(part.covers(cloud) for cloud in clouds)]


def _side_by_side(row):
    """Beds that would cover each other, or stand empty beside a sleeper, stand in a row, all as large as fits."""
    row = sorted(row, key=lambda part: part.x)
    empty = any(part.plain == BED for part in row)
    if _in_row(row) or not empty and all(right.x - left.x >= max(left.size, right.size) * .75 for left, right in zip(row, row[1:])):
        return
    size = min(max(part.size for part in row), 90 // len(row) * 4 // 3)
    low, step = min(97, max(part.y + part.size / 2 for part in row)), size * .78
    half = (step * (len(row) - 1) + size * .75) / 2
    middle = _clamp(sum(part.x for part in row) / len(row), half, 100 - half)
    for index, part in enumerate(row):
        part.x, part.y, part.size = round(middle + (index - (len(row) - 1) / 2) * step), round(low - size / 2), size


def _in_row(row):
    """Whether these beds stand as _side_by_side() puts them: the model repeats the finished picture when it adds something."""
    row = sorted(row, key=lambda part: part.x)
    return len({(part.y, part.size) for part in row}) == 1 and all(abs(right.x - left.x - left.size * .78) <= 1 for left, right in zip(row, row[1:]))


def _nearest(part, beds):
    return min(beds, key=lambda bed: abs(bed.x - part.x) + abs(bed.y - part.y), default=None)


def _beds(parts, characters):
    empty = [part for part in parts if part.plain == BED]
    tired = [part for part in parts if _base(part) in characters and "kick" not in part.words and ("bed" in part.words or "sleepy" in part.words)]
    chosen = [(part, _nearest(part, [bed for bed in empty if part.on(bed)])) for part in tired]
    homeless = [part for part, bed in chosen if not bed and "bed" in part.words]
    for bed in list(empty):
        sleepers = [part for part, its in chosen if its is bed]
        if not sleepers:
            continue
        size = min(90, max(bed.size, *(part.size for part in sleepers)))
        for part in sleepers:
            part.x, part.y, part.size = bed.x, _clamp(bed.y, 0, 97 - size / 2), size
            if "bed" not in part.words:
                part.words.append("bed")
            parts.remove(part)
        at = parts.index(bed)  # What was drawn after the bed stays on top of it.
        parts[at:at + 1] = sleepers
        empty.remove(bed)
        homeless += sleepers[1:]
    sleepers = [part for part in parts if "bed" in part.words]
    if not sleepers:
        return
    if not _in_row(sleepers + empty):
        for part in homeless[:len(empty)]:  # Its picture has a bed of its own: the empty one was meant for it.
            bed = _nearest(part, empty)
            empty.remove(bed)
            parts.remove(bed)
    _side_by_side(sleepers + empty)
    if len(sleepers) == 1 and not empty and sleepers[0].size >= 40:  # The figure is only half as large as its bed. The bed stands on the floor.
        part = sleepers[0]
        low = _clamp(part.y + part.size / 2, 90, 97)
        part.size = max(part.size, 66)
        part.y = low - part.size // 2
    for part in sleepers:  # The bed is larger than the figure was: it goes behind a toy or a second figure on it.
        toys = [other for other in parts if _base(other) in characters and other not in sleepers and other.on(part)]
        at = min(map(parts.index, [part, *toys]))
        parts.remove(part)
        parts.insert(at, part)
    snores = [part for part in parts if part.plain == SNORE]
    for snore, part in zip(snores, sleepers):  # Beside the head, not on the face.
        snore.size = min(snore.size, 20)
        snore.x, snore.y = _clamp(part.x + part.size * .42, 5, 93), _clamp(part.y - part.size * .42, 9, 90)


def _balls(parts):
    """Every ball flies from the foot of the kicker next to it, who turns towards it. Who has no ball stands."""
    kickers = [part for part in parts if "kick" in part.words]
    balls = [part for part in parts if part.plain == BALL] or [part for part in parts if part.plain in OTHER_BALLS]
    if not kickers or not balls and len(parts) >= MOST:
        return
    if not balls:
        balls = [Thing(f"{BALL} {kickers[0].x} 50 20")]
        parts += balls
    for ball in balls[:len(kickers)]:
        part = min(kickers, key=lambda kicker: abs(kicker.x - ball.x))
        kickers.remove(part)
        if ball.x != part.x:
            part.words = ["flip"] * (ball.x < part.x) + [word for word in part.words if word != "flip"]
        ball.size = max(3, round(part.size * .22))
        _, across, down = KICKERS["robot" if _base(part) == "🤖" else "child"]
        side, reach = -1 if "flip" in part.words else 1, part.size * .75 * across
        part.x = _clamp(part.x, 0, 95 - reach) if side > 0 else _clamp(part.x, 5 + reach, 100)
        ball.x, ball.y = _clamp(part.x + side * reach, 0, 100), _clamp(part.y + part.size * down, 0, 100)
    for part in kickers:
        part.words.remove("kick")


def _base(part):
    return re.sub("[\U0001f3fb-\U0001f3ff]", "", part.plain)
