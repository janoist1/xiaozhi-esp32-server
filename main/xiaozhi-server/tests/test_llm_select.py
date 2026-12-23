"""The owner's choice of the language model: storage, the places that follow it, and the admin route."""
import asyncio
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from aiohttp import web

from core import utils
from core.admin import model as admin_model
from core.admin.server import STATIC, create_app
from core.demo.config import DemoSettings
from core.device_scope import ScopeRegistry, project_config
from core.portal import routes
from core.utils import llm_select
from tests.ai_robot_paths import load_module
from tests.test_admin_api import GUARD, Client

OLD, NEW = llm_select.MODELS
A, B = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
WARM = "X-Gateway-Keep-Warm"


def entry(model="claude/" + OLD, **extra):
    return {"type": "openai", "base_url": "http://gateway.test/v1", "api_key": "test-key", "model_name": model, **extra}


def config():
    return {"selected_module": {"LLM": "main", "VLLM": "eyes", "TTS": "voice", "ASR": "speech"},
            "LLM": {"main": entry(), "other": entry("nanogpt/anthropic/claude-sonnet-5.5"), "pinned": entry()},
            "VLLM": {"eyes": entry("claude/sonnet")},
            "TTS": {"voice": {"type": "azure", "api_key": "k", "region": "test"}},
            "ASR": {"speech": {"type": "azure", "api_key": "k", "region": "test"}},
            "server": {"auth": {"enabled": True, "known_devices_file": "known.txt"}, "auth_key": "test"},
            "history": {"enabled": False}, "memories": {"enabled": True}, "plugins": {}, "exit_commands": [],
            "Intent": {"function_call": {"type": "function_call", "functions": []}}, "xiaozhi": {}, "prompt": "p",
            "_households": {"devices": {A: {"household": "home"}}, "households": {"home": {}, "away": {}},
                            "profiles": {}}}


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    llm_select.reset_cache()
    yield
    llm_select.reset_cache()


@pytest.fixture
def factory(monkeypatch):
    """Real OpenAI providers, without the logger that needs data/.config.yaml."""
    with patch.dict(sys.modules, {"config.logger": NS(setup_logging=Mock), "core.utils.util": Mock(),
                                  "core.providers.llm.base": NS(LLMProviderBase=object)}):
        provider = load_module("llm_openai", "llm_select_openai")
        guard = load_module("llm_guard", "llm_select_guard")
    make = Mock(side_effect=lambda kind, options: provider.LLMProvider(options))
    monkeypatch.setattr(utils, "llm", NS(create_instance=make), raising=False)
    monkeypatch.setitem(sys.modules, "core.utils.llm_guard", guard)
    return make


@pytest.fixture
def gateway(monkeypatch):
    """Record the requests of the real client. The answer can be changed by a test."""
    state = NS(requests=[], reply=lambda request: httpx.Response(200, json={
        "id": "1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Rendben."}}]}))

    def send(client, request, **kwargs):
        state.requests.append(request)
        response = state.reply(request)
        response.request = request
        return response

    monkeypatch.setattr(httpx.Client, "send", send)
    return state


def modules_initialize():
    names = ("tts", "intent", "memory", "vad", "asr")
    with patch.dict(sys.modules, {"config.logger": NS(setup_logging=Mock)}), \
            patch.multiple(utils, create=True, **{n: Mock() for n in names}):
        sys.modules.pop("llm_select_modules", None)
        return load_module("modules_initialize", "llm_select_modules")


def websocket_server(cfg):
    stubs = {n: Mock() for n in ("config.logger", "config.config_loader", "core.connection", "websockets",
                                 "core.utils.util", "core.utils.modules_initialize")}
    with patch.dict(sys.modules, stubs):
        sys.modules.pop("llm_select_ws", None)
        ws = load_module("websocket_server", "llm_select_ws")
    ws.initialize_modules = modules_initialize().initialize_modules
    ws.turn_record = Mock()
    with patch.dict(cfg, selected_module={"LLM": cfg["selected_module"]["LLM"]}):
        return ws, ws.WebSocketServer(cfg)


# ---------------------------------------------------------------- storage
def test_store_and_restart():
    assert llm_select.choice() is None
    for bad in ("sonnet", "claude/" + NEW, "claude-opus-5-6", "", None):
        with pytest.raises(ValueError):
            llm_select.store(bad)
    assert not Path(llm_select.SELECT_PATH).exists()
    llm_select.store(NEW)
    llm_select.reset_cache()
    assert llm_select.choice() == NEW
    assert json.loads(Path(llm_select.SELECT_PATH).read_text())["model"] == NEW
    assert [p.name for p in Path("data/admin").iterdir()] == ["llm_model.json"]


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '{"model": 3}', '{"model": ["a"]}', '{"model": "sonnet"}',
                                  '{"model": "claude-sonnet-4-0"}', "\udcff"])
