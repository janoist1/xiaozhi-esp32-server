"""Figures that run, sit, wave, jump and hold. Nobody draws a picture per pose: a figure is put together from the groups of its picture in art/ (head, tail,
wings, body...) and from limbs drawn here along its joints. One line in a table is a pose for everybody of the same build, and the face stays the
group "face" of the head, so that every mood works in every pose.

Angles are in degrees from hanging straight down, positive to the right. Who runs or jumps goes to the left, like the emojis."""
import math
import re

POSES = ("run", "sit", "wave", "jump", "hold")
HAND = "M266 309Q239 305 244 317L253 321Q220 331 231 341L246 339Q226 355 246 355Q246 368 264 356Q272 362 285 337Q292 322 280 308Z"
HAND_AT, HAND_ANGLE, FOOT_AT = (274, 324), -53, (362, 450)

# Pose -> lean, (upper arm, forearm) left and right, (thigh, shin, foot) left and right.
PEOPLE_POSES = {
    "stand": (0, (-34, -42), (34, 42), (-3, -2, 0), (3, 2, 0)),
    "run": (-9, (-48, -128), (52, 118), (-66, 6, 14), (20, 82, 62)),
    "wave": (0, (-24, -14), (122, 158), (-3, -2, 0), (3, 2, 0)),
    "jump": (0, (-124, -150), (124, 150), (-58, 24, 26), (58, -24, -26)),
    "hold": (0, (-30, 48), (30, -48), (-3, -2, 0), (3, 2, 0)),
    "sit": (0, (-34, 14), (34, -14), None, None),
}
# How long the bones are, what the figure wears, and its box in each pose: left, top and side of a square.
CHILD = dict(torso=84, leg=104, arm=(56, 50), head=1)
ADULT = dict(torso=112, leg=150, arm=(74, 64), head=.94)
PEOPLE = {
    "child": dict(CHILD, top=("#269F9A", "#1F6B5C", "#68D2BF"), collar="#FFE58A", wears="shorts", lower=("#364D80", "#1B2A52", "#657DB0"), skin="medium"),
    "girl": dict(CHILD, top=("#F4B93C", "#D9892B", "#FFE08A"), collar="#FFF6E0", wears="skirt", lower=("#7C6BC4", "#5B4BA6", "#A99BE3"), skin="medium"),
    "princess": dict(CHILD, top=("#F28BA8", "#C75A86", "#F9C4CF"), collar="#FFE58A", wears="gown", trim="#FFE58A", lower=("#F28BA8", "#C75A86", "#F9C4CF"), skin="light"),
    "man": dict(ADULT, top=("#4FA66A", "#2F7C5A", "#8FCF7E"), collar="#DFF4E9", wears="trousers", lower=("#5B6C78", "#42505C", "#8FA0AA"), skin="medium"),
    "woman": dict(ADULT, top=("#E8604C", "#B83A5B", "#F6A08C"), collar="#FFE0C2", wears="trousers", lower=("#364D80", "#1B2A52", "#657DB0"), skin="medium"),
}
# Where a thing is held: from the middle of the picture to its middle, and its largest size, in sizes of the figure.
HANDS = {"people": (0, .15, .34), "robot": (0, .3, .36), "animals": (0, .3, .36)}
# Base, shade, light, belly, paws.
FUR = {
    "cat": ("#F7B955", "#D98A35", "#FFD98A", "#FFF0C5", "#FFF0C5"), "dog": ("#E3B27A", "#BD8350", "#F6D2A0", "#FFF0D6", "#FFF0D6"),
    "fox": ("#F07F33", "#C8552A", "#FBAA5E", "#FFF3DC", "#54331F"), "bear": ("#9A6240", "#6F4229", "#BC8258", "#D9AC7C", "#D9AC7C"),
    "rabbit": ("#EFE3D3", "#C9B5A5", "#FFFAF0", "#FFFEFA", "#FFFEFA"), "dragon": ("#4FA66A", "#2F7C5A", "#8FCF7E", "#FFE7A8", "#8FCF7E"),
    "dinosaur": ("#6FBF73", "#3F9068", "#A8DE8C", "#FFF0B8", "#A8DE8C"), "unicorn": ("#F4EDF6", "#CDBFDD", "#FFFEFA", "#FFFEFA", "#9A86DB"),
}
METAL = ("#DFEFF1", "#95B5CC", "#FFFEFA")
ABLE = {**dict.fromkeys(PEOPLE, POSES), "robot": POSES, **dict.fromkeys(FUR, ("run", "wave", "jump", "hold"))}


