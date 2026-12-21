import asyncio
import json
import shutil
import subprocess
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from core.admin.server import STATIC, create_app
from core.admin.services import Services

GUARD = {"X-Robi-Admin": "1"}


@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    svc = Services({"plugins": {"family_memory": {"file": str(tmp_path / "family.json")}}})
    yield svc
    svc.close()


class Client:
    """Dispatch through aiohttp's router and middleware without binding a socket."""
    peer = "127.0.0.1"

    def __init__(self, app):
        self.app = app
        app.freeze()

    async def request(self, method, path, headers=None, data="", **kwargs):
        headers = dict(headers or {})
        if "json" in kwargs:
            data = json.dumps(kwargs["json"])
            headers["Content-Type"] = "application/json"
        stream = Mock(readany=AsyncMock(side_effect=[data.encode(), b""]))
        req = make_mocked_request(method, path, headers=headers, payload=stream,
                                  app=self.app).clone(remote=self.peer)
        try:
            return await self.app._handle(req)
        except web.HTTPException as exc:
            return exc

    async def get(self, path, **kwargs):
        return await self.request("GET", path, **kwargs)

    async def json(self, path):
        response = await self.get(path)
        assert response.status == 200
        return json.loads(response.text)

    async def put(self, path, **kwargs):
        return await self.request("PUT", path, **kwargs)

    async def post(self, path, **kwargs):
        return await self.request("POST", path, **kwargs)

    async def delete(self, path, **kwargs):
        return await self.request("DELETE", path, **kwargs)


def run(svc, test):
    asyncio.run(test(Client(create_app(svc))))


@pytest.mark.parametrize("peer,allowed", [("172.30.32.2", True), ("127.0.0.1", True), ("::1", True),
                                           ("172.30.32.3", False), ("192.0.2.1", False)])
def test_peer(services, peer, allowed):
    async def check(client):
        client.peer = peer
        response = await client.get("/api/days", headers={"X-Forwarded-For": "127.0.0.1"})
        assert response.status == (200 if allowed else 403)
        assert (await client.get("/app.js")).status == (200 if allowed else 403)
    run(services, check)


def test_dev_override(services, monkeypatch, caplog):
    monkeypatch.setenv("AI_ROBOT_ADMIN_ALLOW_ANY", "1")

    async def check(client):
        client.peer = "192.0.2.2"
        assert (await client.get("/api/overview")).status == 200
    run(services, check)
    assert "ANY" in caplog.text


def test_ingress_and_mutation_guard(services):
    async def check(client):
        root = await client.get("/", headers={"X-Ingress-Path": "/ingress/test"})
        assert isinstance(root, web.FileResponse)
        assert 'src="app.js"' in (STATIC / "index.html").read_text(encoding="utf-8")
        assert "no-store" in root.headers["Cache-Control"]
        for path, method in [("history", "DELETE"), ("family", "PUT"), ("memories/reset", "POST")]:
            url = "/api/" + path
            assert (await client.request(method, url, json={})).status == 403
            assert (await client.request(method, url, headers=GUARD, data="{}")).status == 415
            assert (await client.request(method, url, headers=GUARD, json=[])).status == 400
        assert (await client.delete("/api/history", headers=GUARD, json={})).status == 400
        assert (await client.delete("/api/history", headers=GUARD, json={"confirm": "TÖRLÉS"})).status == 200
        assert (await client.json("/api/taska"))["configured"] is False
    run(services, check)