def test_damaged_or_retired_choice_means_the_config(text):
    path = Path(llm_select.SELECT_PATH)
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    assert llm_select.choice() is None
    assert llm_select.effective(config(), "main")["model_name"] == "claude/" + OLD


def test_failed_write_keeps_the_old_choice(monkeypatch):
    llm_select.store(OLD)
    monkeypatch.setattr("core.utils.history_store.os.replace", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        llm_select.store(NEW)
    assert llm_select.choice() == OLD
    llm_select.reset_cache()
    assert llm_select.choice() == OLD


# ---------------------------------------------------------------- where it applies
@pytest.mark.parametrize("configured,expected", [
    ("claude/" + OLD, "claude/" + NEW), (OLD, NEW), ("claude/sonnet", "claude/" + NEW),
    ("claude", "claude"), ("claude/opus", "claude/opus"), ("claude/claude-opus-5-6", "claude/claude-opus-5-6"),
    ("nanogpt/anthropic/claude-sonnet-5.5", "nanogpt/anthropic/claude-sonnet-5.5"), ("gpt-5", "gpt-5")])
def test_prefix_and_foreign_models(configured, expected):
    cfg = config()
    cfg["LLM"]["main"] = cfg["VLLM"]["eyes"] = original = entry(configured)
    llm_select.store(NEW)
    for kind, name in (("LLM", "main"), ("VLLM", "eyes")):
        result = llm_select.effective(cfg, name, kind)
        assert result["model_name"] == expected
        assert (result is original) == (configured == expected)
        assert (llm_select.KEEP_WARM in result) == (kind == "LLM" and expected.endswith(NEW))
    assert original == entry(configured)
    cfg["LLM"]["main"] = entry(type="ollama")
    assert llm_select.effective(cfg, "main") is cfg["LLM"]["main"]


def test_entry_named_on_purpose_keeps_its_model():
    cfg = config()
    llm_select.store(NEW)
    assert llm_select.effective(cfg, "pinned") is cfg["LLM"]["pinned"]


def test_keep_warm_header(factory, gateway):
    def headers(options):
        gateway.requests.clear()
        provider = utils.llm.create_instance("openai", options)
        sys.modules["core.utils.llm_guard"].harden_llm_client(provider, options)
        gateway.reply = lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"},
                                                 text="data: [DONE]\n\n")
        assert list(provider.response("s", [{"role": "user", "content": "x"}])) == []
        assert list(provider.response_with_functions("s", [{"role": "user", "content": "x"}], [])) == []
        assert len(gateway.requests) == 2
        return {r.headers.get(WARM) for r in gateway.requests}

    cfg = config()
    llm_select.configure(cfg)
    assert headers(llm_select.effective(cfg, "main")) == {"1"}  # configured and on the list
    assert headers(llm_select.effective(cfg, "other")) == {None}
    cfg["selected_module"]["LLM"] = "other"
    assert headers(llm_select.effective(cfg, "other")) == {None}
    cfg = config()
    cfg["LLM"]["main"] = entry("claude/sonnet")
    assert headers(llm_select.effective(cfg, "main")) == {None}  # an alias is not on the list
    llm_select.store(NEW)
    assert headers(llm_select.effective(cfg, "main")) == {"1"}
    assert llm_select.KEEP_WARM not in llm_select.effective(cfg, "eyes", "VLLM")


def test_only_the_current_model_is_kept_warm(factory, gateway):
    """Otherwise a conversation on the model before, or a profile with another one, moves the gateway's processes back and forth."""
    gateway.reply = lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, text="data: [DONE]\n\n")

    def marked(provider):
        gateway.requests.clear()
        list(provider.response("s", [{"role": "user", "content": "x"}]))
        return gateway.requests[0].headers.get(WARM) == "1"

    cfg = config()
    llm_select.configure(cfg)
    running = llm_select.shared("main", llm_select.effective(cfg, "main"))
    profile = config()
    profile["LLM"]["main"] = entry("claude/" + NEW)
    other = llm_select.shared("main", llm_select.effective(profile, "main"))
    assert (marked(running), marked(other)) == (True, False)
    llm_select.store(NEW)
    assert (marked(running), marked(other)) == (False, True)


def test_a_profile_that_selects_a_sonnet_follows_the_choice():
    cfg = config()
    cfg["selected_module"]["LLM"] = "pinned"
    llm_select.store(NEW)
    assert llm_select.effective(cfg, "pinned")["model_name"] == "claude/" + NEW


