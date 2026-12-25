"""One board hub on the server event loop. Publishing never touches a socket."""
import asyncio
import json
import secrets
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import count

from core.households import normalize
from . import stage
from .validation import ALONE, ASSETS, FIELDS, Invalid, Scene, arguments, encode, require, unique_object, wire

call_id = ContextVar("board_call_id", default=None)

UINT32 = 2**32 - 1
PICTURES = ASSETS["image"]
# Backdrop -> what it already shows, so that the model does not draw it twice.
SCENERY = {
    "sky": "clouds", "meadow": "sun, clouds, tree, path", "forest": "", "yard": "cottage, well, fence", "town": "houses, clock tower", "city": "skyline, pavement, road",
    "castle": "sun, castle, road", "hall": "throne", "mountain": "peaks, cave", "sea": "sun, beach, sailboat", "lake": "sun, reeds", "underwater": "for sea animals",
    "night": "moon, stars, hills", "winter": "snow, pines", "room": "window, rug", "space": "stars",
}
# One wording for the tool description and the story rule. Short coordinates keep a picture near a hundred tokens.
DRAWING = (
    "Draw only what is named (if nothing is, choose freely), often a single part: no unnamed person, animal or fire, so a school without children. "
    'Each part is "emoji x y size": centre in percent from the upper left, size in percent of the height (main thing 40-70, others 15-35), '
    'whole numbers; add " flip" to mirror. '
    '🤖👦👧👸👨👩🧸🐱🐶🦊🐻🐰🐲🦖🦄⛄ smile a little; for a feeling add one word: happy, sad (in tears), surprised, angry or sleepy (eyes closed; 💤 if asleep), '
    'never a face emoji or 💧. Then a pose: run, sit, wave, jump, bed (add no 🛏), kick (👦👧🤖, the ⚽): "👦 40 65 50 happy kick". '
    'Who moves has its pose; in a chase both run, the chaser first: "🐶 30 70 40 happy run", "🐱 72 70 28 surprised run". '
    'Then maybe "on 2", "behind 2" or "holds 2" (part 2). '
    "🌧 hides the sun (add ☀️ for both), 🌙 makes night, 🌇 evening. Claim nothing the picture does not show. "
    "back is one of " + ", ".join(f"{name} ({shows})" if shows else name for name, shows in SCENERY.items())
    + "; do not add again what it shows."
)
KEEP = "board_keep"
BAGS = "bag_board"  # Only where the chooser of the LED bags is configured, see bag_show.py. Offered with a closed board, too: it asks for it.
TOOLS = ("board_show", KEEP, BAGS)  # The others are offered together, only while somebody has the board open.
UNSCOPED = ("legacy", "", "")
FRAMES = 120  # of a session
RENEW = FRAMES // 2  # From here on a game or the chooser of the bags begins a new session, so that the rest stays for the conversation.
SHORT_HIDE = 3  # s a page may be out of sight and still count as open


def assignment(scope):
    # The pinned owner's scope key stays "legacy" across household moves.
    if scope is None or scope._setup is None:
        return UNSCOPED
    return scope.key, scope.household, scope.profile


def _continues(old, parts):
    """The same drawing with something added, moved or taken away: most of its pictures are still there."""
    if not old or old["op"] != "draw" or not isinstance(parts, list):
        return False
    before, now = {part.split(" ")[0] for part in old["parts"]}, {part.split(" ")[0] for part in parts if isinstance(part, str)}
    return 2 * len(before & now) > len(before)


class Rate(deque):
    """At most so many in any second and in any minute."""

    def __init__(self, second, minute):
        super().__init__()
        self.second, self.minute = second, minute

    def allow(self):
        now = time.monotonic()
        while self and self[0] <= now - 60:
            self.popleft()
        if len(self) >= self.minute or len(self) >= self.second and now - self[-self.second] < 1:
            return False
        self.append(now)
        return True