def group(text, name):
    """The markup of <g id="name"> with everything in it, "" if there is none."""
    start = text.find(f'<g id="{name}">')
    if start < 0:
        return ""
    depth = 0
    for tag in re.compile(r"<(/?)g\b").finditer(text, start):
        depth += -1 if tag[1] else 1
        if not depth:
            return text[start:tag.end() + 1]
    raise ValueError(f"group {name} is not closed")


def _step(point, angle, length):
    a = math.radians(angle)
    return point[0] + math.sin(a) * length, point[1] + math.cos(a) * length


def _at(point):
    return f"{point[0]:.1f} {point[1]:.1f}"


def _path(d, fill="none", stroke=None, width=0):
    line = f' stroke="{stroke}" stroke-width="{width:.1f}" stroke-linecap="round" stroke-linejoin="round"' if stroke else ""
    return f'<path fill="{fill}"{line} d="{d}"/>'


def _limb(points, width, base, shade, bend=False):
    """An arm or a leg: a thick round line, its shade to the lower right."""
    def line(dx, dy):
        a, b, c = ((x + dx, y + dy) for x, y in points)
        return f"M{_at(a)}Q{_at(b)} {_at(c)}" if bend else f"M{_at(a)}L{_at(b)} {_at(c)}"
    return _path(line(0, 0), stroke=shade, width=width) + _path(line(-width * .1, -width * .04), stroke=base, width=width * .74)


def _moved(markup, to, at, angle=0, mirror=False, scale=1):
    size = f" scale({-scale if mirror else scale} {scale})" if mirror or scale != 1 else ""
    return f'<g transform="translate({_at(to)}) rotate({angle:.1f}){size} translate({-at[0]} {-at[1]})">{markup}</g>'


def _arm(shoulder, angles, bones, side, skin, top):
    elbow = _step(shoulder, angles[0], bones[0])
    wrist = _step(elbow, angles[1], bones[1])
    base, shade, light, _ = skin
    turn = -side * angles[1] - HAND_ANGLE  # as if it were the left hand
    hand = _moved(_path(HAND, base), wrist, HAND_AT, turn if side < 0 else -turn, side > 0, 1.08)
    a = -angles[0]
    sleeve = (f'<g transform="translate({_at(shoulder)}) rotate({a:.1f})">' + _path("M-20 -10Q0 -30 20 -10L27 42Q0 50 -27 42Z", top[1])
              + _path("M-20 -10Q0 -30 14 -18L12 45Q-10 48 -27 42Z", top[0]) + "</g>")
    return hand + _limb((shoulder, elbow, wrist), 27, base, shade) + sleeve


def _legs(hips, angles, bones, skin, trousers, foot):
    out = []
    for side, hip, (thigh, shin, tip) in zip((-1, 1), hips, angles):
        knee = _step(hip, thigh, bones / 2)
        ankle = _step(knee, shin, bones / 2)
        colours = trousers[:2] if trousers else skin[:2]
        leg = _moved(foot, ankle, FOOT_AT, tip, side > 0 and tip <= 0)
        out.append((shin, leg + _limb((hip, knee, _step(knee, shin, bones / 2 - 6)), 44, *colours) if trousers
                    else _limb((hip, knee, ankle), 34, *colours) + leg))
    return "".join(markup for _, markup in sorted(out, key=lambda item: -abs(item[0])))  # The leg behind first.


def _torso(top, hip, collar):
    return (_path(f"M352 246Q400 262 448 246Q474 252 480 280L464 {hip + 6}Q400 {hip + 18} 336 {hip + 6}L320 280Q326 252 352 246Z", top[0])
            + _path(f"M448 246Q474 252 480 280L464 {hip + 6}Q420 {hip + 15} 372 {hip + 13}Q436 {hip - 6} 440 300Z", top[1])
            + _path(f"M352 246Q326 252 320 280L330 {hip - 36}Q340 280 366 253Z", top[2])
            + _path("M362 243L374 238Q400 262 426 238L438 243Q400 286 362 243Z", collar))


