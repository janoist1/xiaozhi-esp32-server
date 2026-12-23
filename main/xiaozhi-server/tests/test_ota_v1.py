"""Offline OTA tests. Dispatch requests through aiohttp without opening a socket."""

import asyncio
import base64
import hashlib
import io
import importlib.util
import json
from pathlib import Path
from queue import Queue
from urllib.parse import urlsplit
import secrets
import sqlite3
import struct
import sys
import tarfile
import threading
import time
import unicodedata
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
import yaml
from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from core import device_auth
from core.admin.server import create_app
from core.ota import consent, create_ota
from core.ota.http import OtaHttp, PREFIX
from core.ota.release import BOARD, MAX_BUNDLE, verify_bundle
from core.ota.store import (
    BOOTSTRAP_TTL, BOOTSTRAP_VERSION, BOOT_VERSION_TTL, DEDUPE_LIMIT, DEDUPE_TTL,
    HISTORY_LIMIT, IMAGE_GRACE, OtaDeadline, OtaStore,
)
from core.ota.workers import MAX_PENDING

DEVICE = "aa:bb:cc:dd:ee:ff"
OTHER = "aa:bb:cc:dd:ee:01"
KEY = bytes(range(32))
GUARD = {"X-Robi-Admin": "1"}


BOARD_MARKER = b"MIKROBI-BOARD-ID/1="


def app_image(version="2.6.37", *, project=b"xiaozhi", chip=9, suffix=b"", board=BOARD.encode(), address=0x3C260020):
    header = bytearray(24)
    header[:2] = b"\xe9\x01"
    header[12:14] = chip.to_bytes(2, "little")
    header[23] = 1
    descriptor = bytearray(256)
    descriptor[:4] = b"\x32\x54\xcd\xab"
    descriptor[16:16 + len(version)] = version.encode()
    descriptor[48:48 + len(project)] = project
    marker = BOARD_MARKER + board + b"\0" if board is not None else b""
    segment = descriptor + marker + suffix
    segment.extend(bytes(-len(segment) % 4))
    image = header + struct.pack("<II", address, len(segment)) + segment
    checksum = 0xEF
    for byte in segment:
        checksum ^= byte
    image.extend(bytes(15 - (len(image) % 16)))
    image.append(checksum)
    return bytes(image) + hashlib.sha256(image).digest()


def tar(members):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, value in members.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            archive.addfile(entry, io.BytesIO(value))
    return output.getvalue()


@pytest.fixture
def offline_logging(monkeypatch):
    from config import logger
    from loguru import logger as sink

    monkeypatch.setattr(logger, "setup_logging", lambda *args, **kwargs: sink)
    from core.api import base_handler
    monkeypatch.setattr(base_handler, "setup_logging", lambda *args, **kwargs: sink)


@pytest_asyncio.fixture
async def environment(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    allowlist = tmp_path / "allowlist"
    allowlist.write_text(f"{DEVICE}\n{OTHER}\n")
    keys = tmp_path / "device-keys.yaml"
    keys.write_text(yaml.safe_dump({"devices": {device: {
        "key": device_auth.b64url(KEY), "require": False, "created": "2026-12-21T12:00:00Z",
    } for device in (DEVICE, OTHER)}}))
    keys.chmod(0o600)
    public = tmp_path / "public"
    public.mkdir()
    key = ec.generate_private_key(ec.SECP256R1())
    (public / "release-1.pem").write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ))
    config = {"ota": {"enabled": True, "public_keys_dir": str(public)},
              "log": {"data_dir": str(tmp_path)},
              "server": {"auth_key": "test-auth-key", "auth": {
                  "known_devices_file": str(allowlist), "device_keys_file": str(keys),
                  "device_auth": {"mode": "grace"},
              }}}
    # Startup primes the in-memory key store before either listener accepts requests.
    watcher = await device_auth.device_auth.start(config)
    watcher.cancel()
    await asyncio.gather(watcher, return_exceptions=True)
    clock = SimpleNamespace(now=10000)
    store = OtaStore(config, clock=lambda: clock.now)

    def signed(version="2.6.37", *, board=BOARD, image=None, fields=None, key_id="release-1"):
        image = image if image is not None else app_image(version)
        sha = hashlib.sha256(image).hexdigest()
        manifest = ["mikrobi-ota-v1", key_id, board, version, str(len(image)), sha]
        for index, value in (fields or {}).items():
            manifest[index] = value
        exact = "\n".join(manifest).encode()
        der = key.sign(exact, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der)
        sig = base64.urlsafe_b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).rstrip(b"=")
        metadata = dict(key_id=key_id, board=board, version=version, size=len(image), sha256=sha,
                        signature=sig.decode())
        return {"app.bin": image, "manifest.txt": exact, "signature.b64u": sig + b"\n",
                "release.json": json.dumps(metadata).encode()}, sha

    return SimpleNamespace(config=config, store=store, clock=clock, public=public, signed=signed)


@pytest.mark.parametrize("line,value", [
    (0, "mikrobi-ota-v2"), (1, "other-key"), (2, "other-board"), (3, "2.6.38"),
    (4, "1"), (5, "a" * 64),
])
def test_manifest_tamper(environment, line, value):
    files, _ = environment.signed()
    lines = files["manifest.txt"].decode().split("\n")
    lines[line] = value
    files["manifest.txt"] = "\n".join(lines).encode()
    files.pop("release.json")
    with pytest.raises(ValueError):
        verify_bundle(tar(files), environment.public)


@pytest.mark.parametrize("fields", [
    {2: "other-board"}, {3: "2.06.37"}, {3: "65536.0.0"}, {3: "2.6.37-rc1"},
    {3: "+2.6.37"}, {4: "001"}, {4: "4194305"}, {5: "F" * 64},
])
def test_even_signed_malformed_manifest_is_rejected(environment, fields):
    files, _ = environment.signed(fields=fields)
    files.pop("release.json")
    with pytest.raises(ValueError):
        verify_bundle(tar(files), environment.public)


def test_bundle_contents_and_immutability(environment):
    files, sha = environment.signed()
    store = environment.store
    signature = files["signature.b64u"]
    replacement = b"A" if signature[:1] != b"A" else b"B"
    for name, corrupted in [
        ("app.bin", files["app.bin"] + b"b"), ("manifest.txt", files["manifest.txt"] + b"\n"),
        ("signature.b64u", replacement + signature[1:]), ("release.json", b"{}"),
        ("../app.bin", b"bad"),
    ]:
        with pytest.raises(ValueError):
            store.upload(tar({**files, name: corrupted}))
    release = store.upload(tar(files))
    path = store.images / f"{sha}.bin"
    assert path.read_bytes() == files["app.bin"]
    assert store.upload(tar(files)) == release
    other_files, _ = environment.signed(image=app_image(suffix=b"different!!!"))
    with pytest.raises(ValueError):
        store.upload(tar(other_files))
    assert OtaStore(environment.config).view()["releases"] == [{**release, "key_revoked": False, "admin_revoked": False, "board_verified": True}]
    assert store.assignment(DEVICE) is None


@pytest.mark.parametrize(("text", "expected"), [
    *((phrase, "yes") for phrase in sorted(consent.YES)),
    *((phrase, "no") for phrase in sorted(consent.NO)),
    (" „IGEN   KÉRLEK!” ", "yes"), ("Igen, kérlek.", "yes"), ("Nem, kérem.", "no"), (unicodedata.normalize("NFD", "később"), "no"),
    ({"content": "Igen."}, "yes"), ("igen, de később", "unclear"), ("i.g.e.n", "unclear"),
    ("persze hogy nem", "unclear"), ("", "unclear"), (None, "unclear"),
])
def test_classifier(text, expected):
    assert consent.classify(text) == expected


def headers(path, device=DEVICE):
    timestamp = int(time.time())
    nonce = secrets.token_hex(16)
    signature = device_auth.sign(KEY, "http:" + path, device, "test-client", timestamp, nonce)
    return {"Device-Id": device, "Client-Id": "test-client",
            "Device-Auth": f"v1 ts={timestamp} nonce={nonce} sig={signature}"}


async def request(app, method, path, *, headers=None, raw=None, data=None, remote="127.0.0.1", on_chunk=None):
    headers = dict(headers or {})
    if data is not None:
        raw = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    mock = make_mocked_request(method, path, headers=headers, app=app)
    stream = StreamReader(mock.protocol, limit=MAX_BUNDLE + 8192)
    stream.feed_data(raw or b"")
    stream.feed_eof()
    writer = Mock(write=AsyncMock(side_effect=on_chunk), write_headers=AsyncMock(), write_eof=AsyncMock())
    req = make_mocked_request(method, path, headers=headers, payload=stream, app=app,
                              writer=writer).clone(remote=remote)
    try:
        response = await app._handle(req)
    except web.HTTPException as exc:
        return exc
    if not isinstance(response, web.Response):
        response.test_chunks = [call.args[0] for call in writer.write.await_args_list]
    return response


def public_app(environment):
    app = web.Application()
    handler = OtaHttp(environment.config, environment.store)
    handler.register(app)
    app.freeze()
    return app, handler


def report(**updates):
    return {"schema": 1, "event_id": str(uuid.uuid4()), "assignment_id": None, "running": "2.6.36",
            "slot": "ota_0", "target": "2.6.37", "state": "offered", "reason": None, "progress": None, **updates}


@pytest.mark.asyncio
async def test_auth_assignment_and_report(environment):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    app, _ = public_app(environment)
    check, update = PREFIX + "/check", PREFIX + "/report"
    path = PREFIX + f"/images/{sha}.bin"
    unsigned = {"Device-Id": DEVICE, "Client-Id": "test-client", "Authorization": "Bearer legacy"}
    for method, endpoint in (("GET", check), ("GET", path), ("POST", update)):
        assert (await request(app, method, endpoint)).status == 401
        assert (await request(app, method, endpoint, headers=unsigned)).status == 401

    proof = headers(check)
    response = await request(app, "GET", check + "?unused=1", headers=proof)
    assert json.loads(response.text) == {"schema": 1, "assignment": None}
    assert (await request(app, "GET", check, headers=proof)).status == 401
    assert (await request(app, "GET", path, headers=headers(path))).status == 404

    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.offer_now(DEVICE)
    response = await request(app, "GET", check, headers=headers(check))
    assignment = json.loads(response.text)["assignment"]
    assert assignment == {"id": assignment["id"], "channel": "pin", "url": path,
                          "manifest": files["manifest.txt"].decode(), "offer_now": True,
                          "signature": files["signature.b64u"].decode().strip()}
    response = await request(app, "GET", path, headers=headers(path))
    assert b"".join(response.test_chunks) == files["app.bin"]
    assert response.content_type == "application/octet-stream"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.content_length == len(files["app.bin"])
    assert (await request(app, "GET", path, headers={**headers(path), "Range": "bytes=0-1"})).status == 416
    wrong = PREFIX + "/images/" + "f" * 64 + ".bin"
    assert (await request(app, "GET", wrong, headers=headers(wrong))).status == 404
    assert (await request(app, "GET", path, headers=headers(path, OTHER))).status == 404

    event = report(assignment_id=assignment["id"])
    bad = {**event, "progress": True}
    assert (await request(app, "POST", update, headers=headers(update), data=bad)).status == 400
    for _ in range(2):
        response = await request(app, "POST", update, headers=headers(update), data=event)
        assert response.status == 200 and json.loads(response.text) == {"ok": True}
    assert not store.assignment(DEVICE)["offer_now"]
    assert len(store.view()["devices"][DEVICE]["history"]) == 1

    store.policy(DEVICE, False, "stable", None)
    environment.clock.now += IMAGE_GRACE - 1
    assert (await request(app, "GET", path, headers=headers(path))).status == 200
    environment.clock.now += 1
    assert (await request(app, "GET", path, headers=headers(path))).status == 404

    allowlist = store.root.parent / "allowlist"
    allowlist.write_text(f"{DEVICE}\n")
    for mode in ("grace", "enforce"):
        environment.config["server"]["auth"]["device_auth"]["mode"] = mode
        refused = await request(app, "GET", check, headers=headers(check, OTHER))
        missing = await request(app, "GET", check, headers=unsigned)
        assert refused.status == missing.status == 401
        assert refused.body == missing.body

    environment.config["server"]["auth"]["device_auth"]["mode"] = "off"
    assert (await request(app, "GET", check, headers=headers(check))).status == 401


