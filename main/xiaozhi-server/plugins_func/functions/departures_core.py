"""HomeStop board handling. No xiaozhi or HTTP dependencies."""

import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Callable, Mapping

INSTRUCTION = (
    "Válaszolj röviden, magyarul, kimondva (számokat betűvel), legfeljebb 2-3 indulás; "
    "a vonal típusát a jelzésből (M=metró, H=HÉV, 70-83=trolibusz, 9xx=éjszakai busz) mondd, "
    "ha bizonytalan, csak a számát. Az élő vagy menetrendi jelölést ne mondd ki, "
    "csak ha a felhasználó rákérdez; egy-két mondat elég."
)
NO_TOKEN = "Még nincs beállítva megálló: a homestop.dev-en kell kijelzőt létrehozni."
INVALID_TOKEN = "A HomeStop nem fogadta el a kijelző kulcsát. Ellenőrizni kell a beállítást."
UNAVAILABLE = "Most nem tudom lekérni az indulásokat. Próbáld meg kicsit később."
EMPTY = "A következő fél órában nem látszik indulás."
CLOCK_TOLERANCE = 120


def parse_tokens(text: str) -> dict[str, str]:
    """Read literal dotenv assignments without executing or expanding anything."""
    tokens = {}
    for line in text.splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[^\W\d]\w*", key):
            continue
        value = value.partition("#")[0].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value.isascii() and value.isprintable() and value and " " not in value:
            tokens[key] = value
        else:
            tokens.pop(key, None)
    return tokens


class TokenFile:
    """Cache only the last file. Never reuse old credentials after a read failure."""

    def __init__(self):
        self._lock = Lock()
        self._stamp = None
        self._tokens = {}

    def read(self, filename: str) -> Mapping[str, str]:
        path = Path(filename)
        with self._lock:
            try:
                info = path.stat()
                stamp = (path, info.st_ino, info.st_mtime_ns, info.st_size)
                if stamp != self._stamp:
                    self._tokens = parse_tokens(path.read_text(encoding="utf-8-sig"))
                    self._stamp = stamp
            except (OSError, UnicodeError):
                self._stamp = None
                self._tokens = {}
                raise
            return self._tokens


def resolve_token(
    tokens: Mapping[str, str], household_name: str = "", household: Mapping | None = None
) -> str | None:
    override = (household or {}).get("homestop_token_env")
    if override:
        # An explicit binding must never silently select another display.
        return tokens.get(override)
    if household_name:
        suffix = "".join(c if c.isalnum() else "_" for c in household_name.upper())
        token = tokens.get("HOMESTOP_TOKEN_" + suffix)
        if token:
            return token
    return tokens.get("HOMESTOP_TOKEN")


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFD", value.casefold())
    return "".join(c for c in text if not unicodedata.combining(c)).strip()


_NUMBERS = {
    "egyes": "1",
    "kettes": "2",
    "harmas": "3",
    "negyes": "4",
    "otos": "5",
    "hatos": "6",
    "hetes": "7",
    "nyolcas": "8",
    "kilences": "9",
    "tizes": "10",
}


def normalize_route(route: str | None) -> set[str]:
    text = _fold(str(route or ""))
    if not text:
        return set()
    text = re.sub(r"[–—‑−]", "-", text)
    text = re.sub(r"(?<=\d)\s*-?\s*(?:as|es|os|s)(?:t)?\b", "", text)
    prefix = ""
    if re.search(r"\bmetro\b", text):
        prefix = "M"
    elif re.search(r"\bhev\b", text):
        prefix = "H"
    text = re.sub(r"\b(?:metro|hev|busz|villamos)\b", "", text)
    text = re.sub(r"\s+", "", text)
    parts = re.split(r"[-/]", text)
    routes = set()
    for part in parts:
        if part:
            # Hungarian accusative ending, e.g. "elérem még a hetest?"
            number = _NUMBERS.get(part.removesuffix("t"), part.upper())
            routes.add(prefix + number if number.isdigit() else number)
    # A nonempty, unrecognized filter should never match everything.
    return routes or {_fold(str(route)).upper()}