class Viewer:
    def __init__(self, generation):
        self.generation = generation
        self.queue = asyncio.Queue(maxsize=8)
        self.closed = asyncio.Event()
        self.ack = 0
        self.close_code = 1000
        self.credit = 2
        self.last_resume = time.monotonic()
        self.taps, self.tapped = Rate(2, 60), 0  # A page that sends more is out of order, and its socket is closed.
        self.sent = ""  # the last frame that went to this page
        self.opened, self.told = time.monotonic(), False  # told: whether the page has ever said if it can be seen
        self.hidden_from = None  # when it stops counting as visible. A page that never says anything about it is visible.
        self.looks = Rate(4, 60)

    def allow_resume(self):
        now = time.monotonic()
        self.credit = min(2, self.credit + now - self.last_resume)
        self.last_resume = now
        if self.credit < 1:
            return False
        self.credit -= 1
        return True

    @property
    def visible(self):
        since = self.hidden_from  # Once: a worker asks while the loop may change it.
        return since is None or time.monotonic() < since

    def in_sight(self, yes):
        """The page came into sight or went out of it. False: it says so too often, and its socket is closed."""
        if not self.looks.allow():
            return False
        now = time.monotonic()
        if yes:
            self.hidden_from = None
        elif self.hidden_from is None:  # A page that was opened or has reconnected out of sight was never seen.
            self.hidden_from = now + SHORT_HIDE if self.told or now - self.opened >= SHORT_HIDE else now
        self.told = True
        return True

    def allow_tap(self):
        if not self.taps.allow():
            return False
        self.tapped += 1
        return True

    def discard(self):
        while not self.queue.empty():
            self.queue.get_nowait()


@dataclass
class Reply:
    """The IDs one reply of the model put on the board."""
    turn: int | None
    own: frozenset = frozenset()
    added: frozenset = frozenset()  # of these the older drawings it only continued
    drawn: frozenset = frozenset()
    next: tuple = (frozenset(),) * 3