def test_history_is_bounded_and_stale_duplicate_cannot_change_status(environment):
    store = environment.store
    store.legacy_post(DEVICE, BOARD, "2.6.37", "ota_1")
    original = report(state="downloading")
    store.report(DEVICE, original)
    for _ in range(HISTORY_LIMIT):
        store.report(DEVICE, report(state="healthy", running="2.6.37"))
    store.report(DEVICE, original)
    result = store.view()["devices"][DEVICE]
    assert len(result["history"]) == HISTORY_LIMIT
    assert result["running"] == "2.6.37" and result["state"] == "healthy"


@pytest.mark.asyncio
async def test_bootstrap_lifecycle(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed("2.6.36")
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")
    app, handler = public_app(environment)
    send = AsyncMock(wraps=handler._send_image)
    monkeypatch.setattr(handler, "_send_image", send)

    def arm():
        store.bootstrap(DEVICE, sha)
        firmware = store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")
        assert firmware["force"] == 1 and firmware["version"] == "2.6.36"
        assert store.legacy_post(OTHER, BOARD, "2.6.0-r35b", "ota_0") is None
        return firmware["url"].removeprefix("https://mikrobi.istvan.io")

    path = arm()
    for _ in range(3):
        response = await request(app, "GET", path)
        assert response.status == 200 and response.content_length == len(files["app.bin"])
        assert b"".join(response.test_chunks) == files["app.bin"]
    assert (await request(app, "GET", path)).status == 404
    assert store.view()["devices"][DEVICE]["bootstrap"] is None
    path = arm()
    send.side_effect = ConnectionError
    await request(app, "GET", path)
    assert store.view()["devices"][DEVICE]["bootstrap"]["downloads"] == 0
    send.side_effect = None
    environment.clock.now += BOOTSTRAP_TTL
    assert (await request(app, "GET", path)).status == 404
    path = arm()
    store.bootstrap(DEVICE, None)
    assert (await request(app, "GET", path)).status == 404
    path = arm()
    assert store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0") is None
    assert store.view()["devices"][DEVICE]["bootstrap"] is None
    assert (await request(app, "GET", path, remote="198.51.100.2")).status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["transient snapshot", "persistent commit"])
async def test_bootstrap_completion_retries_and_blocks_a_fourth_download(environment, monkeypatch, fault):
    from core.ota import store as ota_store

    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    token = path.rsplit("/", 1)[-1].removesuffix(".bin")
    app, handler = public_app(environment)
    for _ in range(2):
        assert (await request(app, "GET", path)).status == 200

    attempts = []
    if fault == "transient snapshot":
        read_index = store._read_bootstrap_index

        def fail_once(db):
            attempts.append(threading.current_thread().name)
            if len(attempts) == 1:
                raise sqlite3.OperationalError("snapshot failed")
            return read_index(db)

        monkeypatch.setattr(store, "_read_bootstrap_index", fail_once)
    else:
        fail_commit = True

        class FailedCommit(ota_store._StoreDB):
            def __exit__(self, exc_type, exc_value, traceback):
                if exc_type is None and self.bootstrap_changed:
                    attempts.append(threading.current_thread().name)
                    if fail_commit:
                        self.rollback()
                        raise sqlite3.OperationalError("commit failed")
                return super().__exit__(exc_type, exc_value, traceback)

        monkeypatch.setattr(ota_store, "_StoreDB", FailedCommit)

    response = await request(app, "GET", path)
    assert response.status == 200 and b"".join(response.test_chunks) == files["app.bin"]
    assert handler._transfers == 0 and not store._inflight
    assert all(name.startswith("ota-bootstrap") for name in attempts)
    if fault == "transient snapshot":
        assert len(attempts) == 2
    else:
        assert len(attempts) == 3
        assert store.view()["devices"][DEVICE]["bootstrap"]["downloads"] == 2
        assert store.bootstrap_candidate(token)
        assert store.reserve_bootstrap(token) is None
        assert (await request(app, "GET", path)).status == 404
        assert len(attempts) == 4
        fail_commit = False

    # A later preflight can commit the pending count and retires the exhausted arm.
    assert (await request(app, "GET", path)).status == 404
    assert not store.bootstrap_candidate(token)
    assert store.view()["devices"][DEVICE]["bootstrap"] is None
    await handler._close(app)


def test_bootstrap_reservation_checks_persisted_download_count(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    url = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"]
    token = url.rsplit("/", 1)[-1].removesuffix(".bin")
    with store._db() as db:
        db.execute("UPDATE bootstrap SET downloads = 3 WHERE device = ?", (DEVICE,))
    assert store.bootstrap_candidate(token)
    assert store.reserve_bootstrap(token) is None


def multipart(blob):
    boundary = "ota-test-boundary"
    raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"bundle\"; filename=\"release.tar\"\r\n"
           "Content-Type: application/x-tar\r\n\r\n").encode() + blob + f"\r\n--{boundary}--\r\n".encode()
    return {"Content-Type": f"multipart/form-data; boundary={boundary}"}, raw


@pytest.mark.asyncio
async def test_admin_upload_policy_and_confirmation(environment):
    store = environment.store
    files, sha = environment.signed()
    app = create_app(None, ota=store)
    app.freeze()
    upload = "/api/ota/releases"
    mime, raw = multipart(tar(files))
    assert (await request(app, "POST", upload, headers=mime, raw=raw)).status == 403
    assert (await request(app, "POST", upload, headers={**GUARD, **mime}, raw=raw, remote="192.0.2.1")).status == 403
    assert (await request(app, "POST", upload, headers=GUARD, data={})).status == 415
    oversized, raw_large = multipart(b"x" * (MAX_BUNDLE + 1))
    assert (await request(app, "POST", upload, headers={**GUARD, **oversized}, raw=raw_large)).status == 413
    assert (await request(app, "POST", upload, headers={**GUARD, **mime}, raw=raw)).status == 200
    assert store.assignment(DEVICE) is None
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.legacy_post(OTHER, BOARD, "2.6.36", "ota_1")
    policy = f"/api/ota/devices/{DEVICE}/policy"
    value = {"enabled": True, "channel": "stable", "pin": None}
    channel = "/api/ota/channel"
    selection = {"board": BOARD, "channel": "stable", "sha": sha}
    preview = json.loads((await request(app, "POST", channel, headers=GUARD, data=selection)).text)
    assert preview["affected"] == []
    assert (await request(app, "PUT", policy, headers=GUARD, data=value)).status == 200
    assert (await request(app, "PUT", channel, headers=GUARD,
                          data={**selection, "confirmation": preview})).status == 409
    preview = json.loads((await request(app, "POST", channel, headers=GUARD, data=selection)).text)
    assert preview["affected"] == [DEVICE]
    assert (await request(app, "PUT", channel, headers=GUARD,
                          data={**selection, "confirmation": preview})).status == 200
    initial = store.assignment(DEVICE)
    assert initial["channel"] == "stable" and store.assignment(OTHER) is None
    assert (await request(app, "PUT", policy, headers=GUARD, data={**value, "pin": sha})).status == 200
    assert store.assignment(DEVICE)["id"] != initial["id"]
    offer = f"/api/ota/devices/{DEVICE}/offer-now"
    assert (await request(app, "PUT", offer, headers=GUARD, data={})).status == 200
    assert store.assignment(DEVICE)["offer_now"]


def test_disabled_does_not_create_storage(tmp_path):
    assert create_ota({"log": {"data_dir": str(tmp_path)}}) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_legacy_post_and_old_download_route(environment, monkeypatch, offline_logging):
    from core.api import ota_handler

    files, sha = environment.signed("2.6.36")
    environment.store.upload(tar(files))
    monkeypatch.setattr(ota_handler, "get_local_ip", lambda: "127.0.0.1")
    monkeypatch.setattr(ota_handler, "get_vision_url", lambda config: "http://example.invalid/mcp/vision/explain")
    enabled = ota_handler.OTAHandler(environment.config, ota=environment.store)
    disabled = ota_handler.OTAHandler({**environment.config, "ota": {"enabled": False}})
    directory = environment.store.root / "legacy"
    directory.mkdir()
    name = BOARD + "_2.6.36.bin"
    (directory / name).write_bytes(files["app.bin"])
    (directory / (BOARD + "_2.6.99-rc1.bin")).write_bytes(files["app.bin"])
    enabled.bin_dir = disabled.bin_dir = str(directory)
    app = web.Application()
    app.router.add_post("/enabled", enabled.handle_post)
    app.router.add_post("/disabled", disabled.handle_post)
    app.router.add_get("/enabled/{filename}", enabled.handle_download)
    app.router.add_get("/disabled/{filename}", disabled.handle_download)
    app.freeze()
    legacy_headers = {"Device-Id": DEVICE, "Client-Id": "test-client"}
    payload = {"board": {"type": BOARD}, "application": {"version": "2.6.0-r35b"}, "ota": {"label": "ota_1"}}
    response = await request(app, "POST", "/enabled", headers=legacy_headers, data=payload)
    assert json.loads(response.text)["firmware"] == {"version": "2.6.0-r35b", "url": ""}
    capable = {**legacy_headers, "Device-Auth-Version": "1"}

    async def verified_post(body, path="/enabled"):
        challenge_response = await request(app, "POST", path, headers=capable, data=body)
        assert challenge_response.status == 401
        challenge = json.loads(challenge_response.text)["device_auth"]["challenge"]
        timestamp = challenge.split(".")[0]
        signature = device_auth.sign(KEY, "ota", DEVICE, "test-client", timestamp, challenge)
        proof = f"v1 ts={timestamp} nonce={challenge} sig={signature}"
        response = await request(app, "POST", path, headers={**capable, "Device-Auth": proof}, data=body)
        assert response.status == 200
        return response

    # r35b cannot act on a legacy offer with a suffixed current version, even after proof.
    response = await verified_post(payload, "/disabled")
    assert json.loads(response.text)["firmware"] == {"version": "2.6.0-r35b", "url": ""}
    numeric = {**payload, "application": {"version": "2.6.0"}}
    response = await request(app, "POST", "/disabled", headers=legacy_headers, data=numeric)
    assert json.loads(response.text)["firmware"]["url"] == ""
    firmware = json.loads((await verified_post(numeric, "/disabled")).text)["firmware"]
    assert firmware["version"] == "2.6.36"
    signed_url = urlsplit(firmware["url"])
    assert signed_url.path.endswith(name) and "sig=" in signed_url.query
    assert environment.store.view()["devices"][DEVICE].get("running") is None

    # The first verified r35b boot records its report, so the admin can arm a bootstrap.
    response = await verified_post(payload)
    boot = json.loads(response.text)
    assert "websocket" in boot and "server_time" in boot
    assert not boot["firmware"]["url"]
    status = environment.store.view()["devices"][DEVICE]
    assert status["running"] == "2.6.0-r35b" and status["board"] == BOARD and status["slot"] == "ota_1"

    await verified_post(payload)
    environment.store.bootstrap(DEVICE, sha)
    forged = {**payload, "application": {"version": "2.6.37"}, "board": {"type": "different"}}
    response = await request(app, "POST", "/enabled", headers=legacy_headers, data=forged)
    assert json.loads(response.text)["firmware"] == {"version": "2.6.37", "url": ""}
    status = environment.store.view()["devices"][DEVICE]
    assert status["running"] == "2.6.0-r35b" and status["board"] == BOARD and status["bootstrap"]
    # Unverified requests on the public v1 routes share the store queue.
    # Even a full queue cannot hold up an authenticated boot.
    release = threading.Event()
    blocked = [environment.store.workers.submit(release.wait, 5) for _ in range(MAX_PENDING)]
    try:
        with patch.object(enabled._verified, "submit", wraps=enabled._verified.submit) as submit:
            response = await asyncio.wait_for(verified_post(payload), 1)
            jobs = [call.args[2] for call in submit.call_args_list]  # (_start_before, cutoff, func, ...)
            assert environment.store.legacy_post in jobs
            assert environment.store.next_observation not in jobs
            assert all(call.kwargs.get("essential") for call in submit.call_args_list)
        assert not any(job.done() for job in blocked)
    finally:
        release.set()
        await asyncio.gather(*blocked)
    assert json.loads(response.text)["firmware"]["force"] == 1
    assert response.headers["Cache-Control"] == "no-store"
    assert environment.store.view()["devices"][DEVICE]["slot"] == "ota_1"
    await verified_post(forged)
    assert environment.store.view()["devices"][DEVICE]["bootstrap"] is None
    assert (await request(app, "GET", "/enabled/" + name)).status == 404
    assert (await request(app, "GET", "/disabled/" + name)).status == 404
    signed = await request(app, "GET", f"/disabled/{name}?{signed_url.query}")
    assert isinstance(signed, web.FileResponse)


