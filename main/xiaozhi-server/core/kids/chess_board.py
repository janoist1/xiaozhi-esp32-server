"""The game of chess on the robot's board: its picture, and the child's moves by tapping.

The board always follows the stored game (chess.store): whatever has changed it, _settle() compares the two and shows what is missing, again if the board has
to wait. Nothing here keeps a game of its own. A tap is only a wish: a worker checks it against the stored game and plays it like a spoken move (chess._play,
one swap). While the robot is asleep the game goes on in silence; nothing here wakes it.

A place is (device, binding), as the board's link proved it. What says "worker" may wait for the chess service; everything else runs on the event loop."""
import asyncio
import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from types import SimpleNamespace
from weakref import WeakValueDictionary

from core import board
from core.agent_policy import allowed
from core.households import normalize
from core.kids import chess, chess_service as service
from core.log_privacy import private_logs

log = logging.getLogger(__name__)

NOTICED = 1.5  # s after "Biztosan ezt szeretnéd lépni?" in which a tap is no answer yet: nobody has taken in the question
PAUSE = 0.7  # s the child's own move is seen before the robot's
TAPPING = 120  # s after a move in which a robot that falls asleep by itself leaves the game open
AGAIN = 0.3  # s until the board is asked again when it takes no more pictures in this second
FRAMES = 60  # of the 120 frames of a board's session; then the game begins a new one, so that the rest stays for the conversation
SAY_WITHIN = 20  # s after a tap; later the robot's move is old news
RETRY = (5, 60)  # s between two questions to a service that is away, at first and at most

_CLEAR = {"op": "clear"}
SHARE = 2  # workers of a pool that one household may have at a time; its other work waits

# A tap may take many seconds when the chess service is slow, so nothing else runs where taps are played.
_players = ThreadPoolExecutor(8, thread_name_prefix="chess-tap")
_workers = ThreadPoolExecutor(4, thread_name_prefix="chess-board")  # bringing the stored game to a page
_judges = ThreadPoolExecutor(2, thread_name_prefix="chess-judge")  # nobody waits for these
_shares = WeakValueDictionary()  # (pool, household) -> Semaphore
_robots = {}  # device -> its newest connection
_tables = {}  # place -> Table
_taps = {}  # place -> a mark of the tap that is being played there
_looking = {}  # place -> Look
_tasks = set()


@dataclass
class Table:
    """What is known about the stored game of a place, so that the board can follow without the service."""
    key: tuple
    match: object
    position: dict | None
    note: str = ""
    left: bool = False  # the child wanted no other game: the final position goes
    half_at: float = -PAUSE  # when the child's move was shown and the robot's was still to come
    timer: object = None


@dataclass
class Look:
    """Brings the stored game of a place to its board. One at a time: a worker cannot be called back."""
    find: object
    again: asyncio.Event
    task: object = None


async def _in(pool, place, work, *args):
    key = pool, place[1][1]
    if (share := _shares.get(key)) is None:
        share = _shares[key] = asyncio.Semaphore(SHARE)
    async with share:
        return await asyncio.get_running_loop().run_in_executor(pool, work, *args)


def place_of(conn):
    return normalize(getattr(conn, "device_id", None)), board.assignment(getattr(conn, "scope", None))


def _robot(place):
    """The connection of the robot, or None while it is asleep."""
    conn = _robots.get(place[0])
    return conn if conn and not getattr(conn, "_humor_closed", False) and place_of(conn) == place else None


def _target(place):
    found = board.hub.boards.get(place[0])
    return found if found and found.binding == place[1] and not found.revoked and found.viewers else None


def _picture(target):
    return target.scene.items.get("chess")


def shown(conn):
    """Whether the board of this robot shows the game."""
    target = _target(place_of(conn))
    return bool(target and _picture(target))


def _may(conn):
    return chess.available(conn) and allowed(conn, "server_plugin", "board_show")


# --- The picture ---------------------------------------------------------------------------------------------------------

def _mark(match, position):
    """Of the picture that a tap answers: the number of moves alone may be the same after a move taken back and another one. "Biztosan ezt szeretnéd lépni?"
    is another picture, too, and so is the position after a "no": a second tap confirms only when it was made after the question."""
    asked = match.options[0] if match.asked == chess.SURE else ""
    return hashlib.sha256(f'{position["fen"]} {asked} {match.sure_at}'.encode()).hexdigest()[:12]