@dataclass(frozen=True)
class Departure:
    route: str
    headsign: str
    time: int
    live: bool
    canceled: bool


@dataclass(frozen=True)
class Stop:
    name: str
    departures: tuple[Departure, ...] | None


@dataclass(frozen=True)
class Board:
    server_time: int
    stops: tuple[Stop, ...]


def _seconds(value) -> int:
    if type(value) is not int or not 0 < value < 100_000_000_000:
        raise ValueError("Expected Unix seconds")
    return value


def _label(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _parse_departure(row) -> Departure:
    if not isinstance(row, dict) or not _label(row.get("route")):
        raise ValueError("Missing route")
    return Departure(
        route=_label(row["route"]),
        headsign=_label(row.get("headsign")),
        time=_seconds(row.get("departureTime")),
        live=row.get("live") is True,
        canceled=row.get("canceled") is True,
    )


def parse_board(payload: dict) -> Board:
    if not isinstance(payload, dict) or not isinstance(payload.get("stops"), list):
        raise ValueError("Invalid board")
    stops = []
    for item in payload["stops"]:
        if not isinstance(item, dict) or "departures" not in item:
            raise ValueError("Invalid stop")
        name = (_label(item.get("name")) or _label(item.get("stopName"))
                or _label(item.get("id")) or _label(item.get("stopId")) or "Névtelen megálló")
        rows = item["departures"]
        if rows is not None and not isinstance(rows, list):
            raise ValueError("Invalid departures")
        departures = None if rows is None else tuple(_parse_departure(r) for r in rows)
        stops.append(Stop(name, departures))
    return Board(_seconds(payload.get("serverTime")), tuple(stops))


@dataclass(frozen=True)
class Snapshot:
    board: Board
    age: float
    stale: bool


class BoardCache:
    """Age is monotonic time since fetch, including the initial fresh interval."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl=20, max_age=90):
        self._clock = clock
        self._ttl = ttl
        self._max_age = max_age
        self._entries: dict[str, tuple[float, Board]] = {}
        self._lock = Lock()

    def put(self, key: str, board: Board):
        with self._lock:
            now = self._clock()
            self._entries = {k: v for k, v in self._entries.items() if now - v[0] <= self._max_age}
            self._entries[key] = (now, board)

    def discard(self, key: str):
        with self._lock:
            self._entries.pop(key, None)

    def get(self, key: str, *, allow_stale=False) -> Snapshot | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            saved, board = entry
            age = self._clock() - saved
            if age > self._max_age:
                del self._entries[key]
                return None
            if age >= self._ttl and not allow_stale:
                return None
            return Snapshot(board, age, age >= self._ttl)


def minutes(departure_time: int, now: float) -> int | None:
    remaining = departure_time - now
    return int(remaining // 60) if remaining >= 0 else None


def _limit(count) -> int:
    try:
        return min(3, max(1, int(count)))
    except (TypeError, ValueError, OverflowError):
        return 2


def _names(stops) -> str:
    return ", ".join(dict.fromkeys(s.name for s in stops))


def _format_departures(upcoming, count: int, max_groups: int = 8) -> list[str]:
    """One line per (stop, line, direction), the next `count` departures each, soonest group first."""
    groups: dict = {}
    for row in sorted(upcoming, key=lambda r: r[0]):
        _, name, dep, _ = row
        groups.setdefault((name, dep.route, dep.headsign), []).append(row)
    lines = []
    for (name, route, headsign), rows in list(groups.items())[:max_groups]:
        times = []
        for _, _, dep, mins in rows[:count]:
            when = "most" if mins == 0 else f"{mins} perc múlva"
            times.append(f"{when} [{'élő' if dep.live else 'menetrend szerint'}]")
        direction = f" ({headsign} felé)" if headsign else ""
        lines.append(f"{name}: {route}{direction} " + ", ".join(times) + ".")
    return lines


def _select_departures(snapshot: Snapshot, now: float, query: str, routes: set[str]):
    board = snapshot.board
    # Compare like-for-like times. A cached serverTime must also advance on hits.
    server_now = board.server_time + snapshot.age
    if abs(now - server_now) > CLOCK_TOLERANCE:
        now = server_now

    stops = board.stops
    selected = [s for s in stops if query in _fold(s.name)]
    upcoming, canceled, failed = [], [], []
    has_future = False
    for station in selected:
        if station.departures is None:
            failed.append(station)
            continue
        for dep in station.departures:
            mins = minutes(dep.time, now)
            if mins is None:
                continue
            has_future = True
            if routes and dep.route.upper() not in routes:
                continue
            if dep.canceled:
                canceled.append(dep.route)
            else:
                upcoming.append((dep.time, station.name, dep, mins))

    return selected, upcoming, canceled, failed, has_future


# ai-robot: scheduled speech and the eyes line share filtering and ordering.
def scheduled_rows(snapshot: Snapshot, now: float, stop="", route=""):
    """Return up to two upcoming departures that fit the ASCII eyes line."""
    _, upcoming, _, _, _ = _select_departures(
        snapshot, now, _fold(stop or ""), normalize_route(route)
    )
    rows = (row for row in upcoming if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/-]{0,7}", row[2].route)
            and row[3] <= 999)
    return sorted(rows, key=lambda row: row[0])[:2]


def departure_info_line(rows) -> str:
    """Format the two earliest departures, with one label when both share a route."""
    if not rows:
        return ""
    _, _, first, minutes = rows[0]
    line = f"{first.route}: {minutes}'"
    if len(rows) > 1:
        _, _, second, minutes = rows[1]
        suffix = f" {minutes}'" if first.route == second.route else f" {second.route}: {minutes}'"
        if len(line) + len(suffix) <= 24:
            line += suffix
    return line


def departure_announcement_row(rows) -> str:
    """Return the same first departure as a grounded input for Hungarian TTS."""
    return _format_departures(rows[:1], 1)[0] if rows else ""
# end ai-robot


def result_text(snapshot: Snapshot, now: float, stop="", route="", count=2) -> str:
    board = snapshot.board
    query, routes = _fold(stop or ""), normalize_route(route)
    main_only = not query and not routes
    selected, upcoming, canceled, failed, has_future = _select_departures(snapshot, now, query, routes)
    lines = []
    if snapshot.stale:
        lines.append("Jelezd, hogy ezek korábbi adatok, a frissítés nem sikerült.")
    if not board.stops:
        lines.append("A HomeStop kijelzőn nincs beállítva megálló.")
    elif not selected or (routes and has_future and not upcoming and not canceled):
        reason = "Nincs ilyen megálló" if not selected else "Ilyen járat most nem látszik"
        lines.append(f"{reason}. Elérhető megállók: {_names(board.stops)}.")
    elif upcoming:
        lines.extend(_format_departures(upcoming, _limit(count)))
    elif len(failed) < len(selected):
        reporting = [s for s in selected if s.departures is not None]
        lines.append(f"Megálló: {_names(reporting)}. {EMPTY}")
    if canceled:
        lines.append("Törölt indulás: " + ", ".join(dict.fromkeys(canceled)) + ".")
    if failed:
        lines.append(f"Nem érkezett adat innen: {_names(failed)}.")
    if main_only and upcoming:
        lines.append("Ez a háztartás összes beállított megállója; csak azt mondd el, amire a kérdés vonatkozik "
                     "(pl. busz, villamos, troli, metró, irány), ha nem derül ki, a legkorábbi 1-2 indulást.")
    return "\n".join([*lines, INSTRUCTION])