@pytest.mark.asyncio
@pytest.mark.parametrize("verified,expected", [(False, "busy"), (True, "ready")])
async def test_ws_upgrade_proof_controls_ota_begin(environment, monkeypatch, offline_logging, verified, expected):
    from websockets.datastructures import Headers
    from core.handle.textHandler.otaMessageHandler import OtaTextMessageHandler
    from tests.ai_robot_paths import load_module

    transport_handler = Mock()
    with patch.dict(sys.modules, {"core.connection": SimpleNamespace(ConnectionHandler=transport_handler)}):
        websocket_server = load_module("websocket_server", "ota_consent_websocket_server")
    environment.config["server"]["auth"]["enabled"] = True
    monkeypatch.setattr(websocket_server, "initialize_modules", Mock(return_value={}))
    monkeypatch.setattr(websocket_server.turn_record, "disconnected", Mock())
    server = websocket_server.WebSocketServer({**environment.config, "selected_module": {}}, ota=environment.store)
    client_id = "test-client"
    token = server.auth.generate_token(client_id, DEVICE)
    ws_headers = Headers({"Device-Id": DEVICE, "Client-Id": client_id, "Authorization": f"Bearer {token}"})
    if verified:
        timestamp = int(time.time())
        nonce = secrets.token_hex(16)
        signature = device_auth.sign(KEY, "ws", DEVICE, client_id, timestamp, nonce)
        ws_headers["Device-Auth"] = f"v1 ts={timestamp} nonce={nonce} sig={signature}"
    ws = SimpleNamespace(request=SimpleNamespace(path="/xiaozhi/v1/", headers=ws_headers),
                         remote_address=("127.0.0.1", 12345), send=AsyncMock(), close=AsyncMock())
    conn = SimpleNamespace(device_id=DEVICE, websocket=ws)
    offer_id = "a" * 32

    async def begin(socket):
        assert socket is ws
        await OtaTextMessageHandler().handle(conn, {
            "type": "ota", "op": "begin", "offer_id": offer_id, "action": "rollback", "version": "2.6.36",
        })

    conn.handle_connection = begin
    transport_handler.return_value = conn
    upgrade = SimpleNamespace(path="/xiaozhi/v1/", headers={"connection": "upgrade"})
    try:
        assert await server._http_response(ws, upgrade) is None
        await server._handle_connection(ws)
        assert conn.ota_verified is verified
        assert conn.device_key_verified is verified
        ws.send.assert_awaited_once()
        assert json.loads(ws.send.await_args.args[0]) == {"type": "ota", "op": expected, "offer_id": offer_id}
        assert (consent.current(conn) is not None) is verified
    finally:
        consent.end(conn)


@pytest.mark.asyncio
@pytest.mark.parametrize("fingerprint", [None, "a" * 64])
async def test_proved_key_is_known_without_updates(environment, monkeypatch, offline_logging, fingerprint):
    from tests.ai_robot_paths import load_module

    conn = SimpleNamespace(handle_connection=AsyncMock())
    with patch.dict(sys.modules, {"core.connection": SimpleNamespace(ConnectionHandler=Mock(return_value=conn))}):
        websocket_server = load_module("websocket_server", "portal_key_websocket_server")
    monkeypatch.setattr(websocket_server, "initialize_modules", Mock(return_value={}))
    monkeypatch.setattr(websocket_server.turn_record, "disconnected", Mock())
    server = websocket_server.WebSocketServer({**environment.config, "selected_module": {}})
    await server._serve_robot(SimpleNamespace(device_key_fingerprint=fingerprint, close=AsyncMock()), None, server.config)
    assert conn.device_key_verified is (fingerprint is not None) and not hasattr(conn, "ota_verified")


@pytest.mark.asyncio
async def test_ws_busy_timeout_end_and_single_decision(environment, monkeypatch, offline_logging):
    from core.handle import textMessageProcessor
    from core.handle.textMessageHandlerRegistry import TextMessageHandlerRegistry

    processor = textMessageProcessor.TextMessageProcessor(TextMessageHandlerRegistry())
    monkeypatch.setattr(textMessageProcessor, "isolated", lambda conn: True)
    conn = SimpleNamespace(device_id=DEVICE, ota_store=environment.store, ota_verified=True,
                           websocket=SimpleNamespace(send=AsyncMock()), config={}, logger=Mock())
    message = {"type": "ota", "op": "begin", "offer_id": "a" * 32, "action": "install", "version": "2.6.37"}

    async def dispatch(data):
        await processor.process_message(conn, json.dumps({"type": "ota", **data}))

    def last():
        return json.loads(conn.websocket.send.await_args.args[0])

    await dispatch(message)
    assert last()["op"] == "busy"
    files, sha = environment.signed()
    environment.store.upload(tar(files))
    environment.store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    environment.store.policy(DEVICE, True, "stable", sha)
    for flag in ("story_active", "client_is_speaking", "playback_active"):
        if flag == "playback_active":
            conn._playback_token = object()
        else:
            setattr(conn, flag, True)
        await dispatch(message)
        assert last()["op"] == "busy"
        setattr(conn, flag, False)
    conn._playback_token = None
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(consent, "time", SimpleNamespace(monotonic=lambda: clock.now))
    await dispatch(message)
    assert last()["op"] == "ready"
    active = conn.ota_session
    assert active.deadline is None and active.setup_deadline == 120
    clock.now += 16
    consent.listen_start(conn, "auto")
    assert active.deadline is None
    consent.listen_start(conn, "manual")
    assert active.deadline == 128
    clock.now += 1
    consent.listen_start(conn, "manual")
    assert active.deadline == 128
    await consent.finish(conn, active, "igen")
    assert last()["decision"] == "yes"
    calls = conn.websocket.send.await_count
    await consent.finish(conn, active, "nem")
    assert conn.websocket.send.await_count == calls
    message["action"] = "rollback"
    await dispatch(message)
    assert last()["op"] == "busy"
    clock.now += 3
    await dispatch(message)
    active = conn.ota_session
    await dispatch({"op": "end", "offer_id": message["offer_id"], "result": "button_yes"})
    await consent.finish(conn, active, "igen")
    assert last()["op"] == "ready"
    clock.now += 3
    await dispatch(message)
    active = conn.ota_session
    clock.now += 20
    await consent.expire(conn, active)
    assert last()["decision"] == "unclear" and conn.ota_session is None
    clock.now += 4
    owned = consent.RecognitionTurn(conn.ota_epoch, active)
    assert consent.reply_for(conn) is None
    assert consent.stale(conn, owned)
    consent.listen_start(conn, "manual")
    assert consent.reply_for(conn) is None