class Board:
    _generations = count(1)

    def __init__(self, binding=UNSCOPED):
        self.binding = binding
        self.generation = next(self._generations)
        self.revoked = False
        self.viewers = set()
        self.resumes = deque()
        # Shared by all sockets like the resumes, and kept by reset() and renew(): moves that are tried, and frames sent again after a refused tap.
        # Beyond them a tap is only dropped, because it may come from a page that did nothing wrong.
        self.taps, self.answers = Rate(2, 30), Rate(6, 60)
        self.reset()

    def reset(self, owner=None):
        self._begin(owner)
        if self.viewers:
            self.publish(1, [{"op": "clear"}], owner=owner)

    def renew(self):
        """A new session for the next picture, which has to begin with a clear: a long game must not use up the frames of the conversation.
        What a second may bring stays limited."""
        times, turn = self.times, self.turn
        self._begin(self.owner)
        self.times, self.turn = times, turn

    def _begin(self, owner):
        self.owner = owner
        self.session = secrets.token_urlsafe(18)
        self.seq = self.turn = self.log_bytes = 0
        self.scene = Scene()
        self.pictures = {}  # key -> picture of a bag that this board may load
        self.reply, self.drawings = Reply(None), set()  # what the model showed in its last reply; IDs it ever used for a drawing
        self.log = deque()
        self.times = deque()
        self.calls = set()
        for viewer in self.viewers:
            viewer.discard()
            viewer.ack = 0

    def allow_resume(self):
        # Shared by all sockets for this binding, including reconnects.
        now = time.monotonic()
        while self.resumes and self.resumes[0] <= now - 60:
            self.resumes.popleft()
        if len(self.resumes) >= 10:
            return False
        self.resumes.append(now)
        return True

    def seen(self, viewer):
        """Whether this page was sent what the board shows now."""
        return bool(self.log) and viewer.sent == self.log[-1][2]

    def subscribe(self):
        viewer = Viewer(self.generation)
        self.revoked = False
        self.viewers.add(viewer)
        return viewer

    def disconnect(self, viewer):
        self.viewers.discard(viewer)
        viewer.closed.set()

    def fence(self):
        # A reload worker can invalidate senders before the loop drains their queues.
        self.generation = next(self._generations)
        self.revoked = True

    def revoke(self):
        self.fence()
        for viewer in tuple(self.viewers):
            viewer.close_code = 4001  # Drop the old scene immediately.
            viewer.discard()
            self.disconnect(viewer)

    def redraw(self, turn, ops, *, held=None, keep=False):
        """A new drawing replaces the board, whatever the model remembered to clear. An update of the drawing on the board keeps it, and
        the batches of one reply belong together: a clear in them removes only what is older. A running clock stays.

        held: operations that still wait for the first sound. keep: a lesson or game is open, so a drawing replaces only older drawings."""
        if not isinstance(ops, list) or not ops or not all(isinstance(op, dict) for op in ops):
            return ops
        scene = self.scene.apply(held) if held else self.scene
        if ops[0] != {"op": "clear"} and any(op["op"] in ALONE for op in scene.items.values()):
            ops = [{"op": "clear"}, *ops]  # These stand alone.
        if self.reply.turn != turn:
            self.reply = Reply(turn)
        cleared = ops[0] == {"op": "clear"}
        new = {op["id"]: op for op in ops if isinstance(op.get("id"), str)}
        draws = {key: op.get("parts") for key, op in new.items() if op.get("op") == "draw"}
        added = {key for key, parts in draws.items() if key not in self.reply.own and _continues(scene.items.get(key), parts)}
        self.reply.next = (set(new), added, set(draws))
        fresh = self.reply.own - self.reply.added
        if cleared:
            if len(ops) == 1 or not draws and not fresh & self.reply.drawn:  # An empty board, or the next step of an explanation.
                self.reply.own = self.reply.added = self.reply.drawn = frozenset()
                stays = set()
            else:
                stays = fresh
            if len(ops) == 1:
                return ops
        elif not draws or set(draws) <= added | self.reply.own:
            return ops
        else:
            stays = self.reply.own | ({key for key in scene.items if key not in self.drawings} if keep else set())
        stays |= {op["target"] for op in ops if op.get("op") == "highlight" and isinstance(op.get("target"), str)}
        now = time.time() * 1000
        kept = [op for key, op in scene.items.items() if new.get(key, op).get("op") == op["op"]
                and (key in stays or op["op"] == "countdown" and op["ends"] > now)]
        rest = ops[1:] if cleared else ops
        if len(kept) == len(scene.items):
            return rest if kept else ops
        return [{"op": "clear"}, *kept, *(scene.highlights[op["id"]] for op in kept if op["id"] in scene.highlights), *rest]

    def showed(self):
        """The batch of the last redraw() was accepted, perhaps to appear with the first sound."""
        own, added, drawn = self.reply.next
        self.reply.own, self.reply.added, self.reply.drawn = self.reply.own | own, self.reply.added | added, self.reply.drawn | drawn
        self.drawings |= drawn

    def frame(self, seq, turn, ops):
        return dict(v=1, session=self.session, seq=seq, turn=turn, ops=ops)

    def sent(self, seq, turn, ops):
        """A frame of valid operations as the page gets it: with the stage of its drawings, which the scene and the model do not know."""
        return encode(self.frame(seq, turn, [stage.staged(op) for op in ops])).decode()

    def hurried(self, now=None):
        """Whether this second has had its four frames."""
        now = time.monotonic() if now is None else now
        while self.times and self.times[0] <= now - 1:
            self.times.popleft()
        return len(self.times) >= 4

    def ready(self):
        """For a picture that begins with a clear and is one of many: whether it can go out in this second, in a new session if it is time for one."""
        if self.hurried():
            return False
        if self.seq >= RENEW:
            self.renew()
        return True

    def publish(self, turn, ops, *, owner=None, call_id=None):
        if self.owner is not None and owner != self.owner:
            return "stale"
        if self.revoked or any(v.generation != self.generation for v in self.viewers):
            return "stale"
        if not self.viewers:
            return "no_viewer"
        require(type(turn) is int and max(self.turn, 1) <= turn <= UINT32, "turn: expected nondecreasing uint32")
        if call_id and (turn, call_id) in self.calls:
            return "queued"
        now = time.monotonic()
        if self.seq >= FRAMES or self.hurried(now):
            return "busy"

        data = wire(self.frame(self.seq + 1, turn, ops))
        # Decode once to detach all nested values from mutable tool arguments.
        require(isinstance(ops, list), "ops: require array")
        ops = json.loads(data)["ops"]
        scene = self.scene.apply(ops)
        self.scene = scene
        self.seq += 1
        self.turn = turn
        if call_id:
            self.calls.add((turn, call_id))
        self.times.append(now)
        message = self.sent(self.seq, turn, ops)
        self.log.append((self.seq, ops[0]["op"] == "clear", message, size := len(message.encode())))
        self.log_bytes += size
        while self.log_bytes > 512 * 1024 or len(self.log) > FRAMES:
            self.log_bytes -= self.log.popleft()[3]

        for viewer in tuple(self.viewers):
            try:
                viewer.queue.put_nowait(message)
            except asyncio.QueueFull:
                self.disconnect(viewer)
        return "queued"

    def replay(self, after):
        if not self.log:
            return []
        if after > self.seq:
            after = 0
        if after and after >= self.log[0][0] - 1:
            return [msg for seq, _, msg, _ in self.log if seq > after]
        for seq, clear, _, _ in reversed(self.log):
            if clear:
                return [msg for n, _, msg, _ in self.log if n >= seq]
        # No retained clear. Pack a snapshot into a contiguous suffix ending
        # at the current seq, without allocating any new sequence numbers.
        groups = [[{"op": "clear"}]]
        for op in self.scene.ops():
            group = groups[-1]
            if len(group) == 12 or len(encode(self.frame(self.seq, self.turn, group + [op]))) > 8192:
                groups.append([])
            groups[-1].append(op)
        first = self.seq - len(groups) + 1
        if first < 1:
            # E.g. a first batch of 12 items leaves no slot for an added clear.
            # A complete replay from seq 1 starts with an empty scene.
            return [msg for _, _, msg, _ in self.log]
        return [self.sent(first + i, self.turn, ops) for i, ops in enumerate(groups)]


