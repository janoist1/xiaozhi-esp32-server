"""Persistent releases, assignment policy, device reports and legacy bootstrap."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from core import households
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.release import BOARD, SHA256, read_verified_image, verify_bundle, version_tuple

BOOTSTRAP_MIN = (2, 6, 36)
BOOTSTRAP_TTL = 2 * 3600
BOOTSTRAP_DOWNLOADS = 3
IMAGE_GRACE = 24 * 3600
HISTORY_LIMIT = 100
CHANNELS = ("stable", "beta")
STATES = frozenset(("offered", "declined", "deferred", "downloading", "verifying", "installed",
                    "healthy", "rolled_back", "failed", "manual_return"))
REPORT_FIELDS = frozenset(("schema", "event_id", "assignment_id", "running", "slot", "target",
                           "state", "reason", "progress"))
OPAQUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
BOOTSTRAP_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
VERSION_LABEL = re.compile(r"[A-Za-z0-9_.+-]{1,32}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS release (
    sha TEXT PRIMARY KEY, version TEXT UNIQUE NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel (
    board TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY (board, name)
);
CREATE TABLE IF NOT EXISTS device (
    id TEXT PRIMARY KEY, board TEXT, enrollment_board TEXT, running TEXT, slot TEXT, state TEXT,
    enabled INTEGER NOT NULL DEFAULT 0, channel TEXT NOT NULL DEFAULT 'stable', pin TEXT,
    sha TEXT, assigned_as TEXT, assignment_id TEXT, offer_now INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS previous (
    device TEXT NOT NULL, sha TEXT NOT NULL, until REAL NOT NULL, PRIMARY KEY (device, sha)
);
CREATE TABLE IF NOT EXISTS event_id (
    device TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (device, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS event (
    device TEXT NOT NULL, received REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_device ON event (device);
CREATE TABLE IF NOT EXISTS bootstrap (
    device TEXT PRIMARY KEY, sha TEXT NOT NULL, salt BLOB NOT NULL,
    digest BLOB UNIQUE NOT NULL, until REAL NOT NULL, downloads INTEGER NOT NULL DEFAULT 0
);
"""


class Conflict(ValueError):
    """The admin selection changed or the version is already taken."""


def validate_report(body):
    if not isinstance(body, dict) or body.keys() != REPORT_FIELDS or type(body["schema"]) is not int or body["schema"] != 1:
        raise ValueError("Invalid report")
    event = body.copy()
    event["event_id"] = str(uuid.UUID(body["event_id"]))
    if (version_tuple(body["running"]) is None
            or body["target"] is not None and version_tuple(body["target"]) is None
            or body["slot"] not in ("ota_0", "ota_1") or body["state"] not in STATES):
        raise ValueError("Invalid report status")
    for field in ("assignment_id", "reason"):
        value = body[field]
        if value is not None and (not isinstance(value, str) or not OPAQUE.fullmatch(value)):
            raise ValueError("Invalid report code")
    progress = body["progress"]
    if progress is not None and (type(progress) is not int or not 0 <= progress <= 100):
        raise ValueError("Invalid progress")
    return event