@pytest.mark.asyncio
async def test_base_asr_routes_raw_reply_without_chat_or_reporting(monkeypatch, offline_logging):
    from core.providers.asr import base

    class Provider(base.ASRProviderBase):
        async def speech_to_text(self, *args):
            raise AssertionError("wrapper mock should be used")

    provider = Provider()
    provider.speech_to_text_wrapper = AsyncMock(return_value=({"content": "Nem."}, None))
    conn = SimpleNamespace(session_id="test", websocket=SimpleNamespace(send=AsyncMock()))
    session = consent.Consent("f" * 32, float("inf"))
    conn.ota_reply = conn.ota_session = session
    monkeypatch.setattr(base, "enqueue_asr_report", Mock(side_effect=AssertionError))
    monkeypatch.setattr(base, "startToChat", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(base.voiceid, "begin", Mock(side_effect=AssertionError))
    await provider.handle_voice_stop(conn, [b"pcm"])
    assert conn.ota_session is None
    assert json.loads(conn.websocket.send.await_args.args[0])["decision"] == "no"


@pytest.mark.asyncio
async def test_azure_stream_consent_uses_final_uncorrected_transcript(tmp_path, monkeypatch, offline_logging):
    from core.providers.asr import azure_stream, base

    provider = object.__new__(azure_stream.ASRProvider)
    provider.output_dir = str(tmp_path)
    provider.delete_audio_file = True
    provider.stop_ws_connection = Mock()
    monkeypatch.setattr(base, "enqueue_asr_report", Mock(side_effect=AssertionError("report path")))
    monkeypatch.setattr(base, "startToChat", AsyncMock(side_effect=AssertionError("chat path")))
    monkeypatch.setattr(base.voiceid, "begin", Mock(side_effect=AssertionError("history path")))
    conn = SimpleNamespace(session_id="test", websocket=SimpleNamespace(send=AsyncMock()))
    for final, partial, expected in [("igen", "", "yes"), (None, "igen", "unclear"),
                                     ("igen", "de", "yes"), ("", "igen", "unclear")]:
        session = consent.Consent("e" * 32, float("inf"))
        conn.ota_session = conn.ota_reply = session
        turn = azure_stream._Turn(conn, owner=consent.snapshot(conn))
        turn.result.failed = False
        turn.result.first_final = final
        turn.result.partial = partial
        turn.result.status = "Partial" if partial else "Success"
        provider._turn = turn
        await provider._deliver(turn, [b"pcm"])
        assert json.loads(conn.websocket.send.await_args.args[0])["decision"] == expected
        assert conn.ota_session is None


def test_upload_requires_valid_esp_descriptor_segments_and_integrity(environment):
    valid = app_image()
    bad_descriptor = bytearray(valid)
    bad_descriptor[0x20] ^= 1
    bad_segment = bytearray(valid)
    struct.pack_into("<I", bad_segment, 28, len(valid))
    bad_checksum = bytearray(valid[:-32])
    bad_checksum[-1] ^= 1
    cases = (
        (app_image(chip=0), "ESP32-S3"),
        (app_image(project=b"other"), "xiaozhi"),
        (app_image(board=b"other-board"), "does not match"),
        (app_image(board=BOARD.encode() + b"extra"), "does not match"),
        (app_image(board=None, suffix=b"\0ai-chatbot-t25s\0"), "Missing ESP board ID"),
        (app_image(board=None, suffix=BOARD_MARKER + BOARD.encode() + b"xxxxxx"), "does not match"),
        (app_image(suffix=BOARD_MARKER + b"second\0"), "Duplicate ESP board ID"),
        (app_image(address=0x42000000), "Missing ESP board ID"),
        (app_image(version="2.6.38"), "version"),
        (bytes(bad_descriptor), "descriptor"),
        (bytes(bad_segment), "segment"),
        (bytes(bad_checksum) + hashlib.sha256(bad_checksum).digest(), "checksum"),
        (valid[:-1] + bytes([valid[-1] ^ 1]), "digest"),
        (valid[:80], "segment"),
        (valid + b"\0", "trailer"),
    )
    for image, reason in cases:
        files, _ = environment.signed(image=image)
        with pytest.raises(ValueError, match=reason):
            environment.store.upload(tar(files))


@pytest.mark.asyncio
async def test_image_and_bootstrap_recheck_bytes_before_serving(environment, tmp_path, monkeypatch):
    store = environment.store
    files, sha = environment.signed("2.6.36")
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.bootstrap(DEVICE, sha)
    bootstrap = store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    path = PREFIX + f"/images/{sha}.bin"
    app, handler = public_app(environment)
    send = AsyncMock()
    monkeypatch.setattr(handler, "_send_image", send)
    image = store.images / f"{sha}.bin"
    good = tmp_path / "good.bin"
    good.write_bytes(files["app.bin"])
    image.unlink()
    image.write_bytes(b"X" + files["app.bin"][1:])
    for substitute in ("corrupt", "symlink", "fifo"):
        if substitute != "corrupt":
            image.unlink()
            if substitute == "symlink":
                image.symlink_to(good)
            else:
                import os

                os.mkfifo(image)
        assert (await request(app, "GET", path, headers=headers(path))).status == 404
        assert (await request(app, "GET", bootstrap)).status == 404
    send.assert_not_awaited()
    assert store.view()["devices"][DEVICE]["bootstrap"]["downloads"] == 0


@pytest.mark.asyncio
async def test_cancelled_bootstrap_reservation_is_released(environment, monkeypatch):
    import threading

    store = environment.store
    files, sha = environment.signed("2.6.36")
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")
    store.bootstrap(DEVICE, sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, handler = public_app(environment)
    loop = asyncio.get_running_loop()
    started, finished = asyncio.Event(), asyncio.Event()
    proceed = threading.Event()
    reserve, finish = store.reserve_bootstrap, store.finish_bootstrap

    def slow_reserve(token):
        reservation = reserve(token)
        loop.call_soon_threadsafe(started.set)
        proceed.wait(timeout=5)
        return reservation

    def complete(digest, success):
        finish(digest, success)
        loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(store, "reserve_bootstrap", slow_reserve)
    monkeypatch.setattr(store, "finish_bootstrap", complete)
    task = asyncio.create_task(request(app, "GET", path))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        shutdown = asyncio.create_task(handler._close(app))
        proceed.set()
    await asyncio.wait_for(finished.wait(), 2)
    await asyncio.wait_for(shutdown, 2)
    assert handler._transfers == 0
    assert store._inflight == {}
    assert store.view()["devices"][DEVICE]["bootstrap"]["downloads"] == 0


def test_observed_board_and_allowlist_changes_do_not_assign(environment):
    store = environment.store
    first, sha_first = environment.signed("2.6.36")
    second, sha_second = environment.signed()
    store.upload(tar(first))
    store.upload(tar(second))
    for robot in (DEVICE, OTHER):
        store.legacy_post(robot, BOARD, "2.6.0-r35b", "ota_0")
        store.policy(robot, True, "stable", None, BOARD)
    initial = store.channel_preview(BOARD, "stable", sha_first)
    store.set_channel(BOARD, "stable", sha_first, initial)
    store.legacy_post(DEVICE, "different-board", "2.6.36", "ota_1")
    allowlist = store.root.parent / "allowlist"
    allowlist.write_text(f"{DEVICE}\n")
    preview = store.channel_preview(BOARD, "stable", sha_second)
    assert preview["affected"] == [DEVICE]
    store.set_channel(BOARD, "stable", sha_second, preview)
    allowlist.write_text(f"{DEVICE}\n{OTHER}\n")
    store.legacy_post(OTHER, BOARD, "2.6.35", "ota_0")
    assert store.assignment(OTHER)["url"].endswith(sha_first + ".bin")
    status = store.view()["devices"][DEVICE]
    assert status["board"] is None and status["enrollment_board"] == BOARD and status["sha"] == sha_second
    assert store.channel_preview(BOARD, "stable", sha_second)["affected"] == [OTHER]


@pytest.mark.asyncio
async def test_admin_offer_now_nudges_only_verified_live_sockets(environment, monkeypatch):
    from core.utils import turn_record

    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    app = create_app(None, ota=store)
    app.freeze()
    verified = SimpleNamespace(ota_store=store, ota_verified=True, websocket=SimpleNamespace(send=AsyncMock()))
    legacy = SimpleNamespace(ota_store=store, ota_verified=False, websocket=SimpleNamespace(send=AsyncMock()))
    discover = Mock(return_value={"verified": verified, "legacy": legacy})
    monkeypatch.setattr(turn_record, "live_sessions", discover)
    path = f"/api/ota/devices/{DEVICE}/offer-now"
    response = await request(app, "PUT", path, headers=GUARD, data={})
    assert json.loads(response.text) == {"ok": True, "notified": True}
    assert json.loads(verified.websocket.send.await_args.args[0]) == {"type": "ota", "op": "check"}
    legacy.websocket.send.assert_not_awaited()
    discover.return_value = {}
    response = await request(app, "PUT", path, headers=GUARD, data={})
    assert json.loads(response.text) == {"ok": True, "notified": False}
    assert store.assignment(DEVICE)["offer_now"]


@pytest.mark.asyncio
async def test_immutable_provider_turns_cannot_reach_a_later_ota_or_chat(monkeypatch, offline_logging):
    from core.providers.asr import base

    class Provider(base.ASRProviderBase):
        async def speech_to_text(self, *args):
            raise AssertionError("A stale callback may not start recognition")

    provider = Provider()
    conn = SimpleNamespace(session_id="test", asr=provider, websocket=SimpleNamespace(send=AsyncMock()))
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(consent, "time", SimpleNamespace(monotonic=lambda: clock.now))
    normal = consent.snapshot(conn)
    first = consent.begin(conn, "1" * 32)
    consent.listen_start(conn, "manual")
    old = consent.snapshot(conn)
    consent.end(conn, first)
    assert consent.blocked(conn)
    clock.now += 3
    assert not consent.blocked(conn)
    second = consent.begin(conn, "2" * 32)
    consent.listen_start(conn, "manual")
    provider.speech_to_text_wrapper = AsyncMock(side_effect=AssertionError)
    for owner in (normal, old):
        async def late_callback(connection):
            await provider.handle_voice_stop(connection, [b"pcm"])

        await consent.forward(owner, late_callback, conn)
    clock.now = second.deadline
    await provider.handle_voice_stop(conn, consent.TurnFrames([b"pcm"], consent.snapshot(conn)))
    provider.speech_to_text_wrapper.assert_not_awaited()
    conn.websocket.send.assert_not_awaited()
    consent.end(conn, second)


@pytest.mark.asyncio
async def test_cached_playback_stays_busy_through_drain(monkeypatch, offline_logging):
    from core.handle import sendAudioHandle as playback

    draining, drained = asyncio.Event(), asyncio.Event()

    async def drain(conn):
        draining.set()
        await drained.wait()

    monkeypatch.setattr(playback, "_wait_for_audio_completion", drain)
    conn = SimpleNamespace(config={}, session_id="playback", sentence_id="wake", logger=Mock(),
                           websocket=SimpleNamespace(send=AsyncMock()), clearSpeakStatus=Mock(),
                           ota_store=object(), ota_verified=True)
    await playback.send_tts_message(conn, "start")
    task = asyncio.create_task(playback.send_tts_message(conn, "stop"))
    await asyncio.wait_for(draining.wait(), 2)
    assert playback.playback_active(conn)
    drained.set()
    await task
    assert not playback.playback_active(conn)


@pytest.mark.asyncio
async def test_azure_ota_waits_for_first_final_within_consent_deadline(monkeypatch, offline_logging):
    from core.providers.asr import azure_stream

    reason = SimpleNamespace(NoMatch=1, RecognizedSpeech=2)
    monkeypatch.setattr(azure_stream, "sdk", SimpleNamespace(ResultReason=reason))
    provider = object.__new__(azure_stream.ASRProvider)
    provider.final_wait = 0.4
    provider._closed = False
    provider._close_input = Mock()
    provider._deliver = AsyncMock()
    conn = SimpleNamespace(asr_audio=[b"pcm"], reset_audio_states=Mock(), stop_event=asyncio.Event())
    conn.ota_reply = conn.ota_session = consent.Consent("f" * 32, time.monotonic() + 6)
    turn = azure_stream._Turn(conn)
    provider._turn = turn
    waits = []

    async def finalize(callback, timeout):
        callback.close()
        waits.append(timeout)
        for text, status, final in (("igen", reason.RecognizedSpeech, False), ("", reason.NoMatch, True),
                                    ("igen", reason.RecognizedSpeech, True)):
            result = SimpleNamespace(text=text, offset=0, duration=0, reason=status, no_match_details=None)
            turn.result.update(SimpleNamespace(result=result), final)

    monkeypatch.setattr(azure_stream.asyncio, "wait_for", finalize)
    await provider._finish(turn, "stop", 0)
    assert 5 < waits[0] <= 6
    assert turn.result.first_final == "igen"  # The NoMatch flush before it is not a decision.
    provider._deliver.assert_awaited_once()

    # A completed SDK result can be delivered before listen stop arrives.
    provider._finish = AsyncMock()
    turn.result.ready.set()
    await provider._watch(turn)
    provider._finish.assert_awaited_once_with(turn, "final", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_openai_removes_normalized_consent_recording(tmp_path, monkeypatch, offline_logging, fails):
    import threading

    from core.providers.asr import openai

    source = tmp_path / "input.wav"
    normalized = tmp_path / "input_norm.wav"
    source.write_bytes(b"fixture")
    provider = openai.ASRProvider({"output_dir": str(tmp_path), "base_url": "https://example.invalid"}, True)
    log = Mock()
    main_thread = threading.get_ident()

    def normalize(path):
        normalized.write_bytes(b"normalized")
        return str(normalized)

    def send(url, *, files, data, headers, timeout):
        assert threading.get_ident() != main_thread and timeout == (3, 8)
        assert files["file"].read() == b"normalized"
        if fails:
            raise OSError("transcript-canary")
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"text": "transcript-canary"})

    monkeypatch.setattr(openai, "_normalize_wav", normalize)
    monkeypatch.setattr(openai.requests, "post", send)
    monkeypatch.setattr(openai, "logger", log)
    token = consent.recognizing_reply.set(True)
    try:
        text, _ = await provider.speech_to_text([], "session", SimpleNamespace(file_path=str(source)))
    finally:
        consent.recognizing_reply.reset(token)
    assert text == ("" if fails else "transcript-canary")
    assert source.exists() and not normalized.exists()
    assert "transcript-canary" not in str(log.mock_calls)


def test_disabled_http_never_registers_v1_routes(environment):
    app = web.Application()
    settings = {**environment.config, "ota": {"enabled": False}}
    handler = OtaHttp(settings, environment.store)
    handler.register(app)
    assert not list(app.router.routes())


@pytest.mark.asyncio
async def test_bootstrap_limits_admission_before_database(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    boot_files, boot_sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(boot_files))
    store.bootstrap(DEVICE, boot_sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, handler = public_app(environment)
    entered, release = asyncio.Event(), threading.Event()

    def reserve(token):
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)
        return None

    loop = asyncio.get_running_loop()
    lookup = Mock(side_effect=reserve)
    monkeypatch.setattr(store, "bootstrap_valid", lookup)
    endpoint = PREFIX + "/bootstrap/"
    assert (await request(app, "GET", endpoint + "invalid.bin")).status == 404
    unknown = endpoint + "A" * 43 + ".bin"
    assert (await request(app, "GET", unknown, remote="198.51.100.1")).status == 404
    lookup.assert_not_called()
    pending = asyncio.create_task(request(app, "GET", path))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert handler._transfers == 0
        busy = await request(app, "GET", path, remote="198.51.100.1")
        assert busy.status == 503 and busy.headers["Retry-After"] == "1"
        assert (await request(app, "GET", unknown, remote="198.51.100.1")).status == 404
        check = PREFIX + "/check"
        assert (await asyncio.wait_for(request(app, "GET", check, headers=headers(check)), 2)).status == 200
        image = PREFIX + f"/images/{sha}.bin"
        assert (await asyncio.wait_for(request(app, "GET", image, headers=headers(image)), 2)).status == 200
        assert (await request(app, "GET", path)).status == 429
        lookup.assert_called_once()
    finally:
        release.set()
        result = await pending
        assert result.status == 404
    lookup.side_effect = None
    lookup.return_value = None
    for _ in range(8):
        assert (await request(app, "GET", path)).status == 404
    assert (await request(app, "GET", path)).status == 429
    assert lookup.call_count == 9
    assert len(handler._active_sources) == 0


@pytest.mark.asyncio
async def test_bootstrap_validation_works_with_shared_pool_full(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, handler = public_app(environment)
    # Simulate the arm's device becoming ineligible after the in-memory match.
    validate = Mock(return_value=False)
    monkeypatch.setattr(store, "bootstrap_valid", validate)
    monkeypatch.setattr("core.ota.workers.MAX_PENDING", 0)
    assert (await request(app, "GET", path)).status == 404
    validate.assert_called_once()
    assert handler._transfers == 0 and not handler._bootstrap_lookups


def test_bootstrap_index_tracks_committed_arms_across_restarts(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")

    def token():
        return store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].rsplit("/", 1)[-1].removesuffix(".bin")

    store.bootstrap(DEVICE, sha)
    original = token()
    assert store.bootstrap_candidate(original)
    restarted = OtaStore(environment.config, clock=store.clock)
    try:
        assert restarted.bootstrap_candidate(original)
    finally:
        restarted.workers.close()

    store.bootstrap(DEVICE, sha)
    replacement = token()
    assert not store.bootstrap_candidate(original)
    assert store.bootstrap_candidate(replacement)
    store.bootstrap(DEVICE, None)
    assert not store.bootstrap_candidate(replacement)

    store.bootstrap(DEVICE, sha)
    expired = token()
    environment.clock.now += BOOTSTRAP_TTL
    assert not store.bootstrap_candidate(expired)


def test_bootstrap_index_retries_failed_snapshot_without_losing_the_existing_arm(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    url = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"]
    token = url.rsplit("/", 1)[-1].removesuffix(".bin")
    digest = store._digest(token)
    read_index = store._read_bootstrap_index
    attempts = 0

    def fail_once(db):
        nonlocal attempts
        assert db.in_transaction
        snapshot = read_index(db)
        attempts += 1
        if attempts == 1:
            assert digest not in snapshot  # The replacement is visible only to this transaction.
            assert store.bootstrap_candidate(token)
            raise sqlite3.OperationalError("index read failed")
        assert digest in snapshot
        return snapshot

    monkeypatch.setattr(store, "_read_bootstrap_index", fail_once)
    with pytest.raises(sqlite3.OperationalError, match="index read failed"):
        store.bootstrap(DEVICE, sha)
    assert store.bootstrap_candidate(token)
    assert store.bootstrap_valid(token)
    assert attempts == 2
    assert store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"] == url


def test_bootstrap_index_keeps_previous_snapshot_on_commit_failure(environment, monkeypatch):
    from core.ota import store as ota_store

    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    url = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"]
    token = url.rsplit("/", 1)[-1].removesuffix(".bin")

    class FailedCommit(ota_store._StoreDB):
        def __exit__(self, exc_type, exc_value, traceback):
            if exc_type is None and self.bootstrap_changed:
                assert store.bootstrap_candidate(token)
                self.rollback()
                raise sqlite3.OperationalError("commit failed")
            return super().__exit__(exc_type, exc_value, traceback)

    with monkeypatch.context() as patch_db:
        patch_db.setattr(ota_store, "_StoreDB", FailedCommit)
        with pytest.raises(sqlite3.OperationalError, match="commit failed"):
            store.bootstrap(DEVICE, None)
    assert store.bootstrap_candidate(token)
    assert store.bootstrap_valid(token)


def test_bootstrap_index_retries_rolled_back_key_revocation(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    url = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"]
    token = url.rsplit("/", 1)[-1].removesuffix(".bin")
    key = environment.public / "release-1.pem"
    parked = key.rename(environment.public.with_name("parked-release-1.pem"))
    read_index = store._read_bootstrap_index
    attempts = 0

    def fail_replay_once(db):
        nonlocal attempts
        assert db.in_transaction
        assert db.execute("SELECT revoked_at FROM signing_key WHERE id = 'release-1'").fetchone()[0] is not None
        assert read_index(db) == {}
        attempts += 1
        if attempts == 1:
            assert store.bootstrap_candidate(token)
            raise sqlite3.OperationalError("revocation index read failed")
        return {}

    monkeypatch.setattr(store, "_read_bootstrap_index", fail_replay_once)
    try:
        with pytest.raises(sqlite3.OperationalError, match="revocation index read failed"):
            store.policy(DEVICE, True, "stable", sha)
    finally:
        parked.rename(key)
    assert store.bootstrap_candidate(token)
    assert not store.bootstrap_valid(token)
    assert not store.bootstrap_candidate(token)
    assert attempts == 2
    assert store.view()["signing_keys"] == [{"id": "release-1", "revoked": True}]


def test_bootstrap_index_keeps_persisted_arms_when_clock_moves_forward_and_back(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    url = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"]
    token = url.rsplit("/", 1)[-1].removesuffix(".bin")
    environment.clock.now += BOOTSTRAP_TTL
    store.bootstrap(OTHER, None)  # Refresh the snapshot while the clock is ahead.
    assert not store.bootstrap_candidate(token)
    assert not store.bootstrap_valid(token)
    environment.clock.now -= BOOTSTRAP_TTL
    assert store.bootstrap_valid(token)
    assert store.bootstrap_candidate(token)


@pytest.mark.asyncio
async def test_transfer_limit_shared_by_images_and_bootstrap(environment, monkeypatch):
    store = environment.store
    image = app_image(BOOTSTRAP_VERSION, suffix=b"x" * (140 * 1024))
    files, sha = environment.signed(BOOTSTRAP_VERSION, image=image)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.bootstrap(DEVICE, sha)
    path1 = PREFIX + f"/images/{sha}.bin"
    path2 = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, handler = public_app(environment)
    original_send = handler._send_image
    both_entered, release = asyncio.Event(), asyncio.Event()
    entered = 0

    async def hold(request, response, file, grant):
        nonlocal entered
        entered += 1
        if entered == 2:
            both_entered.set()
        await release.wait()
        await original_send(request, response, file, grant)

    monkeypatch.setattr(handler, "_send_image", hold)
    requests = [asyncio.create_task(request(app, "GET", path1, headers=headers(path1))),
                asyncio.create_task(request(app, "GET", path2, remote="198.51.100.1"))]
    try:
        await asyncio.wait_for(both_entered.wait(), 2)
        assert (await request(app, "GET", path2, remote="198.51.100.1")).status == 429
        busy = await request(app, "GET", path2, remote="198.51.100.2")
        assert busy.status == 503 and busy.headers["Retry-After"] == "1"
        busy = await request(app, "GET", path1, headers=headers(path1), remote="198.51.100.1")
        assert busy.status == 503 and busy.headers["Retry-After"] == "1"
        check, update = PREFIX + "/check", PREFIX + "/report"
        assert (await request(app, "GET", check, headers=headers(check), remote="198.51.100.1")).status == 200
        assert (await request(app, "POST", update, headers=headers(update), data=report(running="2.6.35"),
                              remote="198.51.100.1")).status == 200
    finally:
        release.set()
        responses = await asyncio.gather(*requests)
    for response in responses:
        assert response.status == 200 and len(response.test_chunks) >= 3
        assert max(map(len, response.test_chunks)) <= 64 * 1024
        assert b"".join(response.test_chunks) == image
    assert handler._transfers == 0


@pytest.mark.asyncio
async def test_current_key_directory_controls_existing_release_and_bootstrap(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.bootstrap(DEVICE, sha)
    check = PREFIX + "/check"
    image = PREFIX + f"/images/{sha}.bin"
    bootstrap = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, _ = public_app(environment)
    key = environment.public / "release-1.pem"
    original = key.read_bytes()
    assert store.assignment(DEVICE)
    key.unlink()
    assert json.loads((await request(app, "GET", check, headers=headers(check))).text)["assignment"] is None
    assert (await request(app, "GET", image, headers=headers(image))).status == 404
    assert (await request(app, "GET", bootstrap)).status == 404
    assert store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0") is None
    assert store.view()["releases"][0]["key_revoked"]
    with pytest.raises(ValueError):
        store.offer_now(DEVICE)

    other_pem = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    key.write_bytes(other_pem)
    assert store.assignment(DEVICE) is None
    key.write_bytes(original)
    restarted = OtaStore(environment.config, clock=lambda: environment.clock.now)
    assert restarted.assignment(DEVICE) is None
    assert restarted.view()["releases"][0]["key_revoked"]

    admin = create_app(None, ota=store)
    admin.freeze()
    action = f"/api/ota/releases/{sha}/reverify"
    assert (await request(admin, "PUT", action, data={})).status == 403
    assert (await request(admin, "PUT", action, headers=GUARD, data={})).status == 400
    enable = "/api/ota/keys/release-1/reenable"
    assert (await request(admin, "PUT", enable, data={})).status == 403
    assert (await request(admin, "PUT", enable, headers=GUARD, data={})).status == 200
    assert store.assignment(DEVICE)
    assert not store.view()["releases"][0]["key_revoked"]
    assert (await request(app, "GET", bootstrap)).status == 404


def test_downgrade_override_is_explicit_and_release_specific(environment):
    store = environment.store
    old, older_sha = environment.signed("2.6.36")
    equal, equal_sha = environment.signed("2.6.37")
    store.upload(tar(old))
    store.upload(tar(equal))
    store.legacy_post(DEVICE, BOARD, "2.6.37", "ota_0")
    for sha in (older_sha, equal_sha):
        store.policy(DEVICE, True, "stable", sha)
        assert store.assignment(DEVICE) is None
        with pytest.raises(ValueError):
            store.offer_now(DEVICE)
        store.policy(DEVICE, True, "stable", sha, allow_downgrade=True)
        assert store.assignment(DEVICE)["url"].endswith(sha + ".bin")
    exposed = store.channel_preview(BOARD, "stable", equal_sha)
    store.set_channel(BOARD, "stable", equal_sha, exposed)
    store.policy(DEVICE, True, "stable", None, allow_downgrade=True)
    assert store.assignment(DEVICE)["channel"] == "stable"
    exposed = store.channel_preview(BOARD, "stable", older_sha)
    store.set_channel(BOARD, "stable", older_sha, exposed)
    assert store.assignment(DEVICE) is None
    assert store.image_for(DEVICE, equal_sha) is None
    store.legacy_post(OTHER, BOARD, "2.6.35", "ota_0")
    store.policy(OTHER, True, "stable", older_sha)
    store.report(OTHER, report(running="2.6.36"))
    store.legacy_post(OTHER, BOARD, "", "ota_0")
    assert store.assignment(OTHER) is None
    assert store.image_for(OTHER, older_sha) is None


@pytest.mark.parametrize(("label", "eligible"), [
    ("2.6.0-r35b", True), ("2.6.0-r1", True), ("2.6.35", True), ("2.6.36", False), ("2.6.37", False),
    ("2.6.38", False), ("2.6.0-beta", False), ("2.6.0-rXYZ", False), ("garbage", False),
])
def test_bootstrap_force_requires_supported_legacy_or_lower_strict_version(environment, label, eligible):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, label, "ota_0")
    if eligible:
        assert store.legacy_post(DEVICE, BOARD, label, "ota_0") is None
        store.bootstrap(DEVICE, sha)
        assert store.legacy_post(DEVICE, BOARD, label, "ota_0")["force"] == 1
    else:
        with pytest.raises(ValueError):
            store.bootstrap(DEVICE, sha)
        store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")
        store.bootstrap(DEVICE, sha)
        token = store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")["url"].split("/")[-1].removesuffix(".bin")
        assert store.legacy_post(DEVICE, BOARD, label, "ota_0") is None
        assert store.reserve_bootstrap(token) is None


def test_report_id_retention_by_device_and_age(environment):
    store = environment.store
    old = report(state="downloading")
    store.report(DEVICE, old)
    for _ in range(DEDUPE_LIMIT):
        store.report(DEVICE, report(state="healthy"))
    with store._db() as db:
        assert db.execute("SELECT COUNT(*) FROM event_id WHERE device = ?", (DEVICE,)).fetchone()[0] == DEDUPE_LIMIT
        assert db.execute("SELECT 1 FROM event_id WHERE device = ? AND id = ?", (DEVICE, old["event_id"])).fetchone() is None
    environment.clock.now += DEDUPE_TTL
    store.report(OTHER, report())
    with store._db() as db:
        assert db.execute("SELECT COUNT(*) FROM event_id").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_azure_normal_finalization_keeps_original_wait(monkeypatch, offline_logging, enabled):
    from core.providers.asr import azure_stream

    provider = object.__new__(azure_stream.ASRProvider)
    provider.final_wait = 0.4
    provider._closed = False
    provider._close_input = Mock()
    provider._deliver = AsyncMock()
    conn = SimpleNamespace(asr_audio=[b"pcm"], reset_audio_states=Mock(), stop_event=asyncio.Event(),
                           ota_store=object() if enabled else None, ota_verified=enabled)
    turn = azure_stream._Turn(conn)
    turn.result.failed = False
    provider._turn = turn
    waits = []

    async def finalize(callback, timeout):
        callback.close()
        waits.append(timeout)

    monkeypatch.setattr(azure_stream.asyncio, "wait_for", finalize)
    await provider._finish(turn, "stop", 0)
    assert waits == [0.4]
    provider._deliver.assert_awaited_once()
    assert not turn.result.ota


@pytest.mark.asyncio
async def test_openai_normal_path_keeps_existing_http_and_file_behavior(tmp_path, monkeypatch, offline_logging):
    from core.providers.asr import openai

    source = tmp_path / "input.wav"
    normalized = tmp_path / "input_norm.wav"
    normalized.write_bytes(b"fixture")
    provider = openai.ASRProvider({"output_dir": str(tmp_path), "base_url": "https://example.invalid"}, True)
    main_thread = threading.get_ident()

    def send(url, *, files, data, headers):
        assert threading.get_ident() == main_thread
        assert files["file"].read() == b"fixture"
        return SimpleNamespace(status_code=200, text="word", json=lambda: {"text": "word"})

    monkeypatch.setattr(openai, "_normalize_wav", lambda path: str(normalized))
    monkeypatch.setattr(openai.requests, "post", send)
    assert await provider.speech_to_text([], "session", SimpleNamespace(file_path=str(source))) == ("word", str(source))
    assert normalized.exists()


def test_migration_retains_replay_protection_for_dated_history(environment):
    store = environment.store
    event = report()
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.report(DEVICE, event)
    with store._db() as db:
        db.execute("DROP TABLE event_id")
        db.execute("CREATE TABLE event_id (device TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (device, id)) WITHOUT ROWID")
        db.execute("INSERT INTO event_id VALUES (?, ?)", (DEVICE, event["event_id"]))
        db.execute("INSERT INTO event_id VALUES (?, ?)", (DEVICE, str(uuid.uuid4())))
    migrated = OtaStore(environment.config, clock=lambda: environment.clock.now)
    migrated.report(DEVICE, {**event, "running": "2.6.37"})
    assert migrated.view()["devices"][DEVICE]["running"] == "2.6.36"
    with migrated._db() as db:
        assert db.execute("SELECT COUNT(*) FROM event_id").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_normal_audio_resumes_after_consent_guard(monkeypatch, offline_logging):
    from core.handle import receiveAudioHandle as receive

    cleanup = asyncio.get_running_loop().create_future()
    asr = SimpleNamespace(ota_cleanup_task=cleanup, receive_audio=AsyncMock())
    conn = SimpleNamespace(asr=asr, vad=SimpleNamespace(is_vad=Mock(return_value=False)),
                           ota_store=object(), ota_verified=True, client_aec=False,
                           ota_quiet_until=time.monotonic() - 0.1)
    monkeypatch.setattr(receive.barge_in, "intercept", Mock(return_value=False))
    monkeypatch.setattr(receive, "no_voice_close_connect", AsyncMock())
    monkeypatch.setattr(receive.follow_up, "check", AsyncMock())
    await receive.handleAudioMessage(conn, b"normal")
    asr.receive_audio.assert_awaited_once_with(conn, b"normal", False)
    cleanup.cancel()


@pytest.mark.asyncio
async def test_signed_assignment_requires_comparable_authoritative_version(environment):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    app, _ = public_app(environment)
    check, update = PREFIX + "/check", PREFIX + "/report"
    store.policy(DEVICE, True, "stable", sha)
    assert store.assignment(DEVICE) is None
    store.report(DEVICE, report(running="2.6.35"))
    store.policy(DEVICE, True, "stable", sha)
    assert store.assignment(DEVICE) is None
    for label in ("2.6.0-r35b", "", "2.6.36-pre"):
        store.legacy_post(DEVICE, BOARD, label, "ota_0")
        store.policy(DEVICE, True, "stable", sha)
        assert store.assignment(DEVICE) is None

    store.policy(DEVICE, True, "stable", sha, allow_downgrade=True)
    assert store.assignment(DEVICE) is not None
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    assert store.assignment(DEVICE)

    stale_order = store.next_observation()
    response = await request(app, "GET", check, headers={**headers(check), "Device-Version": "2.6.38"})
    assert json.loads(response.text)["assignment"] is None
    assert store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0", observation=stale_order) is None
    delayed = await request(app, "POST", update, headers=headers(update), data=report(running="2.6.36"))
    assert delayed.status == 200
    assert store.view()["devices"][DEVICE]["running"] == "2.6.38"
    assert store.assignment(DEVICE) is None
    path = PREFIX + f"/images/{sha}.bin"
    assert (await request(app, "GET", path, headers=headers(path))).status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", [False, True])
async def test_check_requires_fresh_version_and_recomputes_policy(environment, pinned):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    store.policy(DEVICE, True, "stable", sha if pinned else None)
    if not pinned:
        preview = store.channel_preview(BOARD, "stable", sha)
        assert preview["affected"] == [DEVICE]
        store.set_channel(BOARD, "stable", sha, preview)
    app, _ = public_app(environment)
    check = PREFIX + "/check"

    async def poll(version=None):
        proof = headers(check)
        if version:
            proof["Device-Version"] = version
        response = await request(app, "GET", check, headers=proof)
        assert response.status == 200
        return json.loads(response.text)["assignment"]

    assert await poll() is None
    assert (await poll("2.6.36"))["url"].endswith(sha + ".bin")
    assert await poll() is None  # A previous v1 check alone is not a boot fallback.
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    assert await poll()
    environment.clock.now += BOOT_VERSION_TTL
    assert await poll() is None
    assert await poll("2.6.36")
    assert await poll("2.6.37") is None
    assert store.assignment(DEVICE) is None


def test_bootstrap_refuses_any_other_release(environment):
    store = environment.store
    store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_0")
    for version in ("2.6.35", "2.6.37"):
        files, sha = environment.signed(version)
        store.upload(tar(files))
        with pytest.raises(ValueError, match="ineligible"):
            store.bootstrap(DEVICE, sha)
    assert not store.view()["devices"][DEVICE]["bootstrap_eligible"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("content_type", "padding", "status"), [
    ("text/plain", b"", 415), ("application/json", b" " * 4096, 413),
])
async def test_rejected_authenticated_report_invalidates_bootstrap(environment, content_type, padding, status):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    app, _ = public_app(environment)
    update = PREFIX + "/report"
    payload = json.dumps(report(running="2.6.37")).encode() + padding
    mime = {"Content-Type": content_type}
    assert (await request(app, "POST", update, headers=mime, raw=payload)).status == 401
    assert store.view()["devices"][DEVICE]["bootstrap"]
    response = await request(app, "POST", update, headers={**mime, **headers(update)}, raw=payload)
    assert response.status == status
    device = store.view()["devices"][DEVICE]
    assert device["bootstrap"] is None and device["running"] == "2.6.35"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disarm", "assignment", "release"])
async def test_revocation_stops_transfer_between_chunks(environment, action):
    store = environment.store
    image = app_image(BOOTSTRAP_VERSION, suffix=b"x" * (140 * 1024))
    files, sha = environment.signed(BOOTSTRAP_VERSION, image=image)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.bootstrap(DEVICE, sha)
    bootstrap = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    image_path = PREFIX + f"/images/{sha}.bin"
    app, handler = public_app(environment)
    admin = create_app(None, ota=store)
    admin.freeze()
    revoke = f"/api/ota/releases/{sha}/revoke"

    async def after_chunk(_chunk):
        if action == "disarm":
            store.bootstrap(DEVICE, None)
        elif action == "assignment":
            store.policy(DEVICE, False, "stable", None)
        else:
            assert (await request(admin, "PUT", revoke, data={})).status == 403
            assert (await request(admin, "PUT", revoke, headers=GUARD, data={})).status == 200

    path = bootstrap if action == "disarm" else image_path
    response = await request(app, "GET", path, headers=headers(path) if path == image_path else None,
                             on_chunk=after_chunk)
    assert len(response.test_chunks) == 1 and response.content_length == len(image)
    assert handler._transfers == 0 and not store._inflight
    if action == "release":
        restarted = OtaStore(environment.config, clock=lambda: environment.clock.now)
        try:
            release = restarted.view()["releases"][0]
            assert release["admin_revoked"] and not release["key_revoked"]
            assert restarted.assignment(DEVICE) is None
            assert (await request(app, "GET", image_path, headers=headers(image_path))).status == 404
            assert (await request(app, "GET", bootstrap)).status == 404
            assert (await request(admin, "PUT", f"/api/ota/releases/{sha}/reverify", headers=GUARD, data={})).status == 200
            assert restarted.assignment(DEVICE)
            assert (await request(app, "GET", bootstrap)).status == 404
        finally:
            restarted.workers.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["legacy-missing", "legacy-invalid", "legacy-different",
                                    "check-invalid", "check-different", "report-invalid", "report-different"])
async def test_bootstrap_url_is_invalidated_by_source_change(environment, source):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, _ = public_app(environment)

    supplied = {"missing": None, "invalid": "?", "different": "2.6.36"}
    kind, change = source.split("-")
    running = supplied[change]
    if kind == "legacy":
        assert store.legacy_post(DEVICE, BOARD, running, "ota_0") is None
    elif kind == "check":
        endpoint = PREFIX + "/check"
        response = await request(app, "GET", endpoint, headers={**headers(endpoint), "Device-Version": running})
        assert response.status == 200
    else:
        endpoint = PREFIX + "/report"
        response = await request(app, "POST", endpoint, headers=headers(endpoint), data=report(running=running))
        assert response.status == (200 if change == "different" else 400)
        assert store.view()["devices"][DEVICE]["running"] == "2.6.35"
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    assert (await request(app, "GET", path)).status == 404


@pytest.mark.asyncio
async def test_public_ota_fresh_proofs_bypass_source_limits_on_dedicated_workers(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    app, _ = public_app(environment)
    seen_workers = []

    def track(method):
        original = getattr(store, method)

        def call(*args, **kwargs):
            seen_workers.append((method, threading.current_thread().name))
            return original(*args, **kwargs)

        monkeypatch.setattr(store, method, call)

    for method in ("known", "assignment", "image_for", "report"):
        track(method)
    check = PREFIX + "/check"
    image = PREFIX + f"/images/{sha}.bin"
    update = PREFIX + "/report"
    remote = "198.51.100.71"

    # Bad proofs reach the upstream verifier. No-proof requests also exhaust the OTA source window.
    bad = {**headers(check), "Device-Auth": "invalid"}
    for _ in range(12):
        result = await request(app, "GET", check, headers=bad, remote=remote)
        if result.status == 429:
            break
        assert result.status == 401
    assert result.status == 429 and result.headers["Retry-After"]
    assert not seen_workers
    unsigned = {"Device-Id": DEVICE, "Client-Id": "test-client"}
    for _ in range(11):
        result = await request(app, "GET", check, headers=unsigned, remote=remote)
    assert result.status == 429
    seen_workers.clear()

    for method, endpoint, data in (("GET", check, None), ("GET", image, None), ("POST", update, report())):
        result = await request(app, method, endpoint, headers=headers(endpoint), data=data, remote=remote)
        assert result.status == 200
    assert {method for method, _ in seen_workers} == {"known", "assignment", "image_for", "report"}
    assert all(name.startswith("ota_") for _, name in seen_workers)


@pytest.mark.asyncio
async def test_public_ota_overload_refuses_without_waiting(environment, monkeypatch):
    monkeypatch.setattr("core.ota.workers.MAX_PENDING", 2)
    workers = environment.store.workers
    app, _ = public_app(environment)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def hold():
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)

    occupied = [workers.submit(hold), workers.submit(hold)]
    check = PREFIX + "/check"
    try:
        await asyncio.wait_for(entered.wait(), 2)
        bad = {**headers(check), "Device-Auth": "invalid"}
        rejected = await asyncio.wait_for(request(app, "GET", check, headers=bad, remote="198.51.100.72"), 1)
        assert rejected.status == 401
        response = await asyncio.wait_for(request(app, "GET", check, headers=headers(check)), 1)
        assert response.status == 503 and response.headers["Retry-After"] == "1"
        update = PREFIX + "/report"
        response = await asyncio.wait_for(request(app, "POST", update, headers=headers(update), data=report()), 1)
        assert response.status == 503 and response.headers["Retry-After"] == "1"
        assert workers._pending == 2
    finally:
        release.set()
        await asyncio.gather(*occupied)
    assert (await request(app, "GET", check, headers=headers(check))).status == 200


@pytest.mark.asyncio
async def test_public_ota_rejects_bad_shape_before_auth_or_store(environment, monkeypatch):
    app, _ = public_app(environment)
    lookup = Mock(side_effect=AssertionError("invalid request reached the OTA worker"))
    monkeypatch.setattr(environment.store.workers, "submit", lookup)
    check = PREFIX + "/check"
    missing_id = headers(check)
    missing_id.pop("Device-Id")
    assert (await request(app, "GET", check, headers=missing_id)).status == 401
    assert (await request(app, "GET", check, headers={"Device-Id": DEVICE})).status == 401
    assert (await request(app, "GET", check, headers={"Device-Id": DEVICE, "Client-Id": "test-client"})).status == 401
    bad_image = PREFIX + "/images/invalid.bin"
    assert (await request(app, "GET", bad_image, headers=headers(bad_image))).status == 404
    assert (await request(app, "GET", PREFIX + "/bootstrap/invalid.bin")).status == 404
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_key_revocation_aborts_an_active_transfer(environment, monkeypatch):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, sha)
    path = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].removeprefix("https://mikrobi.istvan.io")
    app, handler = public_app(environment)
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def stalled_send(request, response, image, grant):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(handler, "_send_image", stalled_send)
    await app.startup()
    sending = asyncio.create_task(request(app, "GET", path))
    try:
        await asyncio.wait_for(started.wait(), 2)
        (environment.public / "release-1.pem").unlink()
        await asyncio.wait_for(cancelled.wait(), 3)
        with pytest.raises(asyncio.CancelledError):
            await sending
        assert store._inflight == {}
        assert store.view()["devices"][DEVICE]["bootstrap"] is None
        assert store.view()["releases"][0]["key_revoked"]
    finally:
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)
        await app.cleanup()


def test_reinstalled_key_requires_explicit_approval_even_between_scans(environment):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    key = environment.public / "release-1.pem"
    content = key.read_bytes()
    key.unlink()
    key.write_bytes(content)
    assert store.assignment(DEVICE) is None
    with pytest.raises(ValueError, match="key is revoked"):
        store.reverify(sha)
    store.reenable_key("release-1")
    assert store.assignment(DEVICE)


def test_key_revocation_persists_across_file_restore_and_applies_to_every_release(environment):
    store = environment.store
    shared_key = environment.public / "release-1.pem"
    (environment.public / "release-2.pem").write_bytes(shared_key.read_bytes())
    boot_files, boot_sha = environment.signed(BOOTSTRAP_VERSION)
    signed_files, signed_sha = environment.signed()
    other_files, other_sha = environment.signed("2.6.38", key_id="release-2")
    for files in (boot_files, signed_files, other_files):
        store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, boot_sha)
    token = store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")["url"].rsplit("/", 1)[-1].removesuffix(".bin")
    store.policy(DEVICE, True, "stable", signed_sha)
    parked = shared_key.rename(environment.public.with_name("parked-release-1.pem"))
    try:
        with pytest.raises(ValueError, match="unavailable"):
            store.policy(DEVICE, True, "stable", signed_sha)
    finally:
        parked.rename(shared_key)

    restarted = OtaStore(environment.config, clock=lambda: environment.clock.now)
    try:
        assert restarted.view()["signing_keys"] == [{"id": "release-1", "revoked": True},
                                                   {"id": "release-2", "revoked": False}]
        assert not restarted.release_trusted(boot_sha)
        assert not restarted.release_trusted(signed_sha)
        assert restarted.release_trusted(other_sha)
        with pytest.raises(ValueError, match="key is revoked"):
            restarted.reverify(signed_sha)
        restarted.revoke(boot_sha)
        restarted.reenable_key("release-1")
        assert restarted.release_trusted(signed_sha)
        assert not restarted.release_trusted(boot_sha)
        assert not restarted.bootstrap_valid(token)
    finally:
        restarted.workers.close()


