"""Board v1. The only model-controlled content that can reach a viewer."""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .faces import MOODS
from .poses import POSES, RELATIONS

# Reviewed local pictures (see art/README.md). story-* are also backdrops, part-* and set-* replace single emojis in the viewer.
ART = {path.stem: path for path in sorted((Path(__file__).parent / "art").glob("*.svg"))}
BACKS = frozenset(name.partition("-")[2] for name in ART if name.startswith("story-"))
# Part numbers are one-based, in drawing order. No remote or inline assets. Pictures have no parts to highlight.
ASSETS = {"svg": {"pizza4": 4, "halves": 2, "tenframe": 10, "line10": 11},
          "image": {name: 0 for name in ART if not name.startswith(("part-", "set-"))}}
FIELDS = {
    "clear": "",
    "text": "id text",
    "markdown": "id text",
    "math": "id tex alt",
    "shape": "id kind x y w h tone alt",
    "svg": "id asset alt",
    "diagram": "id nodes edges alt",
    "image": "id asset alt",
    "quiz": "id question choices",
    "grid": "id columns cells marked",
    "draw": "id back parts alt",
    "countdown": "id ends total",
    "chess": "id n fen pos last check side legal note",  # Only from the server (core/kids/chess_board.py): board_show refuses it.
    "tiles": "id view title bag page pages items",  # Only from the server (core/board/bag_view.py), too.
    "highlight": "target part",
}
ALONE = ("chess", "tiles")  # from the server only, with nothing else on the board
OPTIONAL = {"grid": "headers", "chess": "arrows", "tiles": "round"}  # A page loaded before an update of the server ignores these, so the rest must make sense without them.
# "emoji x y size[ flip][ mood][ pose][ relation]". Strict, because it reaches the viewers: faces.tidy brings what the model wrote into this form first and drops
# unknown words. Only symbol blocks: no letters or digits can pass as a picture. The page draws a mood or pose on a part without it plain.
PART = re.compile(r"(?![\u200d\ufe0f])[\u200d\ufe0f\u2190-\u2bff\U0001f000-\U0001faff]{1,12}"
                  r"( (?:\d|[1-9]\d|100)){2} (?:[3-9]|[1-9]\d|1[01]\d|120)(?: flip)?(?: (?:" + "|".join(MOODS) + "))?(?: (?:" + "|".join(POSES) + "))?(?: (?:" + "|".join(RELATIONS) + r") [1-9]\d?)?", re.A)
UNSAFE = re.compile(
    r"[\x00-\x1f\x7f-\x9f]|<\s*[/!?a-z]|://|//\S|\b(?:www\.|(?:data|javascript|mailto|file|https?|ftp):)"
    r"|\[[^\]]*\]\(", re.I
)
MATH = re.compile(r"\\(?:times|div|cdot|frac)(?![A-Za-z])|[0-9A-Za-z+\-*/=×÷·()[\] ^.,{}]")

FEN = re.compile(r"[pnbrqkPNBRQK1-8]{1,8}(?:/[pnbrqkPNBRQK1-8]{1,8}){7} [wb] (?:-|[KQkq]{1,4}) (?:-|[a-h][36]) \d{1,4} \d{1,4}", re.A)
UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?", re.A)
POSITION = re.compile(r"[0-9a-f]{12}", re.A)  # the mark of a picture, which a tap sends back
PICTURE = re.compile(r"[0-9a-f]{32}", re.A)  # the key of a picture that only the server can resolve, for one board
HALF_MOVES = 600  # the most that the chess service takes

MERGED = 32  # operations in one frame: the server joins the batches of a reply that wait for its first sound


class Invalid(ValueError):
    pass


def require(condition, rule):
    if not condition:
        raise Invalid(rule)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "object: duplicate field")
    return obj


def _depth(value, level=1):
    if isinstance(value, (dict, list)):
        require(level <= 6, "batch: depth exceeds 6")
        for item in value.values() if isinstance(value, dict) else value:
            _depth(item, level + 1)


def encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, TypeError, RecursionError):
        raise Invalid("batch: expected finite UTF-8 JSON") from None


def wire(frame):
    _depth(frame)
    data = encode(frame)
    require(len(data) <= 8192, "batch: exceeds 8 KiB")
    return data


def fields(obj, names, name, optional=""):
    require(isinstance(obj, dict) and obj.keys() - set(optional.split()) == set(names.split()), f"{name}: require exactly {names}")


def identifier(value, name):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value),
            f"{name}: use 1-32 letters, digits, _ or -")