class Hub:
    def __init__(self):
        self.boards = {}

    def retire(self, device, current):
        key = normalize(device)
        board = self.boards.get(key)
        if board and board.binding != current:
            del self.boards[key]
            board.revoke()
            board.reset()

    def board(self, device, binding=None):
        key = normalize(device)
        if binding is not None:
            self.retire(key, binding)
        if key not in self.boards:
            self.boards[key] = Board(binding or UNSCOPED)
        return self.boards[key]

    def interrupt(self, conn):
        board = self.boards.get(normalize(getattr(conn, "device_id", None)))
        if not board or board.owner != conn.session_id or board.turn != getattr(conn, "turn_count", None):
            return
        # A queued step from an interrupted explanation must not appear later.
        # End that session on backlog, leaving already delivered lessons alone.
        if any(not viewer.queue.empty() for viewer in board.viewers):
            board.revoke()
            board.reset(conn.session_id)

    def watched(self, device, binding):
        """The board of this binding while any page is there, or None."""
        board = self.boards.get(normalize(device))
        return board if board and board.binding == binding and not board.revoked and board.viewers else None

    def _pages(self, device, scope):
        # Also queried by the chat worker when assembling the prompt, hence the copy.
        board = self.watched(device, assignment(scope))
        return tuple(board.viewers) if board else ()

    def connected(self, device, scope=None):
        """Whether the board is open: somebody can see it."""
        return any(viewer.visible for viewer in self._pages(device, scope))

    def attached(self, device, scope=None):
        """Whether any page is there, perhaps out of sight. It gets every picture, so that it is right when it comes back."""
        return bool(self._pages(device, scope))


