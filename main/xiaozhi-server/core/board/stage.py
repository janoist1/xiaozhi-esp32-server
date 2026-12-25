"""Sets the scene for a drawing: feet on the ground, sizes that fit together, faces in sight, one light, shadows. Pure functions.

The model writes a few short parts and places them roughly. This happens between the stored scene and the page: the scene keeps the model's own numbers,
which it reads back when it adds something, and Board.frame sends the staged form. So a better stage also improves the drawings that were kept.

The page gets, as "stage" of a draw operation: the backdrop, the light, what falls, and the pieces from back to front. All places are in percent."""
import re

from . import figures, parts, poses

# Backdrop -> where the ground begins and ends, seen from its horizon to its lower edge.
GROUND = {"meadow": (47, 95), "forest": (54, 95), "yard": (60, 95), "town": (54, 95), "city": (71, 87), "castle": (60, 95), "hall": (62, 95),
          "mountain": (56, 95), "sea": (62, 95), "lake": (69, 95), "night": (54, 95), "winter": (52, 95), "room": (74, 95), "underwater": (88, 97)}
HORIZON = {"meadow": 45, "yard": 44, "town": 48, "city": 65, "castle": 45, "mountain": 48, "sea": 30, "lake": 45, "night": 47, "winter": 46, "forest": 52}
TAKEN = {"sea": (64, 79), "mountain": (24, 58)}  # what the backdrop shows on its horizon, across
ROAD = {"city": (94, 97)}
WATER = {"sea": (42, 54), "lake": (50, 63)}
INDOORS = ("room", "hall")
DAY = ("castle", "city", "forest", "lake", "meadow", "mountain", "sea", "town", "yard", "winter")
MOONS, DUSK, SNOW = set("🌙🌛🌜🌕🌝🌚🌃🌌"), set("🌇🌆🌅🌄"), set("🌨❄")
# The sun or moon of a backdrop (middle and size), and what else is in its sky: left, top, right, bottom.
SKY = {"meadow": ((69.5, 21.5, 33), ((0, 0, 37, 70), (39, 12, 57, 24), (82, 24, 96, 34))), "lake": ((20.5, 18, 33), ((39, 12, 57, 24), (82, 24, 96, 34))),
       "castle": ((21.5, 25, 18), ((27, 5, 73, 45), (68, 6, 94, 19), (4, 5, 21, 15))), "city": ((15, 16, 24), ((30, 8, 51, 21), (72, 13, 96, 27), (0, 33, 30, 99), (30, 27, 99, 99), (66, 20, 76, 99))),
       "sea": ((32, 16.5, 24), ((53, 9, 76, 36), (4, 6, 22, 18), (76, 6, 96, 20))), "night": ((22, 22.5, 31), ((49, 9, 60, 24),))}
ONLY_LIGHT = DUSK | {"🌃", "🌌"}  # pictures of a whole sky: here they are the light
SEATS = {"house": (.46, .1), "townhouse": (.5, .03), "castle": (.5, .1), "car": (.56, .05), "fireengine": (.62, .16), "bed": (.5, .45)}  # where one sits on it
LOCAL = {("city", "house"): "townhouse", ("town", "house"): "townhouse"}  # no cottage between the towers
SMOKE = {"house": (.18, -.33), "townhouse": (.21, -.42)}  # where a chimney ends, from the middle, in sizes
FLIERS = ("dragon",)  # drawn well above the ground they fly, also without the word
OWN_CASTLE = (27, 5, 73, 45)  # where the castle of its backdrop is: left, top, right, bottom
BASES = {"house": ((.1, .7), (.02, .8), (.06, .825), (.44, .865), (.95, .795), (.97, .765), (.9, .7))}  # seen from a corner: no flat edge that an oval could lie under
LIFT = {"dragon": .42}  # how high a jump goes, in heights of the figure
MOST_ROUNDS = 6


