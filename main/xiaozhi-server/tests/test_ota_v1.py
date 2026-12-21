"""Offline OTA tests. Dispatch requests through aiohttp without opening a socket."""

import base64
import hashlib
import io
import json
import secrets
import tarfile
import time
import unicodedata
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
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
from core.ota.store import BOOTSTRAP_TTL, HISTORY_LIMIT, IMAGE_GRACE, OtaStore

DEVICE = "aa:bb:cc:dd:ee:ff"
OTHER = "aa:bb:cc:dd:ee:01"
KEY = bytes(range(32))
GUARD = {"X-Robi-Admin": "1"}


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


@pytest.fixture
def environment(tmp_path, monkeypatch):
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
    clock = SimpleNamespace(now=10000)
    store = OtaStore(config, clock=lambda: clock.now)

    def signed(version="2.6.37", *, board=BOARD, image=None, fields=None):
        image = image if image is not None else f"ESP application {version}".encode()
        sha = hashlib.sha256(image).hexdigest()
        manifest = ["mikrobi-ota-v1", "release-1", board, version, str(len(image)), sha]
        for index, value in (fields or {}).items():
            manifest[index] = value
        exact = "\n".join(manifest).encode()
        der = key.sign(exact, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der)
        sig = base64.urlsafe_b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).rstrip(b"=")
        metadata = dict(key_id="release-1", board=board, version=version, size=len(image), sha256=sha,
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
    for name, corrupted in [
        ("app.bin", files["app.bin"] + b"b"), ("manifest.txt", files["manifest.txt"] + b"\n"),
        ("signature.b64u", b"B" + files["signature.b64u"][1:]), ("release.json", b"{}"),
        ("../app.bin", b"bad"),
    ]:
        with pytest.raises(ValueError):
            store.upload(tar({**files, name: corrupted}))
    release = store.upload(tar(files))
    path = store.images / f"{sha}.bin"
    assert path.read_bytes() == files["app.bin"]
    assert store.upload(tar(files)) == release
    other_files, _ = environment.signed(image=b"different image")
    with pytest.raises(ValueError):
        store.upload(tar(other_files))
    assert OtaStore(environment.config).view()["releases"] == [release]
    assert store.assignment(DEVICE) is None


@pytest.mark.parametrize(("text", "expected"), [
    *((phrase, "yes") for phrase in sorted(consent.YES)),
    *((phrase, "no") for phrase in sorted(consent.NO)),
    (" „IGEN   KÉRLEK!” ", "yes"), (unicodedata.normalize("NFD", "később"), "no"),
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


async def request(app, method, path, *, headers=None, raw=None, data=None, remote="127.0.0.1"):
    headers = dict(headers or {})
    if data is not None:
        raw = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    mock = make_mocked_request(method, path, headers=headers, app=app)
    stream = StreamReader(mock.protocol, limit=MAX_BUNDLE + 8192)
    stream.feed_data(raw or b"")
    stream.feed_eof()
    req = make_mocked_request(method, path, headers=headers, payload=stream, app=app).clone(remote=remote)
    try:
        return await app._handle(req)
    except web.HTTPException as exc:
        return exc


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
    assert response.body == files["app.bin"]
    assert response.content_type == "application/octet-stream"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.content_length == len(response.body)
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

    environment.config["server"]["auth"]["device_auth"]["mode"] = "off"
    assert (await request(app, "GET", check, headers=headers(check))).status == 401


def test_history_is_bounded_and_stale_duplicate_cannot_change_status(environment):
    store = environment.store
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
    send = AsyncMock()
    monkeypatch.setattr(handler, "_send_bootstrap", send)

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
        assert send.await_args.args[-1] == files["app.bin"]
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
    assert (await request(app, "GET", path)).status == 404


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
    response = await request(app, "POST", "/disabled", headers=legacy_headers, data=payload)
    assert json.loads(response.text)["firmware"]["url"].endswith(name)
    environment.store.bootstrap(DEVICE, sha)
    response = await request(app, "POST", "/enabled", headers=legacy_headers, data=payload)
    assert json.loads(response.text)["firmware"]["force"] == 1
    assert response.headers["Cache-Control"] == "no-store"
    assert environment.store.view()["devices"][DEVICE]["slot"] == "ota_1"
    assert (await request(app, "GET", "/enabled/" + name)).status == 404
    assert isinstance(await request(app, "GET", "/disabled/" + name), web.FileResponse)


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
    for flag in ("story_active", "client_is_speaking"):
        setattr(conn, flag, True)
        await dispatch(message)
        assert last()["op"] == "busy"
        setattr(conn, flag, False)
    await dispatch(message)
    assert last()["op"] == "ready"
    active = conn.ota_session
    await consent.finish(conn, active, "igen")
    assert last()["decision"] == "yes"
    calls = conn.websocket.send.await_count
    await consent.finish(conn, active, "nem")
    assert conn.websocket.send.await_count == calls
    message["action"] = "rollback"
    await dispatch(message)
    active = conn.ota_session
    await dispatch({"op": "end", "offer_id": message["offer_id"], "result": "button_yes"})
    await consent.finish(conn, active, "igen")
    assert last()["op"] == "ready"
    await dispatch(message)
    active = conn.ota_session
    active.deadline = 0
    await active.timer
    assert last()["decision"] == "unclear" and conn.ota_session is None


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
    for final, partial, expected in [(["igen"], "", "yes"), ([], "igen", "unclear"), (["igen"], "de", "unclear")]:
        session = consent.Consent("e" * 32, float("inf"))
        conn.ota_session = conn.ota_reply = session
        turn = azure_stream._Turn(conn, ota_reply=session)
        turn.result.failed = False
        turn.result.finals = final
        turn.result.partial = partial
        turn.result.status = "Partial" if partial else "Success"
        provider._turn = turn
        await provider._deliver(turn, [b"pcm"])
        assert json.loads(conn.websocket.send.await_args.args[0])["decision"] == expected
        assert conn.ota_session is None