class OtaStore:
    def __init__(self, config, scopes=None, *, clock=time.time):
        self.config = config
        self.scopes = scopes
        self.clock = clock
        settings = config["ota"]
        data_dir = (config.get("log") or {}).get("data_dir", "data")
        self.root = Path(data_dir) / "firmware"
        self.images = self.root / "images"
        self.public_keys = Path(settings.get("public_keys_dir", "data/ota-public-keys"))
        origin = urlsplit(settings.get("public_origin", "https://mikrobi.istvan.io"))
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.path not in ("", "/") or origin.query or origin.fragment):
            raise ValueError("ota.public_origin must be an HTTPS origin")
        self.public_origin = f"https://{origin.netloc}"
        self.images.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._inflight = {}
        with self._db() as db:
            db.executescript(SCHEMA)
            # Migrate the original observed-board schema without changing existing assignments.
            db.execute("BEGIN IMMEDIATE")
            if "enrollment_board" not in {row["name"] for row in db.execute("PRAGMA table_info(device)")}:
                db.execute("ALTER TABLE device ADD COLUMN enrollment_board TEXT")
                db.execute("UPDATE device SET enrollment_board = ? WHERE enabled OR pin IS NOT NULL", (BOARD,))

    @contextmanager
    def _db(self):
        with self._lock, closing(sqlite3.connect(self.root / "ota.sqlite3")) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def known(self, device):
        if not device:
            return False
        if self.scopes:
            scope = self.scopes.resolve_robot(device)
            return bool(scope and scope.current())
        return households.is_known(self.config, device)

    def upload(self, bundle):
        release, image = verify_bundle(bundle, self.public_keys)
        with self._db() as db:
            existing = db.execute("SELECT * FROM release WHERE version = ? OR sha = ?",
                                  (release.version, release.sha256)).fetchone()
            if existing and (existing["sha"], existing["version"]) != (release.sha256, release.version):
                raise Conflict("Release version or image already registered")
            path = self.images / (release.sha256 + ".bin")
            if not path.exists():
                self._publish(path, image)
            else:
                read_verified_image(path, release.size, release.sha256)
            if existing:
                return json.loads(existing["data"])
            data = dict(asdict(release), uploaded_at=self.clock())
            db.execute("INSERT INTO release VALUES (?, ?, ?)", (release.sha256, release.version, json.dumps(data)))
            return data

    @staticmethod
    def _publish(path, image):
        fd, temp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(image)
                file.flush()
                os.fchmod(file.fileno(), 0o400)
                os.fsync(file.fileno())
            os.link(temp, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.unlink(temp)

    @staticmethod
    def _release(db, sha):
        row = db.execute("SELECT data FROM release WHERE sha = ?", (sha,)).fetchone()
        return json.loads(row["data"]) if row else None

    @staticmethod
    def _device(db, device):
        return db.execute("SELECT * FROM device WHERE id = ?", (device,)).fetchone()

    @staticmethod
    def _channel(db, board, channel):
        row = db.execute("SELECT sha FROM channel WHERE board = ? AND name = ?", (board, channel)).fetchone()
        return row["sha"] if row else None

    def _assign(self, db, device):
        row = self._device(db, device)
        sha, assigned_as = None, None
        if row["enabled"] and row["enrollment_board"] == BOARD:
            sha = row["pin"] or self._channel(db, BOARD, row["channel"])
            assigned_as = ("pin" if row["pin"] else row["channel"]) if sha else None
        if (sha, assigned_as) == (row["sha"], row["assigned_as"]):
            return
        now = self.clock()
        db.execute("DELETE FROM previous WHERE until <= ?", (now,))
        if row["sha"] and row["sha"] != sha:
            db.execute("INSERT OR REPLACE INTO previous VALUES (?, ?, ?)", (device, row["sha"], now + IMAGE_GRACE))
        db.execute("UPDATE device SET sha = ?, assigned_as = ?, assignment_id = ?, offer_now = 0 WHERE id = ?",
                   (sha, assigned_as, uuid.uuid4().hex if sha else None, device))

    def assignment(self, device):
        with self._db() as db:
            row = self._device(db, device)
            if not row or not row["sha"]:
                return None
            release = self._release(db, row["sha"])
            return dict(id=row["assignment_id"], channel=row["assigned_as"], manifest=release["manifest"],
                        signature=release["signature"], url=f"{PREFIX}/images/{row['sha']}.bin",
                        offer_now=bool(row["offer_now"]))

    def image_for(self, device, sha):
        with self._db() as db:
            row = self._device(db, device)
            if (not row or (row["sha"] != sha and not db.execute(
                    "SELECT 1 FROM previous WHERE device = ? AND sha = ? AND until > ?",
                    (device, sha, self.clock())).fetchone())):
                return None
            return self._image(db, sha)

    def _image(self, db, sha):
        release = self._release(db, sha)
        if release:
            return self.images / f"{sha}.bin", release["size"], sha

    def report(self, device, event):
        with self._db() as db:
            seen = db.execute("INSERT OR IGNORE INTO event_id VALUES (?, ?)", (device, event["event_id"]))
            if not seen.rowcount:
                return
            db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
            db.execute("INSERT INTO event VALUES (?, ?, ?)", (device, self.clock(), json.dumps(event)))
            db.execute("DELETE FROM event WHERE device = ? AND rowid < COALESCE(("
                       "SELECT rowid FROM event WHERE device = ? ORDER BY rowid DESC LIMIT 1 OFFSET ?), 0)",
                       (device, device, HISTORY_LIMIT - 1))
            db.execute("UPDATE device SET running = ?, slot = ?, state = ?, "
                       "offer_now = CASE WHEN assignment_id = ? AND ? = 'offered' THEN 0 ELSE offer_now END WHERE id = ?",
                       (event["running"], event["slot"], event["state"], event["assignment_id"], event["state"], device))
            self._disarm_if_updated(db, device, event["running"])

    def legacy_post(self, device, board, running, slot):
        if not isinstance(running, str) or not VERSION_LABEL.fullmatch(running):
            return None
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
            db.execute("UPDATE device SET board = ?, running = ?, slot = COALESCE(?, slot) WHERE id = ?",
                       (board if board == BOARD else None, running, slot if slot in ("ota_0", "ota_1") else None, device))
            self._disarm_if_updated(db, device, running)
            if board != BOARD or (version_tuple(running) or ()) >= BOOTSTRAP_MIN:
                return None
            arm = db.execute("SELECT * FROM bootstrap WHERE device = ? AND until > ?",
                             (device, self.clock())).fetchone()
            if arm:
                token = self._token(device, arm["salt"])
                digest = self._digest(token)
                if digest != arm["digest"]:
                    # A regenerated server auth key can issue a fresh URL for the same arm.
                    db.execute("UPDATE bootstrap SET digest = ? WHERE device = ?", (digest, device))
                release = self._release(db, arm["sha"])
                return dict(version=release["version"], force=1,
                            url=f"{self.public_origin}{BOOTSTRAP_PREFIX}{token}.bin")
        return None

    def _disarm_if_updated(self, db, device, running):
        arm = db.execute("SELECT sha FROM bootstrap WHERE device = ?", (device,)).fetchone()
        if arm and (version_tuple(running) or ()) >= version_tuple(self._release(db, arm["sha"])["version"]):
            db.execute("DELETE FROM bootstrap WHERE device = ?", (device,))

    def _token(self, device, salt):
        key = self.config["server"]["auth_key"].encode("utf-8")
        raw = hmac.digest(key, b"mikrobi-bootstrap-v1\0" + salt + device.encode(), "sha256")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode("ascii")).digest()

    def reserve_bootstrap(self, token):
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            return None
        digest = self._digest(token)
        with self._db() as db:
            arm = db.execute("SELECT * FROM bootstrap WHERE digest = ? AND until > ?",
                             (digest, self.clock())).fetchone()
            if (not arm or not self.known(arm["device"])
                    or arm["downloads"] + self._inflight.get(digest, 0) >= BOOTSTRAP_DOWNLOADS):
                return None
            if (version_tuple(self._device(db, arm["device"])["running"]) or ()) >= BOOTSTRAP_MIN:
                return None
            image = self._image(db, arm["sha"])
            if image:
                self._inflight[digest] = self._inflight.get(digest, 0) + 1
                return digest, image

    def finish_bootstrap(self, digest, success):
        with self._db() as db:
            if self._inflight[digest] == 1:
                del self._inflight[digest]
            else:
                self._inflight[digest] -= 1
            if success:
                db.execute("UPDATE bootstrap SET downloads = downloads + 1 WHERE digest = ?", (digest,))
                db.execute("DELETE FROM bootstrap WHERE digest = ? AND downloads >= ?", (digest, BOOTSTRAP_DOWNLOADS))

    def bootstrap(self, device, sha):
        with self._db() as db:
            if sha is None:
                db.execute("DELETE FROM bootstrap WHERE device = ?", (device,))
                return
            row = self._device(db, device)
            release = self._release(db, sha)
            if (not row or row["board"] != BOARD or not row["running"]
                    or (version_tuple(row["running"]) or ()) >= BOOTSTRAP_MIN
                    or not release or version_tuple(release["version"]) < BOOTSTRAP_MIN):
                raise ValueError("Device or release is ineligible for bootstrap")
            salt = secrets.token_bytes(32)
            digest = self._digest(self._token(device, salt))
            db.execute("INSERT OR REPLACE INTO bootstrap VALUES (?, ?, ?, ?, ?, 0)",
                       (device, sha, salt, digest, self.clock() + BOOTSTRAP_TTL))

    def policy(self, device, enabled, channel, pin, board=BOARD):
        if type(enabled) is not bool or channel not in CHANNELS or board != BOARD:
            raise ValueError("Invalid policy")
        with self._db() as db:
            if pin is not None and not self._release(db, pin):
                raise ValueError("Unknown release")
            db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
            db.execute("UPDATE device SET enabled = ?, enrollment_board = ?, channel = ?, pin = ? WHERE id = ?",
                       (enabled, board, channel, pin, device))
            self._assign(db, device)

    def offer_now(self, device):
        with self._db() as db:
            if not db.execute("UPDATE device SET offer_now = 1 WHERE id = ? AND sha IS NOT NULL", (device,)).rowcount:
                raise ValueError("No current assignment")

    def _channel_preview(self, db, board, channel, sha):
        if board != BOARD or channel not in CHANNELS or sha is not None and not self._release(db, sha):
            raise ValueError("Invalid channel selection")
        current = self._channel(db, board, channel)
        affected = [row["id"] for row in db.execute(
            "SELECT id, sha, assigned_as FROM device WHERE enabled AND enrollment_board = ? "
            "AND channel = ? AND pin IS NULL ORDER BY id", (board, channel))
            if (row["sha"], row["assigned_as"]) != (sha, channel if sha else None) and self.known(row["id"])]
        return dict(board=board, channel=channel, sha=sha, current=current, affected=affected)

    def channel_preview(self, board, channel, sha):
        with self._db() as db:
            return self._channel_preview(db, board, channel, sha)

    def set_channel(self, board, channel, sha, confirmation):
        with self._db() as db:
            preview = self._channel_preview(db, board, channel, sha)
            if preview != confirmation:
                raise Conflict("Channel confirmation is out of date")
            if sha is None:
                db.execute("DELETE FROM channel WHERE board = ? AND name = ?", (board, channel))
            else:
                db.execute("INSERT OR REPLACE INTO channel VALUES (?, ?, ?)", (board, channel, sha))
            for device in preview["affected"]:
                self._assign(db, device)

    def view(self):
        with self._db() as db:
            now = self.clock()
            roster = (households._data(self.config) or {}).get("devices", {})
            devices = {}
            rows = {row["id"]: dict(row) for row in db.execute("SELECT * FROM device")}
            for device in sorted(rows.keys() | roster.keys()):
                if not self.known(device):
                    continue
                row = rows.get(device, {})
                row.update(name=roster.get(device, {}).get("name") or device)
                arm = db.execute("SELECT sha, until, downloads FROM bootstrap WHERE device = ? AND until > ?",
                                 (device, now)).fetchone()
                row["bootstrap"] = dict(arm) if arm else None
                row["bootstrap_eligible"] = bool(row.get("board") == BOARD and row.get("running")
                                                  and (version_tuple(row["running"]) or ()) < BOOTSTRAP_MIN)
                row["history"] = [dict(json.loads(event["data"]), received_at=event["received"]) for event in db.execute(
                    "SELECT received, data FROM event WHERE device = ? ORDER BY rowid DESC", (device,))]
                devices[device] = row
            releases = [json.loads(row["data"]) for row in db.execute("SELECT data FROM release")]
            return dict(enabled=True, boards=[BOARD], releases=sorted(releases, key=lambda r: version_tuple(r["version"]),
                                                                     reverse=True), devices=devices,
                        channels={BOARD: {channel: self._channel(db, BOARD, channel) for channel in CHANNELS}})
