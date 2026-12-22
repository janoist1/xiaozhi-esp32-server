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
from dataclasses import asdict, dataclass
from itertools import count
from pathlib import Path
from urllib.parse import urlsplit

from core import households
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.esp_image import application_version
from core.ota.release import BOARD, KEY_ID, VerifiedImage, signing_key_stamp, verify_bundle, verify_release_signature, version_tuple
from core.ota.workers import OtaWorkers

BOOTSTRAP_VERSION = "2.6.36"
BOARD_VALIDATION_VERSION = 2  # Structured target marker, replacing the old BOARD_NAME check.
BOOTSTRAP_TTL = 2 * 3600
BOOTSTRAP_DOWNLOADS = 3
BOOT_VERSION_TTL = 5 * 60
IMAGE_GRACE = 24 * 3600
HISTORY_LIMIT = 100
DEDUPE_LIMIT = 500
DEDUPE_TTL = 30 * 24 * 3600
CHANNELS = ("stable", "beta")
STATES = frozenset(("offered", "declined", "deferred", "downloading", "verifying", "installed",
                    "healthy", "rolled_back", "failed", "manual_return"))
REPORT_FIELDS = frozenset(("schema", "event_id", "assignment_id", "running", "slot", "target",
                           "state", "reason", "progress"))
OPAQUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
BOOTSTRAP_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
LEGACY_VERSION = re.compile(r"2\.6\.0-r[0-9]+[a-z]?")
VERSION_LABEL = re.compile(r"[A-Za-z0-9_.+-]{1,32}")

EVENT_IDS = """
CREATE TABLE IF NOT EXISTS event_id (
    seq INTEGER PRIMARY KEY, device TEXT NOT NULL, id TEXT NOT NULL,
    received REAL NOT NULL, UNIQUE (device, id)
)
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS release (
    sha TEXT PRIMARY KEY, version TEXT UNIQUE NOT NULL, data TEXT NOT NULL, key_id TEXT,
    board_verified INTEGER NOT NULL DEFAULT 0, admin_revoked INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS signing_key (
    id TEXT PRIMARY KEY, stamp TEXT, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS key_directory (
    id INTEGER PRIMARY KEY CHECK (id = 1), stamp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel (
    board TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY (board, name)
);
CREATE TABLE IF NOT EXISTS device (
    id TEXT PRIMARY KEY, board TEXT, enrollment_board TEXT, running TEXT, slot TEXT, state TEXT,
    observation INTEGER NOT NULL DEFAULT 0, boot_observed_at REAL,
    enabled INTEGER NOT NULL DEFAULT 0, channel TEXT NOT NULL DEFAULT 'stable', pin TEXT, channel_sha TEXT,
    sha TEXT, assigned_as TEXT, assignment_id TEXT, offer_now INTEGER NOT NULL DEFAULT 0, downgrade_sha TEXT
);
CREATE TABLE IF NOT EXISTS previous (
    device TEXT NOT NULL, sha TEXT NOT NULL, until REAL NOT NULL, PRIMARY KEY (device, sha)
);
CREATE TABLE IF NOT EXISTS event (
    device TEXT NOT NULL, received REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_device ON event (device);
CREATE TABLE IF NOT EXISTS bootstrap (
    device TEXT PRIMARY KEY, sha TEXT NOT NULL, salt BLOB NOT NULL,
    digest BLOB UNIQUE NOT NULL, until REAL NOT NULL, downloads INTEGER NOT NULL DEFAULT 0,
    source_version TEXT NOT NULL
);
"""


class _StoreDB(sqlite3.Connection):
    pass


class Conflict(ValueError):
    """The admin selection changed or the version is already taken."""


@dataclass(frozen=True)
class TransferGrant:
    sha: str
    generation: int
    device: str
    assignment: tuple | None = None
    digest: bytes | None = None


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


class OtaDeadline(TimeoutError):
    """A deadline-bounded store call ran out of time. Its transaction was not committed."""


def _remaining(deadline):
    return None if deadline is None else deadline - time.monotonic()