def plain(value, name, limit):
    require(isinstance(value, str) and 1 <= len(value) <= limit, f"{name}: require 1-{limit} characters")
    # LF is the sole line-break marker in markdown.
    content = value.replace("\n", "") if name == "markdown" else value
    require(not UNSAFE.search(content), f"{name}: no controls, markup or URLs")


def math(tex):
    require(isinstance(tex, str) and 1 <= len(tex) <= 120 and tex.strip(), "tex: require 1-120 characters")
    tokens = MATH.findall(tex)
    rule = "tex: use arithmetic and grouped fractions only"
    require("".join(tokens) == tex and "//" not in tex and not UNSAFE.search(tex), rule)

    # Braces are legal only as the two arguments of a fraction or a grouped exponent.
    def group(i, nested=False):
        start = i
        while i < len(tokens) and tokens[i] != "}":
            token = tokens[i]
            require(token != "{", rule)
            i += 1
            if token == r"\frac" or (token == "^" and i < len(tokens) and tokens[i] == "{"):
                for _ in range(2 if token == r"\frac" else 1):
                    while i < len(tokens) and tokens[i] == " ":
                        i += 1
                    require(i < len(tokens) and tokens[i] == "{", rule)
                    i = group(i + 1, True)
        if nested:
            require(i < len(tokens) and "".join(tokens[start:i]).strip(), rule)
            return i + 1
        require(i == len(tokens), rule)

    group(0)


def diagram(op):
    nodes, edges = op["nodes"], op["edges"]
    require(isinstance(nodes, list) and 1 <= len(nodes) <= 8, "nodes: require 1-8 nodes")
    require(isinstance(edges, list) and len(edges) <= 12, "edges: maximum 12")
    ids = set()
    for node in nodes:
        fields(node, "id label", "node")
        identifier(node["id"], "node.id")
        require(node["id"] not in ids, "node.id: duplicate")
        ids.add(node["id"])
        plain(node["label"], "label", 40)
    for edge in edges:
        fields(edge, "from to", "edge")
        for key in ("from", "to"):
            identifier(edge[key], key)
            require(edge[key] in ids, f"edge.{key}: unknown node")


def chess(op):
    legal, uci = op["legal"], lambda move: isinstance(move, str) and bool(UCI.fullmatch(move))
    require(type(op["n"]) is int and 0 <= op["n"] <= HALF_MOVES, f"n: integer, 0-{HALF_MOVES}")
    require(isinstance(op["fen"], str) and bool(FEN.fullmatch(op["fen"])), "fen: a position")
    require(isinstance(op["pos"], str) and bool(POSITION.fullmatch(op["pos"])), "pos: 12 hexadecimal digits")
    require(op["last"] is None or uci(op["last"]), "last: a move or null")
    require(type(op["check"]) is bool and op["side"] in ("w", "b"), "check, side: true or false, w or b")
    require(legal is None or isinstance(legal, list) and len(legal) <= 256 and all(map(uci, legal)), "legal: moves or null")
    arrows = op.get("arrows", [])
    require(isinstance(arrows, list) and len(arrows) <= 32 and all(uci(a) and len(a) == 4 for a in arrows), "arrows: at most 32, from and to")
    if op["note"] != "":
        plain(op["note"], "note", 200)


def tiles(op):
    require(op["view"] in ("topics", "gallery", "bag", "bags"), "view: topics, gallery, bag or bags")
    plain(op["title"], "title", 60)
    if op["bag"] != "":
        plain(op["bag"], "bag", 80)
    require(all(type(op[key]) is int for key in ("page", "pages")) and 1 <= op["page"] <= op["pages"] <= 999, "page, pages: 1-999")
    require(type(op.get("round", False)) is bool, "round: true or false")
    items = op["items"]
    require(isinstance(items, list) and 1 <= len(items) <= 9, "items: require 1-9 tiles")
    for number, item in enumerate(items, 1):
        fields(item, "n name pic state", "item")
        require(type(item["n"]) is int and item["n"] == number, "n: 1, 2, 3 in order")
        plain(item["name"], "name", 80)
        require(item["pic"] == "" or isinstance(item["pic"], str) and bool(PICTURE.fullmatch(item["pic"])), "pic: a key or nothing")
        require(item["state"] in ("", "on", "playing", "busy"), "state: on, playing, busy or nothing")