def test_vision_keeps_its_model_when_the_page_offers_no_choice():
    cfg = config()
    llm_select.store(NEW)
    cfg["selected_module"]["LLM"] = "other"
    assert not admin_model.view(cfg)["available"]
    assert llm_select.effective(cfg, "eyes", "VLLM") is cfg["VLLM"]["eyes"]


def test_a_slow_disk_does_not_hold_up_a_new_conversation(monkeypatch):
    llm_select.choice()
    writing, finish = threading.Event(), threading.Event()
    monkeypatch.setattr(llm_select, "atomic_json", lambda *_: (writing.set(), finish.wait(5)))
    job = threading.Thread(target=llm_select.store, args=(NEW,))
    job.start()
    assert writing.wait(5)
    seen = []
    reader = threading.Thread(target=lambda: seen.append(llm_select.choice()))
    reader.start()
    reader.join(1)
    finish.set()
    job.join(5)
    assert seen == [None] and llm_select.choice() == NEW


# ---------------------------------------------------------------- connections
def test_new_conversation_follows_and_a_running_one_keeps_its_model(factory):
    ws, server = websocket_server(config())
    startup = server._llm
    built_in = []
    make = factory.side_effect
    factory.side_effect = lambda *a: built_in.append(threading.get_ident()) or make(*a)

    async def connect():
        with patch.object(ws, "ConnectionHandler", Mock(return_value=NS(handle_connection=AsyncMock()))) as handler:
            await server._serve_robot(NS(closed=True), None, server.config)
        return handler.call_args.args[3]

    async def check():
        running = await connect()
        assert running is startup and not built_in
        llm_select.store(NEW)
        first, second = await asyncio.gather(connect(), connect())
        assert first is second and first is await connect()
        assert first.model_name == "claude/" + NEW and running.model_name == "claude/" + OLD
        assert len(built_in) == 1 and built_in[0] != threading.get_ident()
        llm_select.store(OLD)
        assert await connect() is startup

    asyncio.run(check())
    # After a restart the startup provider already has the chosen model, and the way back is cached too.
    llm_select.store(NEW)
    _, server = websocket_server(config())
    assert server._llm.model_name == "claude/" + NEW
    assert asyncio.run(server._current_llm()) is server._llm
    llm_select.store(OLD)
    back = asyncio.run(server._current_llm())
    assert back.model_name == "claude/" + OLD and asyncio.run(server._current_llm()) is back


def test_foreign_main_model_is_left_alone(factory):
    cfg = config()
    cfg["selected_module"]["LLM"] = "other"
    llm_select.store(NEW)
    _, server = websocket_server(cfg)
    assert asyncio.run(server._current_llm()) is server._llm
    assert server._llm.model_name == cfg["LLM"]["other"]["model_name"]


def test_isolated_robot_follows_and_its_session_survives_the_change(factory):
    cfg = config()
    registry = ScopeRegistry(cfg)
    cfg["_households"]["devices"][B] = {"household": "away"}
    try:
        scope = registry.resolve_robot(B)
        assert not scope.legacy
        initialize = modules_initialize().initialize_modules

        def provider():
            return initialize(Mock(), project_config(cfg, scope), init_llm=True)["llm"]

        assert provider().model_name == "claude/" + OLD
        llm_select.store(NEW)
        assert scope.current()
        changed = provider()
        assert changed.model_name == "claude/" + NEW and changed is provider()
    finally:
        registry.close()


def test_digest_follows_unless_it_names_its_own_model(factory):
    from core.utils.memory_digest import MemoryDigest

    cfg = config()
    digest = MemoryDigest(cfg, Mock())
    first = digest._provider()
    assert first.model_name == "claude/" + OLD and digest._provider() is first
    llm_select.store(NEW)
    assert digest._provider().model_name == "claude/" + NEW
    cfg["memories"]["llm"] = "pinned"
    assert MemoryDigest(cfg, Mock())._provider().model_name == "claude/" + OLD


@pytest.mark.parametrize("name,expected", [("main", NEW), ("pinned", OLD), (None, "connection")])
def test_memory_and_intent_models(factory, name, expected):
    from tests.test_robot_compat_scope import RobotCompatibility

    module = RobotCompatibility._connection(None)
    cfg = config()
    cfg["selected_module"].update(Memory="m", Intent="i")
    cfg["Memory"] = {"m": {"type": "mem_local_short", "llm": name}}
    cfg["Intent"] = {"i": {"type": "intent_llm", "llm": name}}
    llm_select.store(NEW)
    conn = NS(config=cfg, llm=NS(model_name="claude/connection"), memory=Mock(), intent=Mock(), logger=Mock(),
              device_id=A, read_config_from_api=False)
    module.ConnectionHandler._initialize_memory(conn)
    module.ConnectionHandler._initialize_intent(conn)
    for user in (conn.memory, conn.intent):
        assert user.set_llm.call_args.args[0].model_name == "claude/" + expected