def test_settings_and_logs(services):
    marker = uuid.uuid4().hex[:12]
    opaque = uuid.uuid4().hex
    mac = "01:23:45:67:89:ab"
    path = Path("households.yaml")
    path.write_text(json.dumps({"devices": {mac: {"household": "home"}},
                                "households": {"home": {"home_control": {"token": marker}}}}))
    services.config["server"] = {"auth": {"households_file": str(path)}}
    services.config["plugins"]["sample"] = {
        key: [marker] for key in ("KEY", "my_token", "Secret", "pAssWord", "passwd", "auth",
                                  "api_key", "credentials", "private_key")}
    services.config["plugins"]["sample"]["extra"] = [{"value": opaque}, "Bearer " + marker]
    services.config["plugins"]["get_news_from_chinanews"] = {"default_rss_url": "https://www.chinanews.com.cn/rss"}
    services.config["Intent"] = {"function_call": {"functions": ["sample", "family_memory"]}}
    services.config["selected_module"] = {"LLM": "Gateway"}
    services.config["LLM"] = {"Gateway": {"type": "openai"}, "AliLLM": {"type": "openai"}}
    services.config["prompt"] = marker
    Path("tmp").mkdir()
    Path("tmp/server.log").write_text(f"INFO ignore\nWARNING Bearer {marker}\nWARNING token={marker}\nINFO {opaque}\n")

    async def check(client):
        settings = await client.json("/api/settings")
        text = json.dumps(settings)
        assert marker not in text and opaque not in text and mac not in text
        assert "01:23:**:**:89:ab" in text
        assert settings["plugins"]["sample"]["KEY"] == "••••"
        # only enabled tools and used providers, not the upstream defaults
        assert settings["functions"] == ["sample", "family_memory"]
        assert "get_news_from_chinanews" not in settings["plugins"] and settings["LLM"] == ["Gateway"]
        assert settings["plugins"]["sample"]["extra"][0]["value"] == "••••"
        lines = await client.json("/api/log?n=3")
        assert len(lines) == 3 and marker not in str(lines) and opaque not in str(lines)
        assert len(await client.json("/api/log?level=WARNING&q=token")) == 1
    run(services, check)


@pytest.mark.parametrize("modules", ["invalid", {"TTS": ["invalid"]}])
def test_settings_ignores_malformed_device_modules(services, modules):
    mac = "01:23:45:67:89:ab"
    path = Path("households.yaml")
    path.write_text(json.dumps({"devices": {mac: {"modules": modules}}}))
    services.config["server"] = {"auth": {"households_file": str(path)}}
    services.config["selected_module"] = {"TTS": "AzureTTS"}
    services.config["TTS"] = {"AzureTTS": {"type": "azure"}}

    async def check(client):
        settings = await client.json("/api/settings")
        assert settings["TTS"] == ["AzureTTS"]
        assert "tts_voice_enabled" not in settings

    run(services, check)