def _skirt(colours, waist, hem, wide, sway, trim=None):
    """A skirt or a gown from the waist to the hem. sway: how far it flies to the right."""
    base, shade, light = colours
    left, right = 400 - wide + sway, 400 + wide + sway
    bottom = f"Q{400 + sway} {hem + 26} {left} {hem}"
    return (_path(f"M346 {waist}H454Q{462 + sway * .4:.0f} {(waist + hem) / 2:.0f} {right} {hem}{bottom}Q{338 + sway * .4:.0f} {(waist + hem) / 2:.0f} 346 {waist}Z", base)
            + _path(f"M430 {waist}H454Q{462 + sway * .4:.0f} {(waist + hem) / 2:.0f} {right} {hem}Q{right - wide * .3:.0f} {hem + 12} {right - wide * .55:.0f} {hem + 13}Z", shade)
            + _path(f"M346 {waist}L364 {waist}Q{360 + sway * .5:.0f} {(waist + hem) / 2:.0f} {left + wide * .38:.0f} {hem + 10}L{left} {hem}Q{338 + sway * .4:.0f} {(waist + hem) / 2:.0f} 346 {waist}Z", light)
            + (_path(f"M{left + 2} {hem - 6}Q{400 + sway} {hem + 20} {right - 2} {hem - 6}", stroke=trim, width=15) if trim else ""))


def _person(name, pose, art, foot, skins):
    who, (lean, left, right, *legs) = PEOPLE[name], PEOPLE_POSES[pose]
    skin, top, lower, hip = skins[who["skin"]], who["top"], who["lower"], 262 + who["torso"]
    trousers = lower if who["wears"] == "trousers" else None
    if trousers:
        foot = foot.replace("#E8604C", "#8A5535").replace("#B83A5B", "#54331F").replace("#4AA8C7", "#FFFEFA")
    hips = (378, hip), (422, hip)
    if pose == "sit":
        low = _crossed(hip, skin, trousers, foot, who)
    else:
        low = _legs(hips, legs, who["leg"], skin, trousers, foot)
    if who["wears"] in ("shorts", "trousers"):
        low += _path(f"M340 {hip - 8}H460L462 {hip + 16}Q400 {hip + 34} 338 {hip + 16}Z", lower[0])
        if who["wears"] == "shorts" and pose != "sit":
            for hip_at, (thigh, *_) in zip(hips, legs):
                low += _limb((hip_at, _step(hip_at, thigh, 12), _step(hip_at, thigh, 32)), 54, *lower[:2])
    elif pose == "sit":
        low += _skirt(lower, hip - 12, hip + 58, 118 if who["wears"] == "gown" else 100, 0, who.get("trim"))
    elif who["wears"] == "skirt":
        low += _skirt(lower, hip - 12, hip + (52 if pose == "jump" else 60), 96 if pose in ("jump", "run") else 88, 26 if pose == "run" else 0)
    else:
        low += _skirt(lower, hip - 12, hip + 116, 112, 40 if pose == "run" else 0, who["trim"])
    arms = "".join(_arm((400 + side * 72, 274), angles, who["arm"], side, skin, top) for side, angles in ((1, right), (-1, left)))
    if pose == "hold":
        arms = f'<g id="hands">{arms}</g>'
    head = group(art, "head")
    if who["head"] != 1:
        head = _moved(head, (400, 240), (400, 240), scale=who["head"])
    upper = group(art, "neck") + _torso(top, hip, who["collar"]) + arms + head
    return f'<g transform="rotate({lean} 400 {hip})">{group(art, "mane")}</g>{low}<g transform="rotate({lean} 400 {hip})">{upper}</g>'


def _crossed(hip, skin, trousers, foot, who):
    """Legs crossed on the floor."""
    colours = (trousers or (who["lower"] if who["wears"] == "shorts" else skin))[:2]
    out = []
    for side in (1, -1):
        a, knee, ankle = (400 + side * 26, hip + 4), (400 + side * 104, hip + 42), (400 - side * 26, hip + 66)
        bare = _limb((a, knee, ankle), 38, *(trousers or skin)[:2])
        thigh = _limb((a, _step(a, side * 60, 30), _step(a, side * 62, 62)), 50, *colours) if who["wears"] == "shorts" else ""
        out.append(_moved(foot, (400 - side * 40, hip + 58), FOOT_AT, side * 12, side < 0) + bare + thigh)
    return "".join(out)


ROBOT_POSES = {  # The robot stands and waves in its picture. Same order as above.
    "run": (-9, (-50, -128), (52, 118), (-62, 10, 12), (24, 78, 60)),
    "wave": (0, (-24, -10), (118, 170), (0, 0, 0), (0, 0, 0)),
    "jump": (0, (-128, -160), (128, 160), (-52, 20, 24), (52, -20, -24)),
    "hold": (0, (-30, 58), (30, -58), (0, 0, 0), (0, 0, 0)),
    "sit": (0, (-34, 12), (34, -12), (-74, -30, 30), (74, 30, -30)),
}