def test_vision_follows():
    with patch.dict(sys.modules, {n: Mock() for n in ("config.logger", "config.config_loader", "core.utils.util",
                                                      "core.utils.vllm", "core.utils.auth", "plugins_func.register")}):
        vision = load_module("vision_handler", "llm_select_vision")
    vision.create_instance.return_value.response.return_value = "egy kutya"
    vision.Action.RESPONSE.name = "RESPONSE"
    handler = vision.VisionHandler(config())
    handler._verify_auth_token = Mock(return_value=(True, A))

    def used():
        parts = [NS(text=AsyncMock(return_value="q")), NS(read=AsyncMock(return_value=b"image"))]
        reader = NS(next=AsyncMock(side_effect=parts))
        request = NS(headers={"Device-Id": A}, multipart=AsyncMock(return_value=reader))
        assert asyncio.run(handler.handle_post(request)).status == 200
        return vision.create_instance.call_args.args[1]

    assert used() == entry("claude/sonnet")
    llm_select.store(NEW)
    assert used() == entry("claude/" + NEW)


def test_demo_does_not_follow(monkeypatch):
    monkeypatch.setenv("DEMO_TURNSTILE_SECRET", "test-secret")
    cfg = config()
    cfg["demo"] = {"enabled": True, "turnstile": {"site_key": "site", "secret_env": "DEMO_TURNSTILE_SECRET"}}
    llm_select.store(NEW)
    settings = DemoSettings.from_config(cfg)
    assert settings.available and settings.model_name == "claude/" + OLD


# ---------------------------------------------------------------- admin
def admin(cfg, test):
    asyncio.run(test(Client(create_app(NS(config=cfg)))))


async def put(client, model=NEW, path="/api/model"):
    response = await client.put(path, headers=GUARD, json={"model": model})
    return response.status, json.loads(response.text)


def test_admin_change_checks_the_model_first(gateway, caplog):
    cfg = config()

    async def check(client):
        before = await client.json("/api/model")
        assert (before["model"], before["label"], before["source"], before["vision"]) == (OLD, "Sonnet 5.5", "config", True)
        assert [m["id"] for m in before["models"]] == [OLD, NEW]
        status, after = await put(client)
        assert status == 200 and (after["model"], after["source"]) == (NEW, "admin")
        assert len(gateway.requests) == 1  # LLM and VLLM share the gateway and its key
        body = json.loads(gateway.requests[0].content)
        assert body["model"] == "claude/" + NEW and not body["stream"]
        assert WARM not in gateway.requests[0].headers
        cfg["VLLM"]["eyes"]["api_key"] = "second-key"
        assert (await put(client, OLD))[0] == 200
        assert [r.headers["authorization"] for r in gateway.requests[1:]] == ["Bearer test-key", "Bearer second-key"]

    admin(cfg, check)
    assert llm_select.choice() == OLD
    assert "key" not in caplog.text and "gateway.test" not in caplog.text


def test_only_listed_models_with_the_admin_header(gateway):
    async def check(client):
        for bad in ("sonnet", "claude-opus-5-6", "", None, [NEW], {}):
            assert (await put(client, bad))[0] == 400
        assert (await client.put("/api/model", headers=GUARD, json={})).status == 400
        assert (await client.put("/api/model", json={"model": NEW})).status == 403
        client.peer = "192.0.2.1"
        assert (await client.put("/api/model", headers=GUARD, json={"model": NEW})).status == 403
        assert (await client.get("/api/model")).status == 403

    admin(config(), check)
    assert not gateway.requests and llm_select.choice() is None


def test_no_selector_for_a_foreign_model(gateway):
    cfg = config()
    cfg["selected_module"]["LLM"] = "other"

    async def check(client):
        assert await client.json("/api/model") == {"available": False}
        assert (await put(client))[0] == 400

    admin(cfg, check)
    assert not gateway.requests


def empty(_):
    return httpx.Response(200, json={"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": " "}}]})


def unreachable(_):
    raise httpx.ConnectError("http://gateway.test secret")


@pytest.mark.parametrize("reply", [lambda _: httpx.Response(502, text="secret"), empty, unreachable,
                                   lambda _: httpx.Response(200, json={"choices": []})])