def _op(match, position, *, taps=True, note=""):
    mine = taps and match.state == chess.OPEN and position["turn"] == match.colour
    arrows, note = chess.arrows(match), note or chess.asking(match, position)
    return dict(op="chess", id="chess", n=len(match.moves), fen=position["fen"], pos=_mark(match, position), last=match.moves[-1] if match.moves else None, check=bool(position["check"]),
                side=match.colour, legal=[m["uci"] for m in position["legal"]] if mine else None, note=note[:200],
                **({"arrows": arrows} if arrows else {}))


def _bare(match):
    """Nothing to show."""
    return match.state == chess.PAUSED or match.result == "broken"


def _same(match, other):
    return (match.moves, match.state, match.colour) == (other.moves, other.state, other.colour)


def _publish(target, ops):
    if target.seq >= FRAMES:
        if target.hurried():
            return "busy"
        target.renew()
    try:
        return target.publish(max(1, target.turn), ops, owner=target.owner)
    except board.Invalid as exc:
        log.warning("Chess: not shown (%s)", exc)
        return "invalid"


def _settle(place):
    """Let the board show the stored game, now or as soon as it can."""
    table, target = _tables.get(place), _target(place)
    if table and table.timer:
        table.timer.cancel()
        table.timer = None
    if not table or not target or chess.store.claimed(table.key):  # A claimed move settles when it is over.
        return
    match, now_shown = chess.store.peek(table.key), _picture(target)
    if match is None or not _same(match, table.match):
        return  # Whoever has changed it is on the way.
    if table.left or table.position is None:
        ops = [_CLEAR] if now_shown else None
    else:
        conn = _robot(place)
        op = _op(match, table.position, taps=not (conn and chess._busy(conn)), note=table.note)
        ops = [_CLEAR, op] if not now_shown or {**now_shown, "note": op["note"]} != op else None
    if not ops:
        return
    wait = table.half_at + PAUSE - time.monotonic()
    if wait > 0 or _publish(target, ops) == "busy":
        table.timer = asyncio.get_running_loop().call_later(wait if wait > 0 else AGAIN, _settle, place)


def _half(place, match, position):
    """The child's move at once, while the robot's is still to come. Only on a board that shows the position before it."""
    target = _target(place)
    before = target and _picture(target)
    if before and before["n"] == len(match.moves) - 1 and _publish(target, [_CLEAR, _op(match, position)]) == "queued" and (table := _tables.get(place)):
        table.half_at = time.monotonic()


def _show(place, key, match, position, note="", left=False):
    if (now := chess.store.peek(key)) is None or not _same(match, now):
        return  # Somebody was faster, and shows it.
    table = _tables.get(place)
    if table and table.timer:
        table.timer.cancel()
    _tables[place] = Table(key, match, position, note, left, table.half_at if table else -PAUSE)
    _settle(place)


def moved(conn, step):
    """In the worker of a turn, behind the robot's words about chess: the board follows the game, also after a drawing."""
    match = step.after or chess.store.peek(conn.chess_key)
    if match is None or not _may(conn) or step.after is None and not step.leaves and match.state != chess.OPEN:
        return
    place, call = place_of(conn), conn.loop.call_soon_threadsafe
    try:
        position = None if _bare(match) or step.leaves else step.position or chess._position(conn, match)
    except (service.Unavailable, service.Illegal):
        call(look, place, lambda: conn)
        return
    if step.half:
        call(_half, place, replace(match, moves=match.moves[:-1], state=chess.OPEN), step.half)
    call(_show, place, conn.chess_key, match, position, "", step.leaves)


# --- Coming and going ----------------------------------------------------------------------------------------------------

def arrived(conn):
    """The robot is awake, and its board was just cleared: an open game stays there."""
    if not getattr(conn, "device_id", None) or not _may(conn):
        return
    place = place_of(conn)
    _robots[place[0]] = conn
    table = _tables.get(place)
    if table and table.match.state == chess.OPEN and time.time() - table.match.moved < chess.RECENT:
        _settle(place)


def gone(conn):
    """The robot falls asleep. What was open there does not keep the child from tapping any more."""
    device = normalize(getattr(conn, "device_id", None))
    if device and _robots.get(device) is conn:
        del _robots[device]
        if not _put_away(conn):
            _refresh(place_of(conn))