class OtaStore:
    def __init__(self, config, scopes=None, *, clock=time.time):
        self.config = config
        self.scopes = scopes
        self.clock = clock
        self.workers = OtaWorkers()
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
        self._bootstrap_accounting_pending = {}
        self._bootstrap_index = {}
        self._bootstrap_index_needs_refresh = False
        self._pending_key_revocations = set()
        with self._db() as db:
            db.executescript(SCHEMA)
            # Migrate the original observed-board schema without changing existing assignments.
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(device)")}
            if "enrollment_board" not in columns:
                db.execute("ALTER TABLE device ADD COLUMN enrollment_board TEXT")
                db.execute("UPDATE device SET enrollment_board = ? WHERE enabled OR pin IS NOT NULL", (BOARD,))
            if "downgrade_sha" not in columns:
                db.execute("ALTER TABLE device ADD COLUMN downgrade_sha TEXT")
            if "observation" not in columns:
                # The older running value may have come from an unordered event report.
                db.execute("ALTER TABLE device ADD COLUMN observation INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE device SET running = NULL, slot = NULL")
            if "boot_observed_at" not in columns:
                db.execute("ALTER TABLE device ADD COLUMN boot_observed_at REAL")
            if "channel_sha" not in columns:
                db.execute("ALTER TABLE device ADD COLUMN channel_sha TEXT")
                db.execute("UPDATE device SET channel_sha = sha WHERE assigned_as = channel")
            if "source_version" not in {row["name"] for row in db.execute("PRAGMA table_info(bootstrap)")}:
                db.execute("ALTER TABLE bootstrap ADD COLUMN source_version TEXT")
                db.execute("DELETE FROM bootstrap")
            release_columns = {row["name"] for row in db.execute("PRAGMA table_info(release)")}
            if "board_verified" not in release_columns:
                db.execute("ALTER TABLE release ADD COLUMN board_verified INTEGER NOT NULL DEFAULT 0")
            if "admin_revoked" not in release_columns:
                db.execute("ALTER TABLE release ADD COLUMN admin_revoked INTEGER NOT NULL DEFAULT 0")
            if "generation" not in release_columns:
                db.execute("ALTER TABLE release ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
            if "key_id" not in release_columns:
                self._migrate_signing_keys(db, release_columns)
            db.execute("CREATE INDEX IF NOT EXISTS release_key_id ON release (key_id)")
            db.execute("DELETE FROM bootstrap WHERE sha IN (SELECT sha FROM release WHERE board_verified != ?)",
                       (BOARD_VALIDATION_VERSION,))
            db.bootstrap_changed = True
            self._observe_key_directory(db)
            self._migrate_event_ids(db)
            latest = db.execute("SELECT COALESCE(MAX(observation), 0) FROM device").fetchone()[0]
            self._observations = count(max(latest + 1, time.time_ns()))

    def next_observation(self):
        return next(self._observations)

    def _migrate_signing_keys(self, db, columns):
        db.execute("ALTER TABLE release ADD COLUMN key_id TEXT")
        stamp_column = "key_stamp" if "key_stamp" in columns else "NULL AS key_stamp"
        revoked_column = "revoked_at" if "revoked_at" in columns else "NULL AS revoked_at"
        keys = {}
        for row in db.execute(f"SELECT sha, data, {stamp_column}, {revoked_column} FROM release").fetchall():
            key_id = json.loads(row["data"])["key_id"]
            db.execute("UPDATE release SET key_id = ? WHERE sha = ?", (key_id, row["sha"]))
            keys.setdefault(key_id, []).append(row)
        for key_id, releases in keys.items():
            stamps = {row["key_stamp"] for row in releases if row["key_stamp"] is not None}
            revoked = [row["revoked_at"] for row in releases if row["revoked_at"] is not None]
            stamp = next(iter(stamps)) if len(stamps) == 1 else None
            db.execute("INSERT INTO signing_key (id, stamp) VALUES (?, ?)", (key_id, stamp))
            if revoked or stamp is None:
                self._mark_key_revoked(db, key_id, min(revoked) if revoked else self.clock())

    def _migrate_event_ids(self, db):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(event_id)")}
        migrate = bool(columns and "received" not in columns)
        if migrate:
            db.execute("DROP TABLE event_id")
        db.execute(EVENT_IDS)
        db.execute("CREATE INDEX IF NOT EXISTS event_id_device_seq ON event_id (device, seq)")
        db.execute("CREATE INDEX IF NOT EXISTS event_id_received ON event_id (received)")
        if migrate:
            # Only retained history has timestamps in the older schema.
            db.executemany("INSERT OR IGNORE INTO event_id (device, id, received) VALUES (?, ?, ?)", (
                (row["device"], json.loads(row["data"])["event_id"], row["received"])
                for row in db.execute("SELECT device, data, received FROM event WHERE received > ? ORDER BY rowid",
                                      (self.clock() - DEDUPE_TTL,))))
        db.execute("DELETE FROM event_id WHERE received <= ?", (self.clock() - DEDUPE_TTL,))

    @contextmanager
    def _db(self, *, timeout=5.0, deadline=None):
        """Locked store transaction.

        deadline is an absolute time.monotonic() value for boot paths with a handler budget. The
        store lock and the SQLite busy wait are bounded by it, and the transaction is rolled back
        (OtaDeadline) instead of committed once it has passed, so a caller that already gave up
        can never change state later (for example delete a newer bootstrap arm).
        """
        remaining = _remaining(deadline)
        if remaining is None:
            self._lock.acquire()
        elif remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise OtaDeadline()
        try:
            if deadline is not None:
                timeout = max(0.0, min(timeout, _remaining(deadline)))
            with closing(sqlite3.connect(self.root / "ota.sqlite3", factory=_StoreDB, timeout=timeout)) as db:
                db.row_factory = sqlite3.Row
                db.revocations = set()
                db.key_directory_checked = False
                self._persist_key_revocations(db)
                try:
                    with self._transaction(db, deadline):
                        yield db
                except sqlite3.OperationalError as exc:
                    self._pending_key_revocations.update(db.revocations)
                    self._persist_key_revocations(db)
                    if deadline is not None and _remaining(deadline) <= 0:
                        raise OtaDeadline() from exc
                    raise
                except BaseException:
                    # A rejected mutation must not roll back a revocation discovered during validation.
                    self._pending_key_revocations.update(db.revocations)
                    self._persist_key_revocations(db)
                    raise
        finally:
            self._lock.release()

    @contextmanager
    def _transaction(self, db, deadline=None):
        db.bootstrap_changed = False
        snapshot = None
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield
            if deadline is not None and _remaining(deadline) <= 0:
                raise OtaDeadline()  # Rolls back: the caller has already answered without this result.
            if db.bootstrap_changed or self._bootstrap_index_needs_refresh:
                self._bootstrap_index_needs_refresh = True
                snapshot = self._read_bootstrap_index(db)
        if snapshot is not None:
            # Publish only after commit. HTTP readers never wait for the store lock.
            self._bootstrap_index = snapshot
            self._bootstrap_index_needs_refresh = False
            if self._bootstrap_accounting_pending:
                for digest in self._bootstrap_accounting_pending.keys() - snapshot.keys():
                    del self._bootstrap_accounting_pending[digest]

    @staticmethod
    def _read_bootstrap_index(db):
        return dict(db.execute("SELECT digest, until FROM bootstrap"))

    def _persist_key_revocations(self, db):
        if self._pending_key_revocations:
            with self._transaction(db):
                for key_id in self._pending_key_revocations:
                    self._mark_key_revoked(db, key_id, self.clock())
            self._pending_key_revocations.clear()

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
            self._observe_key_directory(db)
            data = dict(asdict(release), uploaded_at=self.clock())
            key = self._signing_key(db, release.key_id)
            stamp = self._verified_stamp(data)
            approved = self._approved_key_stamp(db, release.key_id) if key else None
            if stamp is None or key and stamp != approved:
                raise ValueError("Signing key is revoked or changed during upload")
            existing = db.execute("SELECT * FROM release WHERE version = ? OR sha = ?",
                                  (release.version, release.sha256)).fetchone()
            if existing and (existing["sha"], existing["version"]) != (release.sha256, release.version):
                raise Conflict("Release version or image already registered")
            path = self.images / (release.sha256 + ".bin")
            if not path.exists():
                self._publish(path, image)
            else:
                VerifiedImage(path, release.size, release.sha256).close()
            if existing:
                return json.loads(existing["data"])
            if not key:
                db.execute("INSERT INTO signing_key (id, stamp) VALUES (?, ?)", (release.key_id, stamp))
            db.execute("INSERT INTO release (sha, version, data, key_id, board_verified) VALUES (?, ?, ?, ?, ?)",
                       (release.sha256, release.version, json.dumps(data), release.key_id, BOARD_VALIDATION_VERSION))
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
        row = db.execute("SELECT data, key_id, board_verified, admin_revoked, generation "
                         "FROM release WHERE sha = ?", (sha,)).fetchone()
        if row:
            release = json.loads(row["data"])
            if release["sha256"] == sha and release["key_id"] == row["key_id"]:
                release.update({key: row[key] for key in row.keys() if key != "data"})
                return release

    @staticmethod
    def _device(db, device):
        return db.execute("SELECT * FROM device WHERE id = ?", (device,)).fetchone()

    @staticmethod
    def _channel(db, board, channel):
        row = db.execute("SELECT sha FROM channel WHERE board = ? AND name = ?", (board, channel)).fetchone()
        return row["sha"] if row else None

    def _verified_stamp(self, release):
        if not release:
            return None
        try:
            expected_manifest = "\n".join(("mikrobi-ota-v1", release["key_id"], release["board"],
                                           release["version"], str(release["size"]), release["sha256"]))
            if release["manifest"] != expected_manifest:
                return None
            stamp = verify_release_signature(self.public_keys, release["key_id"], expected_manifest.encode("ascii"),
                                             release["signature"].encode("ascii"))
            return ":".join(map(str, stamp))
        except (ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _signing_key(db, key_id):
        return db.execute("SELECT stamp, revoked_at FROM signing_key WHERE id = ?", (key_id,)).fetchone()

    @staticmethod
    def _mark_key_revoked(db, key_id, timestamp):
        updated = db.execute("UPDATE signing_key SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                             (timestamp, key_id))
        if updated.rowcount:
            db.execute("UPDATE release SET generation = generation + 1 WHERE key_id = ?", (key_id,))
            deleted = db.execute("DELETE FROM bootstrap WHERE sha IN (SELECT sha FROM release WHERE key_id = ?)",
                                 (key_id,))
            db.bootstrap_changed |= bool(deleted.rowcount)

    def _observe_key_directory(self, db):
        if db.key_directory_checked:
            return
        db.key_directory_checked = True
        saved = db.execute("SELECT stamp FROM key_directory WHERE id = 1").fetchone()
        previous = json.loads(saved["stamp"]) if saved else None
        try:
            info = self.public_keys.stat()
            current = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
        except OSError:
            current = None
        # A directory rename changes ctime without changing its entries (mtime).
        # Ordinary edits to the entries are handled by each key's own file stamp.
        if current is None or previous and (
            current[:2] != previous[:2] or current[2] == previous[2] and current[3] != previous[3]
        ):
            for row in db.execute("SELECT id FROM signing_key WHERE revoked_at IS NULL").fetchall():
                self._mark_key_revoked(db, row["id"], self.clock())
                db.revocations.add(row["id"])
        if current is not None and current != previous:
            db.execute("INSERT OR REPLACE INTO key_directory (id, stamp) VALUES (1, ?)", (json.dumps(current),))

    def _approved_key_stamp(self, db, key_id):
        self._observe_key_directory(db)
        key = self._signing_key(db, key_id)
        if not key or key["revoked_at"] is not None:
            return None
        try:
            stamp = ":".join(map(str, signing_key_stamp(self.public_keys, key_id)))
            if stamp == key["stamp"]:
                return stamp
        except (ValueError, OSError):
            pass
        self._mark_key_revoked(db, key_id, self.clock())
        db.revocations.add(key_id)
        return None

    def _trusted(self, db, release):
        return (self._key_trusted(db, release) and release["board_verified"] == BOARD_VALIDATION_VERSION
                and not release["admin_revoked"])

    def _key_trusted(self, db, release):
        if not release:
            return False
        stamp = self._approved_key_stamp(db, release["key_id"])
        return stamp is not None and self._verified_stamp(release) == stamp

    def scan_revocations(self):
        with self._db() as db:
            for row in db.execute("SELECT id FROM signing_key WHERE revoked_at IS NULL").fetchall():
                self._approved_key_stamp(db, row["id"])
            return {row["sha"] for row in db.execute(
                "SELECT sha FROM release JOIN signing_key ON release.key_id = signing_key.id "
                "WHERE signing_key.revoked_at IS NOT NULL OR release.admin_revoked")}

    def release_trusted(self, sha):
        with self._db() as db:
            return self._trusted(db, self._release(db, sha))

    def reverify(self, sha):
        with self._db() as db:
            release = self._release(db, sha)
            if not self._key_trusted(db, release):
                raise ValueError("Release signature is invalid or its key is revoked")
            image = VerifiedImage(*self._image(release))
            try:
                if application_version(b"".join(iter(image.read_chunk, b"")), release["board"]) != release["version"]:
                    raise ValueError("ESP application version does not match the manifest")
            finally:
                image.close()
            if not self._key_trusted(db, release):
                raise ValueError("Signing key changed during verification")
            db.execute("UPDATE release SET board_verified = ?, admin_revoked = 0 WHERE sha = ?",
                       (BOARD_VALIDATION_VERSION, sha))
            for row in db.execute("SELECT id FROM device WHERE enabled AND COALESCE(pin, channel_sha) = ?", (sha,)):
                self._assign(db, row["id"])

    def reenable_key(self, key_id):
        if not KEY_ID.fullmatch(key_id):
            raise ValueError("Invalid key ID")
        with self._db() as db:
            if not self._signing_key(db, key_id):
                raise ValueError("Unknown key ID")
            if self._approved_key_stamp(db, key_id) is not None:
                return
            stamp = ":".join(map(str, signing_key_stamp(self.public_keys, key_id, validate=True)))
            db.execute("UPDATE signing_key SET stamp = ?, revoked_at = NULL WHERE id = ?", (stamp, key_id))
            for row in db.execute("SELECT device.id FROM device JOIN release ON COALESCE(pin, channel_sha) = release.sha "
                                  "WHERE device.enabled AND release.key_id = ?", (key_id,)).fetchall():
                self._assign(db, row["id"])
            if self._approved_key_stamp(db, key_id) != stamp:
                raise ValueError("Signing key changed during approval")

    def revoke(self, sha):
        with self._db() as db:
            if not self._release(db, sha):
                raise ValueError("Unknown release")
            db.execute("UPDATE release SET admin_revoked = 1, generation = generation + 1 "
                       "WHERE sha = ? AND NOT admin_revoked", (sha,))
            deleted = db.execute("DELETE FROM bootstrap WHERE sha = ?", (sha,))
            db.bootstrap_changed |= bool(deleted.rowcount)
            for row in db.execute("SELECT id FROM device WHERE sha = ?", (sha,)).fetchall():
                self._assign(db, row["id"])

    def _allowed_target(self, db, row, release, *, override=True):
        if not self._trusted(db, release):
            return False
        running = version_tuple(row["running"])
        return (running is not None and version_tuple(release["version"]) > running
                or override and row["downgrade_sha"] == release["sha256"])

    @staticmethod
    def _legacy_upgrade(running, target):
        version = version_tuple(running)
        return (version < target if version is not None
                else isinstance(running, str) and LEGACY_VERSION.fullmatch(running) is not None)

    def _assign(self, db, device):
        row = self._device(db, device)
        sha, assigned_as = None, None
        if row["enabled"] and row["enrollment_board"] == BOARD:
            target = row["pin"] or row["channel_sha"]
            if target and self._allowed_target(db, row, self._release(db, target)):
                sha = target
                assigned_as = "pin" if row["pin"] else row["channel"]
        if (sha, assigned_as) == (row["sha"], row["assigned_as"]):
            return
        now = self.clock()
        db.execute("DELETE FROM previous WHERE until <= ?", (now,))
        if row["sha"] and row["sha"] != sha:
            db.execute("INSERT OR REPLACE INTO previous VALUES (?, ?, ?)", (device, row["sha"], now + IMAGE_GRACE))
        db.execute("UPDATE device SET sha = ?, assigned_as = ?, assignment_id = ?, offer_now = 0 WHERE id = ?",
                   (sha, assigned_as, uuid.uuid4().hex if sha else None, device))

    def assignment(self, device, *, observed_version=None, observation=None, require_fresh=False, deadline=None):
        with self._db(deadline=deadline) as db:
            accepted = observation is not None and self._observe(db, device, observed_version, observation)
            row = self._device(db, device)
            if not row or not row["sha"]:
                return None
            if require_fresh:
                if observation is not None:
                    if not accepted or row["running"] is None:
                        return None
                elif row["boot_observed_at"] is None or not 0 <= self.clock() - row["boot_observed_at"] < BOOT_VERSION_TTL:
                    return None
            release = self._release(db, row["sha"])
            if not self._allowed_target(db, row, release):
                return None
            return dict(id=row["assignment_id"], channel=row["assigned_as"], manifest=release["manifest"],
                        signature=release["signature"], url=f"{PREFIX}/images/{row['sha']}.bin",
                        offer_now=bool(row["offer_now"]))

    def image_for(self, device, sha):
        with self._db() as db:
            row = self._device(db, device)
            assignment = self._image_assignment(db, row, sha)
            if assignment is None:
                return None
            release = self._release(db, sha)
            if self._allowed_target(db, row, release, override=row["sha"] == sha):
                return TransferGrant(sha, release["generation"], device, assignment=assignment), self._image(release)

    def _image_assignment(self, db, row, sha):
        if not row:
            return None
        if row["sha"] == sha:
            return "current", row["assignment_id"]
        previous = db.execute("SELECT until FROM previous WHERE device = ? AND sha = ? AND until > ?",
                              (row["id"], sha, self.clock())).fetchone()
        if previous:
            return "previous", previous["until"]

    def transfer_allowed(self, grant):
        if not self.known(grant.device):
            return False
        with self._db() as db:
            release = self._release(db, grant.sha)
            if not release or release["generation"] != grant.generation or not self._trusted(db, release):
                return False
            row = self._device(db, grant.device)
            if grant.digest is not None:
                arm = db.execute("SELECT * FROM bootstrap WHERE digest = ? AND until > ?",
                                 (grant.digest, self.clock())).fetchone()
                return bool(arm and arm["sha"] == grant.sha and self._bootstrap_allowed(db, row, release, arm))
            return (self._image_assignment(db, row, grant.sha) == grant.assignment
                    and self._allowed_target(db, row, release, override=row["sha"] == grant.sha))

    def _image(self, release):
        sha = release["sha256"]
        return self.images / f"{sha}.bin", release["size"], sha

    @staticmethod
    def _invalidate_bootstrap(db, device, running):
        deleted = db.execute("DELETE FROM bootstrap WHERE device = ? AND source_version IS NOT ?", (device, running))
        db.bootstrap_changed |= bool(deleted.rowcount)

    def invalidate_bootstrap(self, device, reported_version=None):
        with self._db() as db:
            running = reported_version if version_tuple(reported_version) is not None else None
            self._invalidate_bootstrap(db, device, running)

    def _observe(self, db, device, running, order, *, board=None, slot=None, legacy_post=False):
        if not isinstance(running, str) or not VERSION_LABEL.fullmatch(running):
            running = None
        db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
        if legacy_post:
            updated = db.execute("UPDATE device SET board = ?, running = ?, observation = ?, slot = ?, boot_observed_at = ? "
                                 "WHERE id = ? AND observation < ?",
                                 (board if board == BOARD else None, running, order,
                                  slot if slot in ("ota_0", "ota_1") else None,
                                  self.clock() if running is not None else None, device, order))
        else:
            updated = db.execute("UPDATE device SET boot_observed_at = CASE WHEN running IS ? THEN boot_observed_at END, "
                                 "running = ?, observation = ? WHERE id = ? AND observation < ?",
                                 (running, running, order, device, order))
        if updated.rowcount:
            self._invalidate_bootstrap(db, device, running)
            self._assign(db, device)
        return bool(updated.rowcount)

    def report(self, device, event):
        with self._db() as db:
            self._invalidate_bootstrap(db, device, event["running"])
            now = self.clock()
            db.execute("DELETE FROM event_id WHERE received <= ?", (now - DEDUPE_TTL,))
            seen = db.execute("INSERT OR IGNORE INTO event_id (device, id, received) VALUES (?, ?, ?)",
                              (device, event["event_id"], now))
            if not seen.rowcount:
                return
            db.execute("DELETE FROM event_id WHERE device = ? AND seq <= COALESCE(("
                       "SELECT seq FROM event_id WHERE device = ? ORDER BY seq DESC LIMIT 1 OFFSET ?), 0)",
                       (device, device, DEDUPE_LIMIT))
            db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
            db.execute("INSERT INTO event VALUES (?, ?, ?)", (device, now, json.dumps(event)))
            db.execute("DELETE FROM event WHERE device = ? AND rowid < COALESCE(("
                       "SELECT rowid FROM event WHERE device = ? ORDER BY rowid DESC LIMIT 1 OFFSET ?), 0)",
                       (device, device, HISTORY_LIMIT - 1))
            # Firmware schema 1 queues reports without a boot ID or a sequence number.
            # Any report on the flagged assignment (offered, declined, deferred, ...) means the robot has
            # acted on the offer-now request: a lost "offered" report must not make it ask again after "nem".
            db.execute("UPDATE device SET state = ?, "
                       "offer_now = CASE WHEN assignment_id = ? THEN 0 ELSE offer_now END WHERE id = ?",
                       (event["state"], event["assignment_id"], device))

    def legacy_post(self, device, board, running, slot, *, observation=None, deadline=None):
        order = self.next_observation() if observation is None else observation
        with self._db(deadline=deadline) as db:
            if not self._observe(db, device, running, order, board=board, slot=slot, legacy_post=True):
                return None
            if board != BOARD:
                return None
            arm = db.execute("SELECT * FROM bootstrap WHERE device = ? AND until > ?",
                             (device, self.clock())).fetchone()
            if arm:
                release = self._release(db, arm["sha"])
                if not self._bootstrap_allowed(db, self._device(db, device), release, arm):
                    return None
                token = self._token(device, arm["salt"])
                digest = self._digest(token)
                if digest != arm["digest"]:
                    # A regenerated server auth key can issue a fresh URL for the same arm.
                    db.execute("UPDATE bootstrap SET digest = ? WHERE device = ?", (digest, device))
                    db.bootstrap_changed = True
                return dict(version=release["version"], force=1,
                            url=f"{self.public_origin}{BOOTSTRAP_PREFIX}{token}.bin")
        return None

    def _token(self, device, salt):
        key = self.config["server"]["auth_key"].encode("utf-8")
        raw = hmac.digest(key, b"mikrobi-bootstrap-v1\0" + salt + device.encode(), "sha256")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode("ascii")).digest()

    def _bootstrap_allowed(self, db, row, release, arm):
        return (row and row["board"] == BOARD and row["running"] == arm["source_version"]
                and release and release["version"] == BOOTSTRAP_VERSION and self._trusted(db, release)
                and self._legacy_upgrade(row["running"], version_tuple(BOOTSTRAP_VERSION)))

    def _lookup_bootstrap(self, db, digest):
        if digest in self._bootstrap_accounting_pending:
            return None
        arm = db.execute("SELECT * FROM bootstrap WHERE digest = ? AND until > ?",
                         (digest, self.clock())).fetchone()
        if (not arm or not self.known(arm["device"])
                or arm["downloads"] + self._inflight.get(digest, 0) >= BOOTSTRAP_DOWNLOADS):
            return None
        row = self._device(db, arm["device"])
        release = self._release(db, arm["sha"])
        if self._bootstrap_allowed(db, row, release, arm):
            return TransferGrant(arm["sha"], release["generation"], arm["device"], digest=digest), self._image(release)

    def bootstrap_valid(self, token):
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            return False
        digest = self._digest(token)
        try:
            self._commit_bootstrap_accounting(digest)
        except sqlite3.Error:
            return False
        with self._db() as db:
            return self._lookup_bootstrap(db, digest) is not None

    def bootstrap_candidate(self, token):
        """Fast rejection after the HTTP token shape check. A hit still requires database validation."""
        until = self._bootstrap_index.get(self._digest(token))
        return until is not None and until > self.clock()

    def reserve_bootstrap(self, token):
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            return None
        digest = self._digest(token)
        with self._lock:
            with self._db() as db:
                reservation = self._lookup_bootstrap(db, digest)
            if reservation:
                self._inflight[digest] = self._inflight.get(digest, 0) + 1
            return reservation

    def finish_bootstrap(self, digest, success):
        with self._lock:
            if success:
                pending = self._bootstrap_accounting_pending
                pending[digest] = pending.get(digest, 0) + 1
            if self._inflight[digest] == 1:
                del self._inflight[digest]
            else:
                self._inflight[digest] -= 1
        if not success:
            return True
        for delay in (0, 0.01, 0.02):
            if delay:
                time.sleep(delay)
            try:
                self._commit_bootstrap_accounting(digest)
            except sqlite3.Error:
                continue
            return True
        return False

    def _commit_bootstrap_accounting(self, digest):
        with self._lock:
            pending = self._bootstrap_accounting_pending.get(digest)
            if not pending:
                return
            with self._db(timeout=0.1) as db:
                updated = db.execute("UPDATE bootstrap SET downloads = downloads + ? WHERE digest = ?",
                                     (pending, digest))
                db.execute("DELETE FROM bootstrap WHERE digest = ? AND downloads >= ?", (digest, BOOTSTRAP_DOWNLOADS))
                db.bootstrap_changed |= bool(updated.rowcount)
            self._bootstrap_accounting_pending.pop(digest, None)

    def bootstrap(self, device, sha):
        with self._db() as db:
            if sha is None:
                db.execute("DELETE FROM bootstrap WHERE device = ?", (device,))
                db.bootstrap_changed = True
                return
            row = self._device(db, device)
            release = self._release(db, sha)
            if (not row or row["board"] != BOARD or not self._trusted(db, release)
                    or release["version"] != BOOTSTRAP_VERSION
                    or not self._legacy_upgrade(row["running"], version_tuple(BOOTSTRAP_VERSION))):
                raise ValueError("Device or release is ineligible for bootstrap")
            salt = secrets.token_bytes(32)
            digest = self._digest(self._token(device, salt))
            db.execute("INSERT OR REPLACE INTO bootstrap (device, sha, salt, digest, until, downloads, source_version) "
                       "VALUES (?, ?, ?, ?, ?, 0, ?)",
                       (device, sha, salt, digest, self.clock() + BOOTSTRAP_TTL, row["running"]))
            db.bootstrap_changed = True

    def policy(self, device, enabled, channel, pin, board=BOARD, allow_downgrade=False):
        if type(enabled) is not bool or type(allow_downgrade) is not bool or channel not in CHANNELS or board != BOARD:
            raise ValueError("Invalid policy")
        with self._db() as db:
            if pin is not None and not self._trusted(db, self._release(db, pin)):
                raise ValueError("Release is unavailable")
            channel_sha = self._channel(db, board, channel)
            target = pin or channel_sha
            if allow_downgrade and (not enabled or not self._trusted(db, self._release(db, target))):
                raise ValueError("A downgrade override requires a trusted release")
            db.execute("INSERT OR IGNORE INTO device (id) VALUES (?)", (device,))
            db.execute("UPDATE device SET enabled = ?, enrollment_board = ?, channel = ?, pin = ?, channel_sha = ?, "
                       "downgrade_sha = ? WHERE id = ?",
                       (enabled, board, channel, pin, channel_sha, target if allow_downgrade else None, device))
            self._assign(db, device)

    def update_status(self, device):
        """Read-only summary for the robot's voice tool. Never changes an assignment."""
        with self._db() as db:
            row = self._device(db, device)
            if not row:
                return dict(running=None, available=None, state=None)
            release = self._release(db, row["sha"]) if row["sha"] else None
            available = release["version"] if release and self._allowed_target(db, row, release) else None
            return dict(running=row["running"], available=available, state=row["state"],
                        downgrade=bool(available and row["downgrade_sha"] == row["sha"]))

    def cancel_offer_now(self, device):
        with self._db() as db:
            db.execute("UPDATE device SET offer_now = 0 WHERE id = ?", (device,))

    def offer_now(self, device):
        with self._db() as db:
            row = self._device(db, device)
            if not row or not self._allowed_target(db, row, self._release(db, row["sha"])):
                raise ValueError("No eligible assignment")
            db.execute("UPDATE device SET offer_now = 1 WHERE id = ?", (device,))

    def _channel_preview(self, db, board, channel, sha):
        if board != BOARD or channel not in CHANNELS or sha is not None and not self._trusted(db, self._release(db, sha)):
            raise ValueError("Invalid channel selection")
        current = self._channel(db, board, channel)
        release = self._release(db, sha)
        affected = []
        for row in db.execute("SELECT * FROM device WHERE enabled AND enrollment_board = ? "
                              "AND channel = ? AND pin IS NULL ORDER BY id", (board, channel)):
            allowed = self._allowed_target(db, row, release)
            planned = (sha, channel) if allowed else (None, None)
            if (row["channel_sha"] != sha or (row["sha"], row["assigned_as"]) != planned) and self.known(row["id"]):
                affected.append(row["id"])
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
                db.execute("UPDATE device SET downgrade_sha = NULL WHERE id = ? AND downgrade_sha IS NOT ?",
                           (device, sha))
                db.execute("UPDATE device SET channel_sha = ? WHERE id = ?", (sha, device))
                self._assign(db, device)

    def view(self):
        with self._db() as db:
            now = self.clock()
            roster = (households._data(self.config) or {}).get("devices", {})
            releases = [self._release(db, row["sha"]) for row in db.execute("SELECT sha FROM release")]
            release_by_sha = {release["sha256"]: release for release in releases}
            keys = {row["id"]: self._approved_key_stamp(db, row["id"])
                    for row in db.execute("SELECT id FROM signing_key ORDER BY id").fetchall()}
            for release in releases:
                stamp = keys.get(release["key_id"])
                release["key_revoked"] = stamp is None
                if stamp is not None and self._verified_stamp(release) != stamp:
                    release["signature_invalid"] = True
            bootstrap_ready = any(release["version"] == BOOTSTRAP_VERSION and not release["key_revoked"]
                                  and not release.get("signature_invalid") and not release["admin_revoked"]
                                  and release["board_verified"] == BOARD_VALIDATION_VERSION for release in releases)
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
                row["bootstrap_eligible"] = (bootstrap_ready and row.get("board") == BOARD
                                              and self._legacy_upgrade(row.get("running"), version_tuple(BOOTSTRAP_VERSION)))
                row["assignment_eligible"] = bool(row.get("sha") and self._allowed_target(db, row, release_by_sha.get(row["sha"])))
                row["history"] = [dict(json.loads(event["data"]), received_at=event["received"]) for event in db.execute(
                    "SELECT received, data FROM event WHERE device = ? ORDER BY rowid DESC", (device,))]
                devices[device] = row
            for release in releases:
                release.pop("generation")
                release["admin_revoked"] = bool(release["admin_revoked"])
                release["board_verified"] = release["board_verified"] == BOARD_VALIDATION_VERSION
            return dict(enabled=True, boards=[BOARD], bootstrap_version=BOOTSTRAP_VERSION,
                        signing_keys=[dict(id=key_id, revoked=stamp is None) for key_id, stamp in keys.items()],
                        releases=sorted(releases, key=lambda r: version_tuple(r["version"]),
                                                                     reverse=True), devices=devices,
                        channels={BOARD: {channel: self._channel(db, BOARD, channel) for channel in CHANNELS}})