def validate_item(op, kind):
    if "alt" in op:
        plain(op["alt"], "alt", 180)
    if kind in ASSETS:
        identifier(op["asset"], "asset")
        require(op["asset"] in ASSETS[kind], f"asset: unknown {kind} ID")
    elif kind in ("text", "markdown"):
        value = op["text"]
        plain(value, kind, 160 if kind == "text" else 600)
        if kind == "markdown":
            spans = value.split("**")
            require(len(spans) % 2 == 1 and all(spans[1::2]) and all("*" not in s for s in spans),
                    "markdown: use balanced **bold** only")
    elif kind == "math":
        math(op["tex"])
    elif kind == "shape":
        require(op["kind"] in ("rect", "ellipse"), "kind: rect or ellipse")
        require(op["tone"] in ("mint", "amber", "ink"), "tone: mint, amber or ink")
        for pos, size in (("x", "w"), ("y", "h")):
            p, s = op[pos], op[size]
            require(type(p) is int and type(s) is int and p >= 0 and s > 0 and p+s <= 1000,
                    f"{pos},{size}: integers, positive size, inside 0-1000")
    elif kind == "diagram":
        diagram(op)
    elif kind == "draw":
        require(isinstance(op["back"], str) and op["back"] in BACKS, "back: unknown backdrop")
        parts = op["parts"]
        require(isinstance(parts, list) and 1 <= len(parts) <= 16, "parts: require 1-16 strings")
        require(all(isinstance(part, str) and PART.fullmatch(part) for part in parts),
                'parts: use "emoji x y size", with a feeling "🤖 50 60 50 sad": integers, x and y 0-100, size 3-120')
    elif kind == "grid":
        cells, marked = op["cells"], op["marked"]
        require(type(op["columns"]) is int and 2 <= op["columns"] <= 4, "columns: require 2-4")
        require(isinstance(cells, list) and 1 <= len(cells) <= 16, "cells: require 1-16 strings")
        for cell in cells:
            plain(cell, "cell", 12)
        require(isinstance(marked, list) and len(marked) <= len(cells)
                and all(type(i) is int and 0 <= i < len(cells) for i in marked), "marked: indexes of cells")
        require(type(op.get("headers", False)) is bool, "headers: true or false")
    elif kind == "countdown":
        require(type(op["ends"]) is int and 0 < op["ends"] <= 2**42, "ends: Unix time in milliseconds")
        require(type(op["total"]) is int and 1 <= op["total"] <= 3600, "total: 1-3600 seconds")
    elif kind == "chess":
        chess(op)
    elif kind == "tiles":
        tiles(op)
    elif kind == "quiz":
        plain(op["question"], "question", 180)
        choices = op["choices"]
        require(isinstance(choices, list) and len(choices) == 3, "choices: require 3 strings")
        for choice in choices:
            plain(choice, "choice", 48)
        require(len(set(choices)) == 3, "choices: must be distinct")


@dataclass
class Scene:
    items: dict = field(default_factory=dict)
    highlights: dict = field(default_factory=dict)

    def ops(self):
        return [*self.items.values(), *self.highlights.values()]

    def apply(self, ops, limit=MERGED):
        """Copy on write. Stored operations come from a private decoded frame."""
        require(isinstance(ops, list) and 1 <= len(ops) <= limit, f"ops: require 1-{limit} operations")
        scene = Scene(self.items.copy(), self.highlights.copy())
        for index, op in enumerate(ops):
            kind = op.get("op") if isinstance(op, dict) else None
            require(isinstance(kind, str) and kind in FIELDS, "op: unknown operation")
            fields(op, ("op " + FIELDS[kind]).strip(), kind, OPTIONAL.get(kind, ""))
            if kind == "clear":
                require(index == 0, "clear: must be first")
                scene = Scene()
            elif kind == "highlight":
                key, part = op["target"], op["part"]
                identifier(key, "target")
                item = scene.items.get(key)
                require(item and item["op"] in ASSETS, "target: require existing svg or image")
                count = ASSETS[item["op"]][item["asset"]]
                require(type(part) is int and 1 <= part <= count, f"part: require integer 1-{count}")
                scene.highlights[key] = op
            else:
                key = op["id"]
                identifier(key, "id")
                old = scene.items.get(key)
                require(not old or old["op"] == kind, "id: cannot change type")
                validate_item(op, kind)
                scene.items[key] = op
                if old and old.get("asset") != op.get("asset"):
                    scene.highlights.pop(key, None)
                require(len(scene.items) <= 32, "scene: maximum 32 items")
        require(len(scene.items) == 1 or all(item["op"] not in ALONE for item in scene.items.values()), "chess, tiles: stand alone")
        require(len(encode(scene.ops())) <= 65536, "scene: exceeds 64 KiB")
        return scene


def arguments(raw):
    """Check before a generic JSON decoder can collapse duplicate fields."""
    try:
        args = json.loads(raw, object_pairs_hook=unique_object) if isinstance(raw, str) else raw
    except Invalid:
        raise
    except (ValueError, RecursionError):
        raise Invalid("arguments: expected JSON object") from None
    fields(args, "ops", "arguments")
    _depth(args)
    return args
