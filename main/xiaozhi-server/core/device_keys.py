"""Private device key storage and the offline provisioning CLI."""

import argparse
import base64
import hashlib
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from core.households import normalize

DEFAULT_PATH = "data/device_keys.yaml"
_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


class KeyStoreError(Exception):
    """An error whose message is safe for the provisioning console."""


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_key(value: str) -> bytes:
    if not isinstance(value, str) or not _KEY_PATTERN.fullmatch(value):
        raise KeyStoreError("expected an unpadded base64url 32-byte key")
    key = base64.urlsafe_b64decode(value + "=")
    if b64url(key) != value:
        raise KeyStoreError("expected an unpadded base64url 32-byte key")
    return key


def fingerprint(key: bytes, *, full=False) -> str:
    digest = hashlib.sha256(key).hexdigest()
    return digest if full else digest[:8]


def key_path(auth_config) -> str:
    return auth_config.get("device_keys_file", DEFAULT_PATH)


def device_name(value) -> str:
    if not isinstance(value, str):
        raise KeyStoreError("invalid device id")
    name = normalize(value)
    if not name or not name.isprintable() or "|" in name:
        raise KeyStoreError("invalid device id")
    if name.startswith("demo:"):
        raise KeyStoreError("demo device ids are reserved")
    return name


@dataclass(frozen=True)
class DeviceKey:
    key: bytes = field(repr=False)
    created: str
    require: bool


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise KeyStoreError("duplicate key store field")
        return mapping


def _read_store(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise KeyStoreError("key store must be a regular file with mode 0600")
        document = yaml.load(stream, Loader=_UniqueLoader)

    if not isinstance(document, dict) or not isinstance(document.get("devices"), dict):
        raise KeyStoreError("invalid key store")
    records = {}
    for raw_id, entry in document["devices"].items():
        name = device_name(raw_id)
        if name in records or not isinstance(entry, dict):
            raise KeyStoreError("invalid device entry")
        created = entry.get("created")
        require = entry.get("require", False)
        if not isinstance(created, str) or not _UTC_TIMESTAMP.fullmatch(created) or type(require) is not bool:
            raise KeyStoreError("invalid device metadata")
        records[name] = DeviceKey(decode_key(entry.get("key")), created, require)
    return records


@dataclass(frozen=True)
class _StoreSnapshot:
    version: tuple = ()
    bad_mtime: tuple = ()
    records: dict[str, DeviceKey] | None = field(default=None, repr=False)
    revoked_required: frozenset = frozenset()


class DeviceKeyStore:
    """Reload on file changes and retain the last good snapshot for each path."""

    def __init__(self):
        self._lock = threading.Lock()
        self._snapshots = {}

    def snapshot(self, path, *, require_store=False):
        """Memory only. None means unavailable, including before startup."""
        if not isinstance(path, (str, Path)):
            return None
        snapshot = self._snapshots.get(path)
        if snapshot and snapshot.records is not None and (snapshot.version or not require_store):
            return snapshot

    def refresh(self, path, logger, *, require_store=False):
        """Serialize writers only. Readers keep the old snapshot during disk I/O."""
        if not isinstance(path, (str, Path)):
            path = None
        with self._lock:
            previous = self._snapshots.get(path, _StoreSnapshot())
            version = (None,)
            try:
                info = os.lstat(path)
                version = (info.st_mtime_ns, info.st_size, info.st_dev, info.st_ino, info.st_ctime_ns)
                if previous.version == version:
                    return
                records = _read_store(path)
            except FileNotFoundError:
                # Only a missing file at stat time is an empty, unprovisioned store.
                if version == (None,) and not previous.version and not require_store:
                    self._snapshots[path] = _StoreSnapshot(records={})
                    return
            except Exception:
                # YAML errors can contain keys. Never log exception text.
                pass
            else:
                # A still-valid vision JWT must not become a legacy credential on revocation.
                strict = {name for name, entry in (previous.records or {}).items() if entry.require}
                revoked = (previous.revoked_required | strict).difference(records)
                self._snapshots[path] = _StoreSnapshot(version, records=records, revoked_required=revoked)
                return

            if previous.bad_mtime != version[:1]:
                logger.error("device auth: could not load device key store")
            # Only a successfully validated file qualifies as a fallback.
            records = previous.records if previous.version else None
            self._snapshots[path] = _StoreSnapshot(previous.version, version[:1], records, previous.revoked_required)


@contextmanager
def _locked_store(path):
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            records = _read_store(path)
        except FileNotFoundError:
            records = {}
        yield records


def _write_store(path, records):
    document = {"devices": {
        name: {"key": b64url(record.key), "created": record.created, "require": record.require}
        for name, record in records.items()
    }}
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".device-keys-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            yaml.safe_dump(document, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _key_output(path, key):
    if path is None:
        yield
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(b64url(key) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        yield
    except BaseException:
        path.unlink()
        raise


class _ProvisioningParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "device keys: invalid arguments (see --help)\n")


def main(argv=None):
    parser = _ProvisioningParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=Path(DEFAULT_PATH), help="device key store path")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("id")
    add.add_argument("--require", action="store_true")
    output = add.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path)
    output.add_argument("--print", action="store_true", dest="print_key")
    import_key = commands.add_parser("import")
    import_key.add_argument("id")
    import_key.add_argument("--require", action="store_true")
    commands.add_parser("revoke").add_argument("id")
    require = commands.add_parser("require")
    require.add_argument("id")
    require.add_argument("state", choices=("on", "off"))
    commands.add_parser("list")
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            try:
                records = _read_store(args.file)
            except FileNotFoundError:
                return 0
            for name, record in sorted(records.items()):
                print(f"{name}\t{record.created}\t{str(record.require).lower()}\t{fingerprint(record.key)}")
            return 0

        name = device_name(args.id)
        if args.command == "import":
            if sys.stdin.isatty():
                raise KeyStoreError("redirect the key from a file or pipe")
            key = decode_key(sys.stdin.read(46).removesuffix("\n").removesuffix("\r"))
        with _locked_store(args.file) as records:
            previous = records.get(name)
            if args.command == "add":
                if previous is not None:
                    raise KeyStoreError("device already has a key")
                if args.out is not None and args.out.resolve() == args.file.resolve():
                    raise KeyStoreError("output must be separate from the key store")
                key = secrets.token_bytes(32)
                with _key_output(args.out, key):
                    records[name] = DeviceKey(key, _created_now(), args.require)
                    _write_store(args.file, records)
            else:
                if args.command == "import":
                    strict = args.require or (previous is not None and previous.require)
                    records[name] = DeviceKey(key, _created_now(), strict)
                elif previous is None:
                    raise KeyStoreError("device has no key")
                elif args.command == "require":
                    records[name] = DeviceKey(previous.key, previous.created, args.state == "on")
                else:
                    del records[name]
                _write_store(args.file, records)
        if args.command == "add" and args.print_key:
            print(b64url(key))
        return 0
    except KeyStoreError as error:
        print(f"device keys: {error}", file=sys.stderr)
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        print("device keys: could not read or write a key file", file=sys.stderr)
    return 1


def _created_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    raise SystemExit(main())