def test_voice_dropdown_selects_engine_default():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the admin JavaScript")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const selects = [];
const buttons = new Map();
const element = () => ({append() {}, prepend() {}, addEventListener() {}});
const document = {
  querySelector: element,
  createElement(tag) {
    if (tag !== 'select') return element();
    const control = {
      ...element(),
      options: [],
      add(option) { this.options.push(option); },
      replaceChildren() { this.options = []; },
      set value(value) { this.selected = this.options.find(option => option.value === value); },
      get value() { return this.selected?.value ?? ''; },
    };
    selects.push(control);
    return control;
  },
};
function Option(label, value) { Object.assign(this, {label, value}); }
const voices = [{id: 'first', name: 'First'}, {id: 'second', name: 'Second'}];
const engine = (id, default_voice) => ({id, default_voice, voices, label: id, available: true});
const data = {
  enabled: true,
  devices: {robot: {module: 'MultiTTS', engine: 'local', voice: 'configured'}},
  modules: {MultiTTS: {engines: [engine('local', 'configured'), engine('cloud', 'second')],
                       default: 'local', fallback: []}},
  metrics: {engines: {}},
};
const requests = [];
const request = async (path, method, body) => {
  if (path === 'tts' && !method) return data;
  requests.push(body.voice);
};
const source = fs.readFileSync(process.argv[1], 'utf8').replace(/\nrefresh\(\);\s*$/, '');
const context = {document, Option, captureButton: (label, fn) => buttons.set(label, fn), request};
vm.runInNewContext(source + '\napi = change = request; button = captureButton;', context);
(async () => {
  await context.voiceSettings(element());
  const [engineSelect, voiceSelect] = selects;
  assert.equal(voiceSelect.selected.label, 'configured');
  await buttons.get('Meghallgatás')();
  await buttons.get('Mentés')();
  assert.deepEqual(requests, [null, null]);
  engineSelect.value = 'cloud';
  engineSelect.onchange();
  assert.equal(voiceSelect.value, 'second');
  engineSelect.value = 'local';
  engineSelect.onchange();
  assert.equal(voiceSelect.selected.label, 'configured');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-e", script, str(STATIC / "app.js")], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_family_validation_and_edits(services):
    async def check(client):
        url = "/api/family"
        body = dict(household="home", name="Peti", facts=["úszik", "olvas"], relation="testvér", age=8)
        for invalid in [dict(age=121), dict(age=False), dict(name="."), dict(name="x"*41),
                        dict(facts=["a"]*9), dict(facts="b"), dict(facts=["x"*121])]:
            assert (await client.put(url, headers=GUARD, json=dict(body, **invalid))).status == 400
        assert (await client.put(url, headers=GUARD, json=body)).status == 200
        assert (await client.put(url, headers=GUARD, json=dict(body, name="Péti"))).status == 400
        update = dict(body, original="Peti", name="Péter", facts=["úszik"])
        assert (await client.put(url, headers=GUARD, json=update)).status == 200
        person, = (await client.json(url))["home"]
        assert person["name"] == "Péter" and person["facts"] == ["úszik"]
        assert person["source"] == "introduced"  # added by the owner: an acquaintance
        for invalid in [dict(source="friend"), dict(heard="x"), dict(heard=["úszik"]), dict(heard=["a", "A"])]:
            assert (await client.put(url, headers=GUARD, json=dict(update, original="Péter", **invalid))).status == 400
        heard = dict(update, original="Péter", source="heard", heard=["van egy kutyája"])
        assert (await client.put(url, headers=GUARD, json=heard)).status == 200
        person, = (await client.json(url))["home"]
        assert person["source"] == "heard" and person["heard"] == ["van egy kutyája"]
        keep = dict(update, original="Péter")  # an old client without source/heard keeps them
        assert (await client.put(url, headers=GUARD, json=keep)).status == 200
        person, = (await client.json(url))["home"]
        assert person["source"] == "heard" and person["heard"] == ["van egy kutyája"]
        cleared = dict(update, original="Péter", source="introduced", heard=[])
        assert (await client.put(url, headers=GUARD, json=cleared)).status == 200
        person, = (await client.json(url))["home"]
        assert person["source"] == "introduced" and "heard" not in person
        assert (await client.delete(url, headers=GUARD, json=update)).status == 200
        assert services.family.members("home") == []
    run(services, check)


def test_archived_search_and_memory_roundtrip(services):
    day = "2020-05-01"
    services.history.append(dict(ts=day, household="home", device_id="robi", user="Szia",
                                 tools=[dict(name="self_bag_magic_status", arguments={})]))
    services.history.housekeeping()
    services.memories.llm = Mock()
    services.memories.llm.response_no_stream.return_value = '[{"text":"Túrát terveznek.","importance":1}]'

    async def check(client):
        url = "/api/history?from=" + day + "&tool=self.bag.&q=szia&device_id=robi"
        record, = await client.json(url)
        assert record["tools"][0]["name"] == "self_bag_magic_status"
        assert not await client.json(url + "&household=other")
        target = dict(household="home", date=day)
        assert (await client.post("/api/memories/digest", headers=GUARD, json=target)).status == 200
        note, = (await client.json("/api/memories"))["home"]["notes"]
        body = dict(target, id=note["id"], text="Túra.", importance=3)
        assert (await client.put("/api/memories", headers=GUARD, json=body)).status == 200
        assert services.memories.list()["home"]["notes"][0]["edited"]
        assert (await client.delete("/api/memories", headers=GUARD, json=body)).status == 200
        assert (await client.post("/api/memories/reset", headers=GUARD, json=target)).status == 200
        assert services.memories.list()["home"]["digested_days"] == []
        # "Összefoglalás most": no turns today yet -> 400; never marks today as digested
        assert (await client.post("/api/memories/today", headers=GUARD, json=dict(household="home"))).status == 400
        assert (await client.post("/api/memories/today", json=dict(household="home"))).status == 403
        assert (await client.delete("/api/history", headers=GUARD, json=dict(date=day, id=record["id"]))).status == 200
        assert await client.json("/api/days") == []
    run(services, check)


def test_bag_proxy_never_returns_credential(services, monkeypatch):
    from core.admin import diagnostics

    marker = uuid.uuid4().hex[:12]
    path = Path("data/taska.env")
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"TASKA_TOKEN={marker}\nTASKA_API=https://example.invalid\n")
    session = AsyncMock()
    session.__aenter__.return_value = session
    response = AsyncMock(status=200)
    response.json.return_value = {"jobs": [{"status": "ready", "token": marker, "description": marker}]}
    session.get = Mock(return_value=AsyncMock())
    session.get.return_value.__aenter__.return_value = response
    monkeypatch.setattr(diagnostics.aiohttp, "ClientSession", Mock(return_value=session))

    async def check(client):
        result = await client.json("/api/taska")
        assert result["jobs"][0]["status"] == "ready"
        assert marker not in json.dumps(result)
        assert session.get.call_args.args[0] == "https://example.invalid/v1/jobs?limit=30"
        assert not session.get.call_args.kwargs["allow_redirects"]
    run(services, check)


def test_public_ports_are_reserved(monkeypatch):
    from core.admin.server import admin_port

    monkeypatch.delenv("AI_ROBOT_ADMIN_PORT", raising=False)
    assert admin_port({}) == 8099
    config = {"server": {"port": 8100, "http_port": 8103}, "admin": {"port": 8111}}
    assert admin_port(config) == 8111
    monkeypatch.setenv("AI_ROBOT_ADMIN_PORT", "8123")
    assert admin_port(config) == 8123
    for port in (8000, 8003, 8100, 8103):
        monkeypatch.setenv("AI_ROBOT_ADMIN_PORT", str(port))
        with pytest.raises(ValueError):
            admin_port(config)


def test_story_settings(services, tmp_path, monkeypatch):
    from core.utils import story_mode

    monkeypatch.setattr(story_mode, "OVERRIDE_PATH", str(tmp_path / "admin" / "story.json"))
    monkeypatch.setattr(story_mode, "_override", None)
    services.config.update({"story_mode": {"pause_ms": 1000}, "selected_module": {"TTS": "AzureTTS"},
                            "TTS": {"AzureTTS": {"rate": 8, "api_key": "secret-key"}}})

    async def check(client):
        data = await client.json("/api/story")
        assert data["effective"] == {"rate": -20, "pause_ms": 1000} and data["base_rate"] == 8
        assert "secret-key" not in json.dumps(data)
        assert (await client.request("PUT", "/api/story", json={"pause_ms": 500})).status == 403
        bad = await client.request("PUT", "/api/story", headers=GUARD, json={"pause_ms": 9999})
        assert bad.status == 400
        ok = await client.request("PUT", "/api/story", headers=GUARD, json={"pause_ms": 1250})
        assert ok.status == 200 and json.loads(ok.text)["effective"]["pause_ms"] == 1250
        ok = await client.request("PUT", "/api/story", headers=GUARD, json={"rate": -14})
        assert json.loads(ok.text)["override"] == {"pause_ms": 1250, "rate": -14}
        reset = await client.request("DELETE", "/api/story", headers=GUARD, json={})
        assert json.loads(reset.text)["effective"] == {"rate": -20, "pause_ms": 1000}
    run(services, check)