class Spot:
    """One part on its way to its place. x and y are the centre of its square, size its side in percent of the height."""

    def __init__(self, part):
        self.emoji, self.x, self.y, self.size, self.words = part.emoji, part.x, part.y, part.size, part.words
        self.how, self.other, self.host, self.shadow, self.high = None, None, None, None, False
        plain = parts.plain(part.emoji)
        self.kind, self.tall = parts.KINDS.get(plain, "plain"), parts.HEIGHTS.get(plain, 0)
        self.art = parts.picture(part.emoji)
        self.name = self.art.split("-")[0] if self.art else None
        self.flip = "flip" in self.words
        self.pose = next((word for word in self.words if word in poses.POSES), None)
        self.shape()

    def shape(self):
        key = f"{self.name}-{self.pose}" if self.pose else self.name
        self.box = [n / 100 for n in parts.SHAPES.get(key, parts.SHAPES.get(self.name, parts.FONT))]

    def strike(self, pose):
        """Take a pose. The head stays as large as it was, however much room the arms need."""
        if pose in poses.able(self.name):
            self.pose = pose
            self.words = [word for word in self.words if word not in poses.POSES] + [pose]
            self.shape()

    @property
    def foot(self):
        return self.y + self.size * (self.box[3] - .5)

    @foot.setter
    def foot(self, foot):
        self.y = foot - self.size * (self.box[3] - .5)

    @property
    def top(self):
        return self.y + self.size * (self.box[1] - .5)

    @property
    def height(self):
        return self.size * (self.box[3] - self.box[1])

    @property
    def half(self):
        """Half of the width, in percent of the width of the scene."""
        return self.size * .75 * (self.box[2] - self.box[0]) / 2

    def grow(self, factor):
        foot = self.foot
        self.size *= factor
        self.foot = foot

    def head(self):
        """Left, top, right and bottom of the face."""
        wide = self.size * .75 * .24
        return self.x - wide, self.top, self.x + wide, self.top + self.height * (.42 if self.name in parts.TONED else .58)


def _limit(value, low, high):
    return min(max(value, low), max(low, high))


def _stands(spot):
    return spot.kind in ("figure", "stand", "back", "road", "food")


def _scaled_poses(spots):
    for spot in spots:
        if spot.pose in figures.POSES and spot.name:
            spot.size *= figures.zoom(spot.name, spot.pose)


def _hosts(spots, links):
    """What stands on, behind or in the hands of something else: what the model said, or what clearly sits on a roof."""
    for spot, (how, other) in links.items():
        if how == "holds" and "hold" not in poses.able(spot.name):  # Who has no hands for it stands beside it.
            continue
        spot.how, spot.other = how, other
        if how == "holds":
            other.host, other.how = spot, "held"
            spot.strike("hold")
        elif how == "on":
            spot.host = other
    for spot in spots:
        if spot.host or spot.how or spot.kind not in ("figure", "stand", "food") or spot.pose or spot.name in FLIERS:
            continue
        below = [other for other in spots if other is not spot and other.kind in ("back", "road") and other.height > spot.height * .9
                 and abs(other.x - spot.x) <= other.half and other.top - 14 <= spot.foot <= other.top + other.height * .3]
        if below:
            spot.host, spot.how = min(below, key=lambda other: abs(other.top - spot.foot)), "on"
    for spot in spots:  # Two that sit on each other: neither does.
        seen, at = set(), spot
        while at:
            if at in seen:
                spot.host = spot.how = None
                break
            seen.add(at)
            at = at.host


def _on_the_ground(spot, back, crowd):
    far, near = GROUND[back]
    if spot.kind == "far":
        foot = HORIZON.get(back, far) + .5  # on the far shore
        spot.size = min(spot.size, 34, (foot - 3) / (spot.box[3] - spot.box[1]))
        spot.foot = foot
        left, right = TAKEN.get(back, (0, 0))
        if left - spot.half < spot.x < right + spot.half:
            spot.x = min((left - spot.half, right + spot.half), key=lambda x: abs(x - spot.x) + 99 * (not spot.half < x < 100 - spot.half * .6))
    elif spot.kind == "road" and back in ROAD:
        spot.foot = _limit(spot.foot, *ROAD[back])
    elif spot.kind == "back":  # Behind the others, unless it is what the picture is about.
        spot.foot = _limit(spot.foot, far + 1, far + (near - far) * (.32 if crowd else .8))
        spot.shadow = spot.foot
    elif _stands(spot):
        if spot.name in FLIERS and not spot.pose and spot.foot < far - 4:
            spot.strike("jump")
        spot.high = spot.pose == "jump" and (spot.foot < far or spot.name in FLIERS and spot.y < far - 10)
        spot.shadow = _limit(spot.foot, far + (near - far) * .3, near)
        if not spot.high:
            spot.foot = spot.shadow