def test_key_directory_move_and_restore_between_scans_revokes_key(environment):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    parked = environment.public.rename(environment.public.with_name("parked-public"))
    parked.rename(environment.public)
    assert not store.release_trusted(sha)
    assert store.view()["signing_keys"] == [{"id": "release-1", "revoked": True}]
    store.reenable_key("release-1")
    assert store.release_trusted(sha)


def test_migration_promotes_old_release_revocation_to_key_revocation(environment):
    store = environment.store
    files, sha = environment.signed()
    store.upload(tar(files))
    boot_files, boot_sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(boot_files))
    with store._db() as db:
        stamp = db.execute("SELECT stamp FROM signing_key WHERE id = 'release-1'").fetchone()[0]
        db.execute("DELETE FROM signing_key")
        db.execute("DROP INDEX release_key_id")
        db.execute("ALTER TABLE release DROP COLUMN key_id")
        db.execute("ALTER TABLE release ADD COLUMN revoked_at REAL")
        db.execute("ALTER TABLE release ADD COLUMN key_stamp TEXT")
        db.execute("UPDATE release SET key_stamp = ?", (stamp,))
        db.execute("UPDATE release SET revoked_at = ? WHERE sha = ?", (environment.clock.now, sha))
    migrated = OtaStore(environment.config, clock=lambda: environment.clock.now)
    try:
        assert not migrated.release_trusted(sha)
        assert not migrated.release_trusted(boot_sha)
        migrated.reenable_key("release-1")
        assert migrated.release_trusted(sha)
        assert migrated.release_trusted(boot_sha)
    finally:
        migrated.workers.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("wire_format", "mqtt"), [("pcm", False), ("opus", False), ("pcm", True)])