def _put_away(conn):
    """The talk has ended, so an open game leaves the board and waits, stored, until the child asks for it. Not after a lost connection, and not when the
    robot fell asleep by itself while somebody was tapping."""
    key = getattr(conn, "chess_key", None)
    match = chess.store.peek(key) if key else None
    if not match or match.state != chess.OPEN or not getattr(conn, "close_after_chat", False):
        return False
    if getattr(conn, "slept_by_itself", False) and time.time() - match.moved < TAPPING:
        return False
    away = replace(match, state=chess.PAUSED, asked="", options=(), arrows=())
    if not chess.store.swap(key, match, away):
        return False
    _show(place_of(conn), key, away, None, "", True)
    threading.Thread(target=chess.store.save, args=(key,), daemon=True).start()  # The executor of the connection is about to end.
    return True


def _refresh(place):
    if (target := _target(place)) and _picture(target):
        _settle(place)


def seat(place, scopes, config):
    """Worker. Whom the game belongs to: the robot, or what the game needs of it while it is asleep. None when the link is no longer its own."""
    if conn := _robot(place):
        return conn
    device, binding = place
    scope = scopes.resolve_robot(device) if scopes else None
    if scopes and (scope is None or board.assignment(scope) != binding):
        return None
    own = config if scope is None or scope.legacy else {"chess": config.get("chess")}
    return SimpleNamespace(device_id=device, scope=scope, config=own)


def look(place, find):
    """Bring the stored game to a board that shows nothing, or an older position of it. find(): the seat, in a worker."""
    if (look_ := _looking.get(place)) and not look_.task.done():
        look_.find = find
        look_.again.set()
        return
    look_ = _looking[place] = Look(find, asyncio.Event())
    look_.task = asyncio.get_running_loop().create_task(_look(place, look_))
    _keep(look_.task)


def _keep(task):
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _look(place, look_):
    wait, most = RETRY
    while (target := _target(place)) and (_picture(target) or not target.scene.items):
        look_.again.clear()
        try:
            found = await _in(_workers, place, _stored, place, look_.find)
        except service.Unavailable:
            try:
                await asyncio.wait_for(look_.again.wait(), wait)
            except asyncio.TimeoutError:
                pass
            wait = min(2 * wait, most)
            continue
        except Exception as exc:
            log.warning("Chess: the board was not set up (%s)", type(exc).__name__)
            return
        if look_.again.is_set():  # The answer may be older than the last question.
            continue
        target, conn = _target(place), _robot(place)
        if not found or not target:
            return
        key, match, position = found
        fresh = match.state == chess.OPEN and time.time() - match.moved < chess.RECENT and not (conn and chess._busy(conn))
        if _picture(target) or fresh and not target.scene.items:
            _show(place, key, match, position, left=bool((old := _tables.get(place)) and old.left and _same(old.match, match)))
        return


def _private(place):
    """A worker of ours logs for another household like the robot's own ones."""
    private_logs.set(place[1][0] != "legacy")


def _stored(place, find):
    """Worker. (key, match, position) of the stored game, or None."""
    _private(place)
    owner = find()
    if owner is None or not _may(owner):
        return None
    key = chess._key(owner)
    if (match := chess.store.load(key)) is None:
        return None
    try:
        return key, match, None if _bare(match) else chess._position(owner, match)
    except service.Illegal:  # The next word about the game ends it.
        return key, match, None


# --- A tap ---------------------------------------------------------------------------------------------------------------

def _answer(target, viewer):
    """A refused tap: this page gets its last picture once more, so that the board there is free again. Without one it frees itself after some seconds."""
    if target.seen(viewer) and target.answers.allow() and not viewer.closed.is_set() and not viewer.queue.full():
        viewer.queue.put_nowait(target.seq)


def tapped(place, target, viewer, uci, n, pos, find):
    """A tap that the socket has let through. Whatever does not fit the picture is answered without a worker, and takes nothing from the other pages:
    only the moves that are tried count for the limit of the board."""
    picture = _picture(target)
    if (place in _taps or not picture or not target.seen(viewer) or (picture["n"], picture["pos"]) != (n, pos) or uci not in (picture["legal"] or ())
            or not target.taps.allow()):
        _answer(target, viewer)
        return
    mark = _taps[place] = object()
    _keep(asyncio.get_running_loop().create_task(_tap(place, target, viewer, uci, n, pos, find, mark)))


def _free(place, mark):
    """The next tap may come: from the moment on when the robot's answer is on the board, whatever is left to do for this one."""
    if _taps.get(place) is mark:
        del _taps[place]