def _unit(spot, back):
    """How large the thing is drawn for what it is and where it stands. In one picture everybody should have about the same."""
    far, near = GROUND[back]
    depth = .62 + .38 * _limit((spot.foot - far) / (near - far), 0, 1)
    return spot.height / figures.stature(spot.name, spot.pose) / (spot.tall * depth)


def _sizes(spots, back):
    """Clear mistakes only: a house smaller than the dog before it, a mouse like a horse."""
    standing = [spot for spot in spots if _stands(spot) and spot.tall and not spot.host and spot.pose != "bed"]
    leads = [spot for spot in standing if spot.kind == "figure"] or standing
    if not leads or len(standing) < 2:
        return
    units = sorted(_unit(spot, back) for spot in leads)
    middle = units[len(units) // 2] if len(units) % 2 else (units[len(units) // 2 - 1] * units[len(units) // 2]) ** .5
    room = {"figure": (.8, 1.2), "back": (.44, 1), "road": (.62, 1.15), "stand": (.7, 1.5), "food": (.7, 2.2)}
    for spot in standing:
        low, high = room[spot.kind]
        unit = _unit(spot, back) / middle
        change = _limit(unit, low, high) / unit
        spot.grow(change if change <= 1 else max(1, min(change, 85 / spot.height)))
        if spot.kind == "back":  # A roof stays in the picture. Only a tower may touch the edge.
            spot.grow(min(1, (spot.foot - 2) / spot.height))


def _faces_free(spots, back):
    """Who hides a face moves aside. When there is no room for all, everybody gets a little smaller."""
    figures_ = [spot for spot in spots if spot.kind == "figure" and spot.host is None]
    others = [spot for spot in spots if _stands(spot) and spot.host is None and spot.kind != "back"]
    for _ in range(MOST_ROUNDS):
        moved = False
        for _ in range(8):
            hit = False
            for i, one in enumerate(others):
                for two in others[i + 1:]:
                    if one not in figures_ and two not in figures_ or one.how == "behind" and one.other is two or two.how == "behind" and two.other is one:
                        continue
                    front, rear = sorted((one, two), key=lambda spot: spot.foot)[::-1]
                    if rear not in figures_ or front.pose == "bed" or rear.pose == "bed":
                        continue
                    left, top, right, bottom = rear.head()
                    if front.top > bottom - 1 or front.foot < top:
                        continue
                    narrow = front.half * (.62 if front in figures_ else .9)
                    lap = narrow + (right - left) / 2 - abs(front.x - rear.x)
                    if lap > .5:
                        side = 1 if front.x >= rear.x else -1
                        share = .5 if front in figures_ else 1
                        front.x += side * lap * share
                        rear.x -= side * lap * (1 - share)
                        hit = moved = True
            for spot in others:
                edge = min(spot.half, 48) * (.92 if spot.kind == "figure" else .7)
                spot.x = _limit(spot.x, edge, 100 - edge)
            if not hit:
                return
        if not moved:
            return
        for spot in figures_:
            spot.grow(.93)


def _covered(box, spot):
    """How much of a box is behind a spot."""
    left, top, right, bottom = box
    wide = min(right, spot.x + spot.half) - max(left, spot.x - spot.half)
    high = min(bottom, spot.foot) - max(top, spot.top)
    return max(0, wide) * max(0, high) / ((right - left) * (bottom - top))


def _flying(spots, back):
    """What flies above a building leaves it in sight: the building gets lower and smaller, and so does the flyer. The castle of the backdrop cannot
    move, so one of ours takes its place then. Whether it did."""
    flyers = [spot for spot in spots if not spot.host and (spot.high or spot.kind == "fly")]
    replaced = back == "castle" and all(spot.name != "castle" for spot in spots) and any(_covered(OWN_CASTLE, spot) > .2 for spot in flyers)
    if replaced:
        spots.append(Spot(poses.Thing("🏰 50 40 62")))
        spots[-1].foot = 64
    lowest = GROUND[back][0] + (GROUND[back][1] - GROUND[back][0]) * .5
    for big in (spot for spot in spots if spot.kind == "back" and not spot.host):
        for spot in flyers:
            for _ in range(20):
                if _covered((big.x - big.half, big.top, big.x + big.half, big.foot), spot) <= .2:
                    break
                big.foot = max(big.foot, min(big.foot + 1.5, lowest))
                big.grow(.96 if big.height > 32 else 1)
                spot.grow(.95 if spot.height > 26 else 1)
                spot.foot -= max(0, min(4, spot.top - 2))
    return replaced


def _seated(spots):
    for spot in spots:
        host = spot.host
        if not host or host.kind == "table":
            continue
        if spot.how == "held":  # Between the hands, over the chest.
            x, y, size = figures.HANDS["people" if host.name in parts.TONED else "robot" if host.name == "robot" else "animals"]
            spot.size = _limit(spot.size, host.size * size * .6, host.size * size)
            spot.x, spot.y = host.x + (-1 if host.flip else 1) * host.size * .75 * x, host.y + host.size * y
            continue
        across, down = SEATS.get(host.name, (.5, .06))
        left = host.x - host.half
        if host.kind == "back" or host.name == "bed":
            spot.x = left + 2 * host.half * (1 - across if host.flip else across)
        spot.size = _limit(spot.size, 9, max(14, host.size * .42))
        spot.foot = host.top + host.height * down
        if spot.top < 1:  # The head would leave the picture.
            spot.grow(max(.5, (spot.foot - 1) / spot.height))
            spot.foot = max(spot.foot, spot.height + 1)


def _covers(box, x, y, size):
    """Whether a box hides more than an edge of the disc."""
    left, top, right, bottom = box
    away = (max(left - x, 0, x - right) / .75) ** 2 + max(top - y, 0, y - bottom) ** 2  # x is in percent of the width
    return away < (size * .47) ** 2


def _free_sky(spots, back, light):
    """The sun and the moon are seen whole. If something stands before them they move, get smaller, and then the building gives way. Whether the ones of the
    backdrop had to go: they are among the spots then."""
    own, taken = SKY.get(back, (None, ()))
    discs = [spot for spot in spots if spot.name in ("sun", "moon", "crescent") or parts.plain(spot.emoji) in MOONS]
    others = [spot for spot in spots if spot not in discs and spot.kind not in ("sky", "plain")]
    ours = not discs and own and (light == "" or back == "night")
    if ours:
        x, y, size = own
        discs = [Spot(poses.Thing(f"{'🌕' if back == 'night' else '☀'} {x:.0f} {y:.0f} {size}"))]
    moved = False
    for disc in discs:
        def boxes():
            smoke = ((spot.x + (-1 if spot.flip else 1) * SMOKE[spot.name][0] * spot.size * .75, spot.top) for spot in others if spot.name in SMOKE)
            return [(spot.x - spot.half, spot.top, spot.x + spot.half, spot.foot) for spot in others] + [(x - 1, top - 16, x + 6, top) for x, top in smoke]
        x, y, size = disc.x, disc.y, disc.size
        if not any(_covers(box, x, y, size) for box in boxes()):
            continue
        blocking = [spot for spot in others if spot.kind == "back"]
        for room in (1, .92, .92, .92, .92):  # each time a little smaller than before
            for spot in blocking:
                spot.grow(room)
            _seated(spots)
            places = [(abs(at - x) + abs(high - y) + (size - wide) * 1.5, at, high, wide) for wide in (size, size * .8, size * .65) if wide >= 14 or wide == size
                      for at in range(8, 93, 2) for high in range(int(wide / 2) + 3, 32, 3)
                      if wide * .375 < at < 100 - wide * .375 and not any(_covers(box, at, high, wide) for box in (*boxes(), *taken))]
            if places:
                _, disc.x, disc.y, disc.size = min(places)
                moved = True
                break
    if ours and moved:
        spots.extend(discs)
    return bool(ours and moved)


def _breakfast(spots):
    """Food in a room stands on a table, and the family is behind it."""
    food = [spot for spot in spots if spot.kind == "food" and not spot.host]
    family = [spot for spot in spots if spot.kind == "figure" and not spot.host and not spot.pose]
    if not food or not family or any(spot.pose for spot in spots if spot.kind == "figure"):
        return None
    table = Spot(poses.Thing("table 50 50 104"))
    table.art = table.name = "table"
    table.kind = "table"
    table.shape()
    table.foot = 97
    plate = table.top + table.height * .17  # where things stand on it
    family.sort(key=lambda spot: spot.x)
    room = 2 * table.half - 4
    step = room / len(family)
    tallest = max(spot.tall for spot in family)
    size = min(66, step / .75 * 2)
    for index, spot in enumerate(family):
        spot.size = size * (.55 + .45 * spot.tall / tallest) / (spot.box[3] - spot.box[1])
        spot.x = 50 + (index - (len(family) - 1) / 2) * step
        spot.strike("hold")
        spot.y = table.top + spot.size * (.5 - spot.box[1]) - spot.height * .58
    food.sort(key=lambda spot: spot.x)
    step = min(17, 2 * table.half * .86 / len(food))
    for index, spot in enumerate(food):
        spot.size = _limit(spot.size, 11, min(17, step * 1.4))
        spot.x = 50 + (index - (len(food) - 1) / 2) * step
        spot.foot = plate + index % 2 * 2.5
        spot.host, spot.how, spot.shadow = table, "on", spot.foot
    return table


def _light(back, emojis):
    if back in INDOORS or back in ("space", "underwater", "sky"):
        return ""
    if back == "night" or emojis & MOONS:
        return "night"
    if emojis & DUSK:
        return "evening"
    if poses.wet(back, emojis):
        return "rain"
    return "winter" if back == "winter" else ""


def _backdrop(back, light, emojis):
    if light in ("night", "evening") and back in DAY:
        return f"{back}-{light}"
    if poses.wet(back, emojis):
        return back + "-rain"
    return back + "-sunless" if back in poses.SUNNY and emojis & {"☀", "🌞"} else back


def _order(spot):
    """From the back to the front: the sky, the far mountains, the water, then everything by where its feet are."""
    layer = {"sky": 0, "far": 1, "water": 2, "plain": 3, "back": 4, "table": 6, "fly": 7}.get(spot.kind, 5)
    return layer, spot.foot if layer in (4, 5) else 0


def _piece(spot, light):
    piece = {"emoji": spot.emoji, "x": round(spot.x, 1), "y": round(spot.y, 1), "size": round(spot.size, 1)}
    if spot.art:
        words = [word for word in spot.words if word != "flip"] if spot.kind == "figure" else []
        piece["art"] = "-".join([spot.art, *words])
        layers = [layer for layer, there in (("tail", poses.has_tail(spot.name, spot.pose)), ("lids", spot.kind == "figure" and "sleepy" not in words)) if there]
        if layers:
            piece["alive"] = layers
    if spot.flip:
        piece["flip"] = True
    if spot.shadow:
        y = spot.shadow
        wide = {"back": .92, "road": .95}.get(spot.kind, .62 if spot.name in parts.TONED else .78)
        if spot.name in BASES:
            piece["base"] = [[round(spot.x + (-1 if spot.flip else 1) * (x - .5) * spot.size * .75, 1), round(spot.y + (y - .5) * spot.size, 1)] for x, y in BASES[spot.name]]
        piece["shadow"] = [round(spot.x, 1), round(y, 1), round(spot.half * wide * (.7 if spot.pose == "jump" else 1), 1)]
    if spot.kind in ("sky", "fly"):
        piece["high"] = True
    if moves := {"fly": "floats", "water": "floats", "sky": "drifts" if spot.name in ("cloud", "raincloud") else ""}.get(spot.kind):
        piece["moves"] = moves
    if spot.name in SMOKE:
        piece["smoke"] = SMOKE[spot.name]
    return piece


def captioned(op):
    """A text may begin with emojis, which the page shows as a large picture: with the names of the ones that we have pictures of."""
    found = {emoji: parts.picture(emoji) for emoji in re.findall("[\u2190-\u2bff\U0001f000-\U0001faff][\U0001f3fb-\U0001f3ff]?", op["text"][:40])}
    art = {emoji: name for emoji, name in found.items() if name}
    return {**op, "art": art} if art else op


def _chase(spots):
    """Two that run without a word on where to: the first one written runs after the second, not away from it."""
    runners = [spot for spot in spots if spot.pose == "run"]
    if len(runners) == 2 and not any(spot.flip for spot in runners) and runners[0].x < runners[1].x:
        for spot in runners:
            spot.flip = True


def staged(op):
    """A valid operation as the page gets it: a draw operation with its stage, a text with its pictures, anything else as it is."""
    if op["op"] != "draw":
        return captioned(op) if op["op"] == "text" else op
    back, written = op["back"], poses.taken_apart(op["parts"])
    emojis = {parts.plain(part.emoji) for part in written}
    light = _light(back, emojis)
    both = {part: Spot(part) for part in written if parts.plain(part.emoji) not in ONLY_LIGHT or back in INDOORS or len(written) == 1}
    spots = list(both.values())
    for spot in spots:
        if (back, spot.name) in LOCAL:
            spot.art = spot.name = LOCAL[back, spot.name]
            spot.shape()
    links = {both[part]: (part.how, both[part.other]) for part in both if part.other in both}
    _scaled_poses(spots)
    _chase(spots)
    _hosts(spots, links)
    table = _breakfast(spots) if back in INDOORS else None
    if back in GROUND:
        crowd = any(spot.kind in ("figure", "road") and not (spot.host and spot.host.kind == "back") for spot in spots)
        for spot in spots:
            if spot.host is None and not table:
                _on_the_ground(spot, back, crowd)
            if spot.kind == "water" and back in WATER:
                spot.foot = _limit(spot.foot, *WATER[back])
        if not table:
            _sizes(spots, back)
            for spot in spots:  # Another size, the same ground.
                if spot.host is None:
                    _on_the_ground(spot, back, crowd)
            _faces_free(spots, back)
    replaced = back in GROUND and not table and _flying(spots, back)
    for spot in spots:
        if spot.how == "behind" and spot.other:
            if spot.kind == "figure" and abs(spot.x - spot.other.x) < spot.other.half * .5:  # Peeping out at the side.
                spot.x = _limit(spot.other.x + (1 if spot.x >= spot.other.x else -1) * spot.other.half * .8, 5, 95)
            if _stands(spot) and _stands(spot.other) and not spot.other.host:
                spot.foot = min(spot.foot, spot.other.foot - .5)
    _seated(spots)
    bare = back in GROUND and back not in INDOORS and _free_sky(spots, back, light)
    for spot in spots:
        if spot.shadow and not spot.high:  # Whatever moved it: the shadow is where the feet are.
            spot.shadow = spot.foot
        elif spot.name in FLIERS:
            spot.shadow = None
        if spot.pose == "jump" and spot.shadow and not spot.high:
            spot.y -= min(spot.height * LIFT.get(spot.name, .16), max(0, spot.top - 2))
        if spot.kind == "sky" and back in HORIZON and spot.y > HORIZON[back]:
            spot.y = max(spot.size * .4, HORIZON[back] * .5)
        spot.x, spot.y = _limit(spot.x, 0, 100), _limit(spot.y, 0, 100)
    order = sorted((spot for spot in spots if not spot.host), key=_order)
    if table:
        order.append(table)
        table.shadow = 97
    for spot in (s for s in order if s.how == "behind" and s.other in order):
        order = [s for s in order if s is not spot]
        order.insert(order.index(spot.other), spot)
    for spot in sorted((spot for spot in spots if spot.host), key=lambda s: s.foot):  # Directly over what carries it.
        at = order.index(spot.host) + 1 if spot.host in order else len(order)
        while at < len(order) and order[at].host is spot.host:
            at += 1
        order.insert(at, spot)
    pieces = []
    for spot in order:
        pieces.append(_piece(spot, light))
        if spot.how == "held":  # The hands close over it.
            hands = {**{k: v for k, v in _piece(spot.host, light).items() if k not in ("shadow", "alive")}, "over": True}
            pieces.append({**hands, "art": hands["art"] + "-hands"})
    falls = "rain" if poses.wet(back, emojis) or light == "night" and emojis & set(poses.RAIN) else "snow" if back == "winter" or emojis & SNOW and back not in INDOORS else ""
    stage = {"water": back} if back in WATER else {}
    backdrop = back + "-sunless" if bare else _backdrop(back, light, emojis)
    stage |= {"back": backdrop.replace(back, back + "-empty", 1) if replaced else backdrop, "light": light, "falls": falls, "pieces": pieces}
    return {**op, "stage": stage}