async def test_ingress_tags_dequeued_consent_pcm_across_fresh_listen(monkeypatch, offline_logging, wire_format, mqtt):
    from core.handle import receiveAudioHandle as receive

    # Load the real ingress methods without initializing MCP or importing optional plugins.
    path = Path(__file__).parents[1] / "core" / "connection.py"
    spec = importlib.util.spec_from_file_location("ota_pcm_connection", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "core.providers.tools.unified_tool_handler": SimpleNamespace(UnifiedToolHandler=Mock()),
        "plugins_func.loadplugins": SimpleNamespace(auto_import_modules=Mock()),
    }):
        spec.loader.exec_module(module)
    conn = module.ConnectionHandler.__new__(module.ConnectionHandler)
    conn.bind_completed_event = asyncio.Event()
    conn.bind_completed_event.set()
    conn.need_bind = conn.client_aec = False
    conn.audio_format, conn.conn_from_mqtt_gateway = wire_format, mqtt
    conn._asr_ready = True
    conn._pending_audio_lock = threading.Lock()
    conn.asr_audio_queue = Queue()
    conn.reset_audio_states = Mock()
    conn._decode_opus_packet = Mock(return_value=b"pcm!")
    conn.session_id = "consent-listen"
    conn.ota_store, conn.ota_verified = object(), True
    conn.vad = SimpleNamespace(is_vad=Mock(return_value=False))
    conn.asr = SimpleNamespace(receive_audio=AsyncMock())
    monkeypatch.setattr(receive.barge_in, "intercept", Mock(return_value=False))
    monkeypatch.setattr(receive, "no_voice_close_connect", AsyncMock())
    monkeypatch.setattr(receive.follow_up, "check", AsyncMock())

    packet = (b"\0" * 16 if mqtt else b"") + b"pcm!"
    session = consent.begin(conn, "a" * 32)
    consent.listen_start(conn, "manual")
    await conn._route_message(packet)
    await receive.handleAudioMessage(conn, conn.asr_audio_queue.get_nowait())
    conn.asr.receive_audio.assert_awaited_once_with(conn, b"pcm!", False)
    conn.asr.receive_audio.reset_mock()

    await conn._route_message(packet)
    dequeued_before_close = conn.asr_audio_queue.get_nowait()
    assert dequeued_before_close.session is session
    consent.end(conn, session)
    await conn._route_message(packet)
    dequeued_during_guard = conn.asr_audio_queue.get_nowait()
    consent.listen_start(conn, "manual", "fresh-listen")
    assert not consent.blocked(conn)
    for frame in (dequeued_before_close, dequeued_during_guard):
        await receive.handleAudioMessage(conn, frame)
    conn.asr.receive_audio.assert_not_awaited()

    await conn._route_message(packet)
    ordinary = conn.asr_audio_queue.get_nowait()
    assert type(ordinary) is bytes
    await receive.handleAudioMessage(conn, ordinary)
    conn.asr.receive_audio.assert_awaited_once_with(conn, b"pcm!", False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "resumes"), [
    ({"state": "start", "mode": "manual"}, False),
    ({"state": "start", "mode": "manual", "session_id": "old"}, False),
    ({"state": "detect", "text": "ordinary speech"}, False),
    ({"state": "start", "mode": "manual", "session_id": "new"}, True),
    ({"state": "detect", "text": "robi"}, True),
])
async def test_only_a_wake_or_new_listen_id_resumes_input_during_guard(monkeypatch, offline_logging, message, resumes):
    from core.handle import receiveAudioHandle as receive
    from core.handle.textHandler import listenMessageHandler

    conn = SimpleNamespace(ota_store=object(), ota_verified=True, logger=Mock(),
                           config={"wakeup_words": ["robi"]}, headers={}, ota_epoch=1, session_id="old",
                           websocket=SimpleNamespace(send=AsyncMock()), client_listen_mode="manual",
                           discard_queued_audio=Mock(), reset_audio_states=Mock(), client_aec=False,
                           vad=SimpleNamespace(is_vad=Mock(return_value=False)),
                           asr=SimpleNamespace(receive_audio=AsyncMock()))
    old = consent.begin(conn, "f" * 32)
    captured = consent.snapshot(conn)
    consent.end(conn, old)
    assert consent.blocked(conn)
    monkeypatch.setattr(listenMessageHandler.voiceid, "invalidate", Mock())
    chat = AsyncMock()
    monkeypatch.setattr(listenMessageHandler, "startToChat", chat)
    monkeypatch.setattr(listenMessageHandler, "enqueue_asr_report", Mock())
    conn.reset_audio_states.reset_mock()
    await listenMessageHandler.ListenTextMessageHandler().handle(conn, message)
    assert consent.blocked(conn) is not resumes
    assert consent.stale(conn, captured)
    if not resumes:
        await receive.handleAudioMessage(conn, b"late consent pcm")
        conn.asr.receive_audio.assert_not_awaited()
        conn.reset_audio_states.assert_not_called()
        chat.assert_not_awaited()
    else:
        conn.reset_audio_states.assert_called_once()
        if message["state"] == "detect":
            chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_retained_reply_stops_dropping_pcm_when_guard_expires(monkeypatch, offline_logging):
    from core.handle import receiveAudioHandle as receive

    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(consent, "time", SimpleNamespace(monotonic=lambda: clock.now))
    asr = SimpleNamespace(receive_audio=AsyncMock())
    conn = SimpleNamespace(asr=asr, vad=SimpleNamespace(is_vad=Mock(return_value=False)),
                           ota_store=object(), ota_verified=True, client_aec=False)
    monkeypatch.setattr(receive.barge_in, "intercept", Mock(return_value=False))
    monkeypatch.setattr(receive, "no_voice_close_connect", AsyncMock())
    monkeypatch.setattr(receive.follow_up, "check", AsyncMock())

    session = consent.begin(conn, "e" * 32)
    captured = consent.snapshot(conn)
    consent.end(conn, session)
    assert conn.ota_reply is session
    await receive.handleAudioMessage(conn, b"tail")
    asr.receive_audio.assert_not_awaited()

    clock.now += consent.QUIET_PERIOD
    await receive.handleAudioMessage(conn, b"ordinary")
    asr.receive_audio.assert_awaited_once_with(conn, b"ordinary", False)
    assert conn.ota_reply is None
    assert consent.stale(conn, captured)