async def _tap(place, target, viewer, uci, n, pos, find, mark):
    loop, counts = asyncio.get_running_loop(), False
    try:
        counts = await _in(_players, place, _play, place, target, viewer, uci, n, pos, find, mark, loop)
    except service.Unavailable as exc:
        log.warning("Chess: the service did not answer (%s)", exc)
    except Exception as exc:
        log.warning("Chess: a tap failed (%s)", type(exc).__name__)
    finally:
        _free(place, mark)
    if not counts:
        _refresh(place)
        _answer(target, viewer)
        look(place, find)


def _play(place, target, viewer, uci, n, pos, find, mark, loop):
    """Worker. Whether the tapped move has become part of the stored game."""
    def linked():
        return board.hub.boards.get(place[0]) is target and not target.revoked and viewer.generation == target.generation

    _private(place)
    owner = find()
    if owner is None or not _may(owner):
        return False
    key = owner.chess_key = chess._key(owner)
    match = chess.store.load(key)
    if match is None or match.state != chess.OPEN or len(match.moves) != n or chess._busy(owner):
        return False
    position = chess._position(owner, match)
    move = next((m for m in position["legal"] if m["uci"] == uci), None)
    if move is None or _mark(match, position) != pos or position["turn"] != match.colour or not linked():
        return False
    if match.asked == chess.SURE and uci == match.options[0] and 0 <= time.time() - match.moved < NOTICED:
        return False
    if not chess.store.claim(key, match):
        return False
    try:
        step = chess._play(owner, match, move, lambda half, known: loop.call_soon_threadsafe(_half, place, half, known))
        step = replace(step, after=replace(step.after, heard=True))  # It is seen on the board.
        with getattr(owner, "_turn_lock", nullcontext()):
            if not linked() or chess._busy(owner) or not chess.commit(owner, step, claimed=True):
                return False
    finally:
        chess.store.release(key)
    robot = _robot(place)
    asks = step.after.asked == chess.SURE  # Then the picture says so by itself.
    loop.call_soon_threadsafe(_free, place, mark)
    loop.call_soon_threadsafe(_show, place, key, step.after, step.position, "" if robot or asks else step.text)
    chess.save(owner)
    if robot is not None and robot is owner:
        if step.teaches:  # The next tap does not wait for it, but the robot's words do.
            loop.call_soon_threadsafe(lambda: _keep(loop.create_task(_in(_workers, place, _teach, place, robot, step))))
            return True
        more = chess.ending(robot, step) if step.reviews else ""
        if (now := chess.store.peek(key)) is None or now.moves == step.after.moves:  # Not over the words of a tap that came since.
            _say(robot, step, more)
        if step.judged:
            _judges.submit(_judge, place, robot, step)
    return True


def _say(robot, step, more):
    robot.chess_say = ((step.after.moves, step.after.asked == chess.SURE), f"{step.text} {more}".strip(), time.monotonic())


def _teach(place, robot, step):
    """Worker. The robot's move with what "tanuló" adds to it."""
    _private(place)
    try:
        more = chess.taught(robot, step)
    except Exception as exc:
        log.warning("Chess: nothing added to the answer to a tap (%s)", type(exc).__name__)
        more = ""
    if (now := chess.store.peek(robot.chess_key)) and now.moves == step.after.moves:
        _say(robot, step, more)
        _judge(place, robot, step)


def _judge(place, conn, step):
    """Worker. For the talk about the game; the next tap does not wait for it."""
    _private(place)
    if (now := chess.store.peek(conn.chess_key)) is None or now.moves != step.after.moves:  # The game has gone on.
        return
    if (getattr(conn, "chess_judged", None) or ((),))[0] == now.moves:
        return
    try:
        chess.judged(conn, step)
    except Exception as exc:
        log.warning("Chess: a tap was not judged (%s)", type(exc).__name__)


async def check(conn, have_voice):
    """For every frame of the microphone, so the robot is awake and listening: say its answer to a tap, never into something else."""
    if not getattr(conn, "chess_key", None):
        return
    try:
        _refresh(place_of(conn))  # A lesson or another game may have begun or ended.
        about, text, since = getattr(conn, "chess_say", None) or ((), "", 0)
        if not text:
            return
        match = chess.store.peek(conn.chess_key)
        if match is None or (match.moves, match.asked == chess.SURE) != about or time.monotonic() - since > SAY_WITHIN:
            conn.chess_say = None
            return
        from core.kids import routines

        if routines.busy(conn, have_voice) or getattr(conn, "_history_turn", None):
            return
        conn.chess_say = None
        await routines.unasked(conn, text, None)
    except Exception as exc:  # It must never stop the hearing.
        log.warning("Chess: the answer to a tap was not said (%s)", type(exc).__name__)