hub = Hub()


def summary(args):
    """Allow only counts and known operation names, including for invalid calls."""
    ops = args.get("ops") if isinstance(args, dict) else None
    if isinstance(ops, list):
        names = [op.get("op") for op in ops[:12] if isinstance(op, dict)]
        count = len(ops)
    elif type(ops) is int and isinstance(args.get("types"), list):
        # Reports and history may receive an already summarized call.
        names, count = args["types"][:12], ops
    else:
        names, count = [], 0
    return {"ops": count, "types": [name for name in names if isinstance(name, str) and name in FIELDS]}


def outcome(result):
    status = result.partition(":")[0] if isinstance(result, str) else None
    return status if status in ("queued", "invalid", "busy", "stale", "no_viewer") else "error"


def report_input(call):
    """Validate duplicate keys before dispatch. Never report model-controlled bodies."""
    try:
        return summary(arguments(call["arguments"]))
    except Invalid as exc:
        call.update(arguments="{}", board_error=str(exc))
        return summary({})


INSTRUCTION = (
    "A picture board (a tábla) is open right now and the user can see it; if they ask whether it is open or whether you see it, say yes. Use board_show for explanations, diagrams, math and quizzes. "
    "Say a short sentence first, then call board_show in the same response. Keep speech self-contained. "
    'You can draw on it: any wish for a drawing or a picture ("rajzolj...", "rajzolsz...?", "rajzolj valamit") means this board unless a bag is named, '
    "so call board_show in this same response with one draw op, never shapes. For a drawing never say that you cannot draw, never only describe it, "
    "and do not offer the bag instead. "
    'A drawing kept earlier ("Mutasd a cicás rajzomat!", "a tegnapi rajzot") comes back only with board_keep: never draw it anew.'
)


def drawing_note(device, scope=None):
    """What the robot's own open board shows now, so that "rajzolj mellé egy fát" can be added to it."""
    target = hub.boards.get(normalize(device))
    if not target or not hub.connected(device, scope):
        return ""
    drawings = [dict(id=op["id"], back=op["back"], parts=op["parts"], alt=op["alt"]) for op in target.scene.items.values() if op["op"] == "draw"]
    if not drawings:
        return ""
    return ("\nOn the board now (data): " + json.dumps(drawings[-2:], ensure_ascii=False) + " To add to this drawing or change it, send the same id "
            "with all its parts, the old and the new ones. Any other drawing is new and replaces it. It is kept only if the user asks "
            "for that: call board_keep, and never claim or offer it otherwise.")


def with_instruction(messages, text=INSTRUCTION):
    """Only modify the dynamic tail of the request, never cached history."""
    for message in reversed(messages):
        if message.get("role") == "system" and isinstance(message.get("content"), str):
            message["content"] += "\n" + text
            break


def with_layer(messages, text):
    """A text that stays the same while it is needed gets a system message of its own before the changing one, so that it can be cached."""
    system = [i for i, message in enumerate(messages) if message.get("role") == "system"]
    if len(system) < 2:
        return with_instruction(messages, text)
    messages.insert(system[-1], {"role": "system", "content": text})


def without_board_calls(messages):
    """Omit board exchanges from this request. Dialogue shares nested call lists."""
    filtered = []
    omitted = set()
    for message in messages:
        if message.get("role") == "assistant" and message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                if call.get("function", {}).get("name") in TOOLS:
                    omitted.add(call.get("id"))
                else:
                    calls.append(call)
            if not calls:
                continue
            if len(calls) != len(message["tool_calls"]):
                message = dict(message, tool_calls=calls)
        elif message.get("role") == "tool" and message.get("tool_call_id") in omitted:
            omitted.discard(message.get("tool_call_id"))
            continue
        filtered.append(message)
    return filtered