def test_migration_clears_unordered_running_values_and_old_arms(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.policy(DEVICE, True, "stable", sha)
    store.bootstrap(DEVICE, sha)
    with store._db() as db:
        db.execute("ALTER TABLE device DROP COLUMN observation")
        db.execute("ALTER TABLE bootstrap DROP COLUMN source_version")
    migrated = OtaStore(environment.config, clock=lambda: environment.clock.now)
    try:
        assert migrated.assignment(DEVICE) is None
        row = migrated.view()["devices"][DEVICE]
        assert row["running"] is None and row["bootstrap"] is None
        assert row["pin"] == sha
        migrated.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
        assert migrated.assignment(DEVICE) is not None
    finally:
        migrated.workers.close()


def test_older_releases_require_board_reverification(environment, monkeypatch):
    store = environment.store
    correct, correct_sha = environment.signed(BOOTSTRAP_VERSION)
    wrong, wrong_sha = environment.signed(image=app_image(board=b"different-board"))
    store.upload(tar(correct))
    with monkeypatch.context() as old_validator:
        old_validator.setattr("core.ota.release.application_version", lambda image, board: "2.6.37")
        store.upload(tar(wrong))
    store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
    store.bootstrap(DEVICE, correct_sha)
    store.policy(DEVICE, True, "stable", wrong_sha)
    with store._db() as db:
        db.execute("UPDATE release SET board_verified = 1")
    migrated = OtaStore(environment.config, clock=lambda: environment.clock.now)
    try:
        assert migrated.assignment(DEVICE) is None
        assert migrated.view()["devices"][DEVICE]["bootstrap"] is None
        migrated.upload(tar(correct))
        assert not migrated.release_trusted(correct_sha)
        migrated.reverify(correct_sha)
        assert migrated.release_trusted(correct_sha)
        with pytest.raises(ValueError, match="board ID"):
            migrated.reverify(wrong_sha)
        assert migrated.assignment(DEVICE) is None
    finally:
        migrated.workers.close()


def _device_row(store, device=DEVICE):
    with store._db() as db:
        row = db.execute("SELECT board, running, slot, observation FROM device WHERE id = ?", (device,)).fetchone()
    return dict(row) if row else None


def _arm_bootstrap(environment):
    store = environment.store
    files, sha = environment.signed(BOOTSTRAP_VERSION)
    store.upload(tar(files))
    store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")
    store.bootstrap(DEVICE, sha)
    return store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")["url"]


def test_boot_deadline_bounds_the_store_lock(environment):
    store = environment.store
    held, release = threading.Event(), threading.Event()

    def hold():
        with store._lock:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(5)
        started = time.monotonic()
        with pytest.raises(OtaDeadline):
            store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1", deadline=started + 0.1)
        assert time.monotonic() - started < 1.0
        with pytest.raises(OtaDeadline):
            store.assignment(DEVICE, deadline=time.monotonic() + 0.05)
    finally:
        release.set()
        holder.join(5)
    assert _device_row(store) is None


def test_expired_boot_deadline_takes_no_lock_and_writes_nothing(environment):
    store = environment.store
    with pytest.raises(OtaDeadline):
        store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1", deadline=time.monotonic() - 1)
    assert _device_row(store) is None
    assert store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1", deadline=time.monotonic() + 5) is None
    assert _device_row(store)["running"] == "2.6.0-r35b"


def test_stale_boot_call_never_commits_or_deletes_a_newer_arm(environment, monkeypatch):
    store = environment.store
    url = _arm_bootstrap(environment)
    before = _device_row(store)
    observe = store._observe

    def slow_observe(*args, **kwargs):
        result = observe(*args, **kwargs)
        time.sleep(0.2)  # The handler gives up while this worker still holds the transaction.
        return result

    monkeypatch.setattr(store, "_observe", slow_observe)
    # A different running version would normally record the boot and delete the arm.
    with pytest.raises(OtaDeadline):
        store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0", deadline=time.monotonic() + 0.05)
    monkeypatch.setattr(store, "_observe", observe)
    assert _device_row(store) == before
    arm = store.view()["devices"][DEVICE]["bootstrap"]
    assert arm is not None and arm["downloads"] == 0
    # The next boot gets the same, still valid offer.
    firmware = store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1", deadline=time.monotonic() + 5)
    assert firmware["url"] == url and firmware["force"] == 1


def test_discarded_offer_keeps_the_arm_and_token(environment):
    store = environment.store
    url = _arm_bootstrap(environment)
    # The worker finished, but the handler had already answered without the offer.
    assert store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")["url"] == url
    arm = store.view()["devices"][DEVICE]["bootstrap"]
    assert arm is not None and arm["downloads"] == 0
    assert store.legacy_post(DEVICE, BOARD, "2.6.0-r35b", "ota_1")["url"] == url


def _voice_conn(environment, *, features=None, verified=True):
    return SimpleNamespace(ota_verified=verified, ota_store=environment.store, device_id=DEVICE.upper(),
                           features=features, close_after_chat=False,
                           websocket=SimpleNamespace(send=AsyncMock()))


def _offered(store):
    with store._db() as db:
        return db.execute("SELECT offer_now FROM device WHERE id = ?", (DEVICE,)).fetchone()["offer_now"]


@pytest.mark.asyncio
async def test_voice_status_reports_running_and_available_versions(environment):
    from core.ota.voice import answer

    store = environment.store
    assert store.update_status(DEVICE) == dict(running=None, available=None, state=None)
    store.legacy_post(DEVICE, BOARD, "2.6.38", "ota_1")
    result = await answer(_voice_conn(environment), "status")
    assert "2.6.38" in result and "No newer version" in result
    files, sha = environment.signed("2.6.39")
    store.upload(tar(files))
    store.policy(DEVICE, True, "stable", sha)
    assert store.update_status(DEVICE)["available"] == "2.6.39"
    result = await answer(_voice_conn(environment), "status")
    assert "2.6.39" in result and "action=offer" in result
    assert _offered(store) == 0  # Reading the status never offers anything.


@pytest.mark.asyncio
async def test_voice_offer_only_flags_and_polls_a_capable_robot(environment):
    from core.ota.voice import answer

    store = environment.store
    store.legacy_post(DEVICE, BOARD, "2.6.38", "ota_1")
    conn = _voice_conn(environment)
    result = await answer(conn, "offer")
    assert "no update" in result and not conn.websocket.send.called
    files, sha = environment.signed("2.6.39")
    store.upload(tar(files))
    store.policy(DEVICE, True, "stable", sha)
    # 2.6.38 asks only after power-on: nothing is flagged and the user is told to power-cycle.
    with patch("core.ota.voice.budapest_hour", return_value=12):
        result = await answer(conn, "offer")
    assert "switch the robot off and on" in result
    assert _offered(store) == 0 and not conn.websocket.send.called and not conn.close_after_chat
    conn = _voice_conn(environment, features={"mikrobi_ota_offer": True})
    with patch("core.ota.voice.budapest_hour", return_value=21):
        assert "between 8:00 and 20:00" in await answer(conn, "offer")
    assert _offered(store) == 0 and not conn.websocket.send.called
    with patch("core.ota.voice.budapest_hour", return_value=12):
        result = await answer(conn, "offer")
    assert "will be offered" in result
    assert _offered(store) == 1 and conn.close_after_chat
    conn.websocket.send.assert_awaited_once_with(json.dumps({"type": "ota", "op": "check"}))

    # A lost "offered" report: the queued "declined" alone clears the flag, so "nem" is never asked again.
    assignment_id = store.assignment(DEVICE)["id"]
    store.report(DEVICE, report(state="declined", assignment_id=assignment_id, target="2.6.39", running="2.6.38"))
    assert _offered(store) == 0

    # Without the poll request the flag is withdrawn instead of surfacing at some later check.
    conn = _voice_conn(environment, features={"mikrobi_ota_offer": True})
    conn.websocket.send.side_effect = ConnectionError
    with patch("core.ota.voice.budapest_hour", return_value=12):
        assert "could not be requested" in await answer(conn, "offer")
    assert _offered(store) == 0 and not conn.close_after_chat


@pytest.mark.asyncio
async def test_voice_update_tool_is_closed_to_unverified_and_demo_connections(environment):
    from core.agent_policy import AgentPolicy
    from core.ota.voice import answer, enabled

    store = environment.store
    store.legacy_post(DEVICE, BOARD, "2.6.38", "ota_1")
    conn = _voice_conn(environment, features={"mikrobi_ota_offer": True}, verified=False)
    assert not enabled(conn)
    result = await answer(conn, "offer")
    assert "not available" in result and not conn.websocket.send.called
    assert not AgentPolicy(demo=True).allows("server_plugin", "firmware_update")
    assert AgentPolicy().allows("server_plugin", "firmware_update")


def test_voice_offer_hours_follow_the_robot_dst_rule():
    from datetime import datetime, timezone

    from core.ota.voice import budapest_hour

    assert budapest_hour(datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)) == 8  # CET
    assert budapest_hour(datetime(2026, 7, 1, 18, 0, tzinfo=timezone.utc)) == 20  # CEST
    assert budapest_hour(datetime(2026, 3, 29, 0, 59, tzinfo=timezone.utc)) == 1  # before the switch
    assert budapest_hour(datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc)) == 3   # after it
    assert budapest_hour(datetime(2026, 10, 25, 0, 59, tzinfo=timezone.utc)) == 2
    assert budapest_hour(datetime(2026, 10, 25, 1, 0, tzinfo=timezone.utc)) == 2  # 03:00 CEST -> 02:00 CET