def _robot(pose, art):
    lean, left, right, *legs = ROBOT_POSES[pose]
    base, shade, light = METAL
    low, arms = "", ""
    for side, hip, (thigh, shin, tip) in zip((-1, 1), ((150, 412), (243, 412)), legs):
        knee = _step(hip, thigh, 26)
        ankle = _step(knee, shin, 26)
        boot = _moved(group(art, "foot"), ankle, (141, 446), tip, side > 0 and tip <= 0)
        low += _limb((hip, knee, ankle), 38, "#6E808C", "#5B6C78") + boot
    for side, angles in ((-1, left), (1, right)):
        shoulder = (201 + side * 94, 352)
        elbow = _step(shoulder, angles[0], 44)
        hand = _step(elbow, angles[1], 40)
        thumb = _step(hand, angles[1] - side * 75, 20)
        arms += (_path(f"M{_at(hand)}L{_at(thumb)}", stroke=shade, width=17) + _limb((shoulder, elbow, hand), 38, base, shade, bend=True)
                 + f'<circle cx="{hand[0]:.1f}" cy="{hand[1]:.1f}" r="21" fill="{shade}"/><circle cx="{hand[0] - 3:.1f}" cy="{hand[1] - 2:.1f}" r="17" fill="{base}"/>'
                 + f'<circle cx="{shoulder[0]:.1f}" cy="{shoulder[1]:.1f}" r="25" fill="#E8604C"/><circle cx="{shoulder[0] - 2:.1f}" cy="{shoulder[1] - 3:.1f}" r="20" fill="#F4893B"/>')
    if pose == "hold":
        arms = f'<g id="hands">{arms}</g>'
    upper = group(art, "mane") + group(art, "neck") + group(art, "torso") + arms + group(art, "head")
    return f'{low}<g transform="rotate({lean} 200 412)">{upper}</g>'


def _paw(points, width, base, shade, pad, toes=True):
    """A leg or an arm of an animal with its paw at the end."""
    x, y = points[2]
    before = points[1]
    a = math.degrees(math.atan2(x - before[0], y - before[1]))
    foot = (f'<ellipse cx="0" cy="4" rx="{width * .62:.1f}" ry="{width * .5:.1f}" fill="{pad}"/>'
            + (_path(f"M{-width * .2:.1f} {width * .46:.1f}V{width * .2:.1f}M{width * .2:.1f} {width * .46:.1f}V{width * .2:.1f}", stroke=shade, width=4) if toes else ""))
    return _limb(points, width, base, shade, bend=True) + f'<g transform="translate({x:.1f} {y:.1f}) rotate({-a:.1f})">{foot}</g>'


def _sitting(name, pose, art):
    """Upright, as in the picture, with one or both front paws up."""
    base, shade, _, _, pad = FUR[name]
    still = group(art, "wings") + group(art, "body")
    if pose == "wave":
        arm = _paw(((508, 360), (420, 400), (398, 296)), 44, base, shade, pad)
        return group(art, "tail") + still + group(art, "paw-r") + group(art, "head") + arm
    arms = _paw(((636, 362), (680, 430), (628, 430)), 42, base, shade, pad) + _paw(((508, 362), (464, 430), (516, 430)), 42, base, shade, pad)
    return f'{group(art, "tail")}{still}{group(art, "head")}<g id="hands">{arms}</g>'


# How the tail of the picture moves to the back of the running body.
RUNNING_TAIL = {"rabbit": (190, -110, 0), "dinosaur": (150, -88, -8), "dragon": (170, -122, -10)}