def test_failed_check_keeps_the_old_model(gateway, caplog, reply):
    gateway.reply = reply

    async def check(client):
        status, data = await put(client)
        assert status == 502
        assert data["error"] == "A Sonnet 5.6 most nem válaszolt, ezért marad a Sonnet 5.5."

    admin(config(), check)
    assert len(gateway.requests) == 1  # no retry
    assert llm_select.choice() is None and not Path(llm_select.SELECT_PATH).exists()
    assert NEW in caplog.text and "secret" not in caplog.text


def test_timeout_and_two_saves_at_once(gateway, monkeypatch):
    monkeypatch.setattr(admin_model, "CHECK_TIMEOUT", 0.2)
    release, answer = threading.Event(), gateway.reply

    def slow(request):
        release.wait(5)
        return answer(request)

    gateway.reply = slow

    async def check(client):
        results = await asyncio.gather(put(client), put(client, OLD))
        assert [r[0] for r in results] == [502, 429]
        assert (await put(client))[0] == 429  # the abandoned check still runs
        release.set()
        deadline = time.monotonic() + 5
        while (result := await put(client))[0] == 429 and time.monotonic() < deadline:
            pass
        assert result[0] == 200

    async def late(client):
        """An answer after the timeout must not be stored."""
        assert (await put(client))[0] == 502
        release.set()

    admin(config(), late)
    assert llm_select.choice() is None and len(gateway.requests) == 1
    release.clear()
    admin(config(), check)
    assert llm_select.choice() == NEW


def test_every_scope_and_not_the_portal(gateway):
    cfg = config()
    cfg["portal"] = {"enabled": True, "public_base_url": "https://family.example"}
    registry = ScopeRegistry(cfg)
    cfg["_households"]["devices"][B] = {"household": "away"}
    try:
        scope = registry.resolve_robot(B)
        assert not scope.legacy
        public = web.Application()
        assert routes.register(public, cfg, registry)
        assert not any("model" in r.resource.canonical for r in public.router.routes())
        path = "/api/model?scope=" + scope.key

        async def check():
            private = Client(create_app(registry.services_for(registry.resolve_robot(A)), registry))
            assert (await private.get("/api/tts?scope=" + scope.key)).status == 404
            assert (await private.json(path))["model"] == OLD
            assert (await put(private, path=path))[0] == 200
            assert (await private.json("/api/model"))["model"] == NEW
            with patch.object(registry, "services_for", side_effect=OSError):  # that robot's store is broken
                assert (await private.json(path))["model"] == NEW
            portal = Client(public)
            for prefix in ("/portal/api/model", "/api/model"):
                assert (await portal.put(prefix, headers=GUARD, json={"model": OLD})).status in (401, 403, 404)

        asyncio.run(check())
        assert llm_select.choice() == NEW
    finally:
        registry.close()


def test_page_selector():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the admin JavaScript")
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const text = [];
const element = tag => ({tag, append(...c) { text.push(...c.filter(x => typeof x === 'string')); }, prepend(...c) { this.shown = c; },
  add(o) { (this.options ??= []).push(o); }, addEventListener() {}});
const status = element();
const document = {querySelector: q => q === '#status' ? status : element(), createElement: element};
function Option(label, value) { Object.assign(this, {label, value}); }
const data = {available: true, model: 'a', label: 'Sonnet A', source: 'config', vision: true,
              models: [{id: 'a', label: 'Sonnet A'}, {id: 'b', label: 'Sonnet B'}]};
let save, control;
const calls = [];
const context = {document, Option, get: async () => data, put: async (...a) => { calls.push(a, status.textContent); },
                 capture: (label, fn) => { save = fn; return element(); }, picked: c => { control = c; }};
const source = require('node:fs').readFileSync(process.argv[1], 'utf8').replace(/\nrefresh\(\);\s*$/, '');
vm.runInNewContext(source + `
api = get; change = put; button = capture;
const original = select; select = (...a) => { const c = original(...a); picked(c); return c; };`, context);
(async () => {
  const view = element();
  await context.modelSettings(view);
  assert.equal(view.shown.length, 1);
  assert.equal(control.value, 'a');
  assert.ok(text.some(t => t.includes('Most: Sonnet A (a szerver alapbeállítása)')));
  assert.ok(text.some(t => t.includes('következő beszélgetéstől')));
  assert.throws(() => save(), /Nincs változás/);
  control.value = 'b';
  await save();
  assert.equal(JSON.stringify(calls), JSON.stringify([['model', 'PUT', {model: 'b'}], 'Ellenőrzés…']));
  data.available = false;
  const none = element();
  await context.modelSettings(none);
  assert.equal(none.shown, undefined);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-e", script, str(STATIC / "app.js")], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