def _ota_transcript(monkeypatch, loop_turn=True):
    from core.providers.asr import azure_stream

    reason = SimpleNamespace(NoMatch=1, RecognizedSpeech=2)
    monkeypatch.setattr(azure_stream, "sdk", SimpleNamespace(ResultReason=reason))
    conn = SimpleNamespace(asr_audio=[b"pcm"], reset_audio_states=Mock(), stop_event=asyncio.Event())
    conn.ota_reply = conn.ota_session = consent.Consent("a" * 32, time.monotonic() + 6)
    turn = azure_stream._Turn(conn)

    def hear(text, final=True):
        status = reason.NoMatch if text is None else reason.RecognizedSpeech
        result = SimpleNamespace(text=text or "", offset=0, duration=0, reason=status, no_match_details=None)
        turn.result.update(SimpleNamespace(result=result), final)

    return azure_stream, conn, turn, hear


@pytest.mark.asyncio
@pytest.mark.parametrize("said, decision", [("Igen.", "igen"), ("Nem.", "nem"), ("Rendben!", "rendben")])
async def test_ota_reply_quick_yes_or_no_ends_the_window_at_the_first_final(monkeypatch, offline_logging,
                                                                             said, decision):
    azure_stream, conn, turn, hear = _ota_transcript(monkeypatch)
    provider = object.__new__(azure_stream.ASRProvider)
    provider._finish = AsyncMock()
    hear(said)
    await asyncio.sleep(0)
    assert turn.result.ready.is_set() and turn.result.first_final.lower().strip(".!") == decision
    await asyncio.wait_for(provider._watch(turn), 1)
    provider._finish.assert_awaited_once_with(turn, "final", 0)


@pytest.mark.asyncio
async def test_ota_reply_noise_or_filler_first_keeps_the_window_open(monkeypatch, offline_logging):
    _, _, turn, hear = _ota_transcript(monkeypatch)
    hear(None)            # Noise: Azure NoMatch.
    hear("öö", final=False)
    hear("Öö...")         # A filler before the answer.
    hear("hmm, ö")
    await asyncio.sleep(0)
    assert turn.result.first_final is None and not turn.result.ready.is_set()
    hear("igen")
    await asyncio.sleep(0)
    assert turn.result.first_final == "igen" and turn.result.ready.is_set()
    hear("nem")  # A later final never replaces the decision.
    assert turn.result.first_final == "igen"


@pytest.mark.asyncio
async def test_ota_reply_background_sentence_before_a_yes_ends_unclear(monkeypatch, offline_logging):
    # A TV line followed by a lone "Oké." must not install: the first real reply decides.
    _, _, turn, hear = _ota_transcript(monkeypatch)
    hear("a holnapi időjárás borús lesz")
    hear("Oké.")
    await asyncio.sleep(0)
    assert turn.result.ready.is_set()
    assert consent.classify(turn.result.first_final) == "unclear"


@pytest.mark.asyncio
async def test_ota_reply_stop_wait_ignores_late_fillers_until_the_answer(monkeypatch, offline_logging):
    _, _, turn, hear = _ota_transcript(monkeypatch)
    turn.result.waiting = True  # listen stop: _finish waits for the answer or the end of the stream.
    hear("öö")
    hear(None)
    await asyncio.sleep(0)
    assert not turn.result.ready.is_set()
    hear("igen")
    await asyncio.sleep(0)
    assert turn.result.ready.is_set() and turn.result.first_final == "igen"


@pytest.mark.asyncio
async def test_ota_reply_silence_or_unclear_at_stop_is_unclear_without_waiting(monkeypatch, offline_logging):
    _, conn, turn, hear = _ota_transcript(monkeypatch)
    hear("ö")
    await asyncio.sleep(0)
    assert not turn.result.ready.is_set()
    turn.result.waiting = True  # listen stop: only the end of the stream ends the wait.
    turn.result.session_stopped(None)
    await asyncio.sleep(0)
    assert turn.result.ready.is_set() and turn.result.first_final is None


@pytest.mark.asyncio
async def test_ota_reply_after_button_end_sends_no_decision(monkeypatch, offline_logging, tmp_path):
    from core.providers.asr import azure_stream

    provider = object.__new__(azure_stream.ASRProvider)
    provider.output_dir = str(tmp_path)
    provider.delete_audio_file = True
    conn = SimpleNamespace(session_id="test", websocket=SimpleNamespace(send=AsyncMock()))
    session = consent.Consent("b" * 32, float("inf"))
    conn.ota_session = conn.ota_reply = session
    turn = azure_stream._Turn(conn, owner=consent.snapshot(conn))
    turn.result.failed = False
    turn.result.first_final = "igen"
    provider._turn = turn
    consent.end(conn, session)  # The robot sent "end" with button_yes while the answer was being evaluated.
    await provider._deliver(turn, [b"pcm"])
    conn.websocket.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_ota_reply_decision_log_has_counts_but_no_text(offline_logging):
    logger = Mock()
    conn = SimpleNamespace(session_id="test", websocket=SimpleNamespace(send=AsyncMock()), logger=logger)
    session = consent.Consent("c" * 32, time.monotonic() + 5, started=time.monotonic() - 1.2, frames=20, voiced=7)
    conn.ota_session = conn.ota_reply = session
    await consent.finish(conn, session, "igen kérlek")
    line = logger.bind.return_value.info.call_args.args[0]
    assert line.startswith("OTA reply yes after 1.") and "20 frames, 7 voiced" in line and "igen" not in line