def _running(name, art):
    """On all fours, to the left, with the face to us. The dinosaur runs on two legs."""
    base, shade, light, belly, pad = FUR[name]
    dx, dy, turn = RUNNING_TAIL.get(name, (186, -140, 0))
    tail = f'<g transform="translate({dx} {dy}) rotate({turn} 650 470)">{group(art, "tail")}</g>'
    two = name == "dinosaur"
    body = (_path("M520 300C560 262 700 288 770 282C850 276 892 320 884 372C878 420 822 432 770 424C710 416 680 440 616 440C540 440 494 390 520 300Z", shade)
            + _path("M520 300C560 262 700 288 770 282C846 276 884 312 876 356C850 398 800 394 760 392C700 390 660 412 610 416C540 416 498 380 520 300Z", base)
            + _path("M690 296C740 288 800 280 846 306C860 316 850 328 832 322C790 306 740 312 700 316C676 316 672 300 690 296Z", light)
            + _path("M536 392C580 430 660 420 720 414C680 440 650 440 616 440C580 440 550 424 536 392Z", belly))
    if two:
        far = _paw(((800, 380), (838, 450), (918, 462)), 56, shade, shade, light)
        near = _paw(((716, 380), (650, 432), (640, 502)), 62, base, shade, light)
        arms = _paw(((556, 380), (520, 420), (486, 408)), 30, base, shade, light, False) + _paw(((600, 392), (576, 440), (540, 436)), 30, base, shade, light, False)
        return tail, far + body + near + arms, group(art, "head")
    far = _paw(((566, 380), (510, 418), (446, 414)), 44, shade, shade, pad) + _paw(((836, 370), (880, 430), (948, 420)), 48, shade, shade, pad)
    near = _paw(((612, 392), (566, 456), (498, 470)), 48, base, shade, pad) + _paw(((790, 384), (820, 460), (890, 482)), 52, base, shade, pad)
    wings = ""
    if name == "dragon":
        wing = group(art, "wings")
        wing = wing[wing.index('<g transform='):-4]  # the right one
        far, wings = _moved(wing, (690, 300), (644, 350), -46, scale=1.1) + far, _moved(wing, (740, 306), (644, 350), -20, scale=1.25)
    return tail, far + body + near + wings, group(art, "head")


# Side of the square of the plain picture.
SIDES = {"child": 456.6, "girl": 451.4, "princess": 507.5, "man": 580, "woman": 580, "robot": 433.7, "cat": 475.3, "dog": 437.8, "dragon": 520, "dinosaur": 489.8,
         "bear": 456.6, "unicorn": 562.6, "fox": 489.8, "rabbit": 602.2}
# Box of every build and pose: left, top, side. The scale stays the one of the plain picture, so that nobody shrinks by lifting an arm.
VIEWS = {
    "child": {"run": (120, 30, 520), "sit": (160, 26, 480), "wave": (165, 12, 510), "jump": (130, -10, 540), "hold": (165, 12, 510)},
    "adult": {"stand": (110, 26, 580), "run": (80, 0, 660), "sit": (140, 20, 520), "wave": (110, 26, 580), "jump": (90, -30, 640), "hold": (110, 26, 580)},
    "robot": {"run": (-60, 40, 520), "sit": (-40, 40, 480), "wave": (-30, 50, 460), "jump": (-50, 20, 500), "hold": (-30, 50, 460)},
    "animal": {"run": (366, -82, 626), "jump": (358, -96, 660)},
}


def view(name, pose, art=""):
    if name in FUR and pose in ("wave", "hold"):  # as large as the picture
        left, top, side, _ = map(float, re.search('viewBox="([^"]*)"', art)[1].split())
        return left, top, side
    build = "robot" if name == "robot" else "animal" if name in FUR else "adult" if PEOPLE[name]["head"] != 1 else "child"
    return VIEWS[build][pose]


def zoom(name, pose):
    """How much larger the square of a pose is than the one of the plain picture."""
    return view(name, pose)[2] / SIDES[name] if name in PEOPLE or name == "robot" or pose in ("run", "jump") else 1


def stature(name, pose):
    """The height in a pose, with the plain picture as 1: who sits is not a small person."""
    if pose not in POSES or pose in ("wave", "hold"):
        return 1
    return {"sit": .84, "run": .9, "jump": .86}[pose] if name in PEOPLE or name == "robot" else .82


def drawn(name, pose, art, foot, skins):
    """The markup of a figure in a pose. art: its picture with the face it has now, foot: the shoe of the people."""
    if name == "robot":
        return _robot(pose, art)
    if name in PEOPLE:
        return _person(name, pose, art, foot, skins)
    if pose in ("wave", "hold"):
        return _sitting(name, pose, art)
    tail, body, head = _running(name, art)
    if pose == "jump":
        leap = '<g transform="rotate(12 700 360)">'  # The head stays upright.
        x, y = 572, 330
        a = math.radians(12)
        to = 700 + (x - 700) * math.cos(a) - (y - 360) * math.sin(a), 360 + (x - 700) * math.sin(a) + (y - 360) * math.cos(a)
        return f"{leap}{tail}{body}</g>" + _moved(head, to, (x, y))
    return tail + body + head
