"""The usage page and the counters behind it: what a call is for, the samples of the Raspberry Pi, the sums, and who can reach them."""
import asyncio
import io
import json
import time
import urllib.error
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
import pytest

from core import early_start, households, usage_machine, utils
from core.admin import usage as page
from core.admin.server import create_app
from core.device_scope import ScopeRegistry
from core.utils import llm_select, tts_select, turn_record
from core.utils.memory_digest import MemoryDigest
from tests.test_admin_api import GUARD, Client
from tests.test_llm_select import A, B, clean, config, factory, gateway  # noqa: F401  fixtures

TODAY = date.today().isoformat()
PURPOSE = "X-Gateway-Purpose"


@pytest.fixture(autouse=True)
def fresh(clean):  # noqa: F811
    for module in (usage_machine, tts_select):
        module.reset_cache()
    turn_record._live.clear()
    yield
    for module in (usage_machine, tts_select):
        module.reset_cache()
    turn_record._live.clear()


def row(calls, usd, dropped=0, usd_dropped=0.0):
    return {"calls": calls, "dropped": dropped, "input": 10, "cache_read": 100, "cache_write": 5, "output": 20, "usd": usd, "usd_dropped": usd_dropped}


def numbers(**purposes):
    return {"purposes": {name.replace("unmarked", "-"): value for name, value in purposes.items()}, "week": [0.1, 0.2]}


def answer(days=None, limits=None):
    return {"days": days or {}, "limits": limits or {}, "machine": {"memory": 300, "cache": 100, "cpu_usec": 1, "network": 1}}


def view(by="day", state="ok", data=None, cfg=None, scopes=None):
    with patch.object(usage_machine, "gateway", lambda *_: (state, data or (answer() if state == "ok" else {}))):
        return page.view(cfg or config(), scopes, by)


def parts(used):
    return {part["label"]: (part["calls"], round(part["usd"], 3), part["share"]) for part in used["parts"]}


# --- What a call is for ------------------------------------------------------------------------------------------------------

def provider(name="main"):
    llm_select.store(list(llm_select.MODELS)[1])
    return utils.llm.create_instance("openai", llm_select.effective(config(), name))


def stream(_):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text="data: [DONE]\n\n")


def test_a_purpose_is_a_header_and_the_request_stays_the_same(factory, gateway):  # noqa: F811
    gateway.reply = stream
    llm, messages = provider(), [{"role": "user", "content": "x"}]
    metered = households.MeteredLLM(llm, {}, None, None, "")
    list(llm.response_with_functions("s", messages, []))
    for _ in range(2):  # Through the meter too.
        list(llm.response_with_functions("s", messages, [], **llm_select.marked(metered, "answer")))
        llm = metered
    list(metered.response("s", messages, **llm_select.marked(metered, "chess")))
    assert [r.headers[PURPOSE] for r in gateway.requests] == ["other", "answer", "answer", "chess"]
    assert len({r.content for r in gateway.requests[:3]}) == 1
    assert "purpose" not in gateway.requests[3].content.decode()


def test_only_the_gateway_gets_it(factory, gateway):  # noqa: F811
    gateway.reply = stream
    llm = provider("other")
    list(llm.response("s", [{"role": "user", "content": "x"}], **llm_select.marked(llm, "answer")))
    assert PURPOSE not in gateway.requests[0].headers
    assert llm_select.marked(NS(), "answer") == {}


def test_a_draft_on_its_worker_thread_is_marked_and_still_fits(factory, gateway):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor

    gateway.reply = stream
    llm, messages = provider(), [{"role": "user", "content": "x"}]
    draft = early_start.Draft(llm, "s", messages, [])
    with ThreadPoolExecutor(1) as pool:
        pool.submit(draft.read).result(5)
    assert gateway.requests[0].headers[PURPOSE] == "draft"
    conn = NS(early_draft=draft, llm=llm, scope=None)
    log = NS(info=lambda _: None, warning=lambda _: None)
    assert early_start.adopt(conn, messages, [], log) is draft
    assert usage_machine.read()["days"][TODAY]["adopted"] == 1


def test_the_memories_are_marked():
    seen = []
    llm = NS(can_mark=True, response_no_stream=lambda system, prompt, **more: seen.append(more) or "[]")
    digest = MemoryDigest({"memories": {"enabled": True}}, None)
    with patch.object(digest, "_provider", lambda: llm):
        digest.ask("s", "p")
        digest.ask("s", "p", "memory_fade")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        digest.history = NS(read=lambda _: [dict(household="home", ts=yesterday + "T10:00:00+01:00", user="a", assistant="b", tools=[])])
        digest.digest("home", yesterday)
    assert seen == [{"purpose": name} for name in ("other", "memory_fade", "memory_day")]


# --- The samples -------------------------------------------------------------------------------------------------------------

def test_what_a_container_needs(tmp_path):
    files = {"memory.current": "2000\n", "memory.stat": "inactive_file_x 1\ninactive_file 700\n", "cpu.stat": "usage_usec 123\n", "meminfo": "MemFree: 1 kB\nMemAvailable: 2 kB\n",
             "loadavg": "0.50 0.40 0.30 1/2 3\n", "temp": "51234\n", "net/dev": "Inter-| Receive\n face |bytes\n lo: 9 0 0 0 0 0 0 0 9\n eth0: 10 1 0 0 0 0 0 0 20 1\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    Path("data").mkdir(exist_ok=True)
    with patch.multiple(usage_machine, CGROUP=tmp_path, PROC=tmp_path, THERMAL=tmp_path / "temp"):
        assert usage_machine.container() == {"memory": 2000, "cache": 700, "cpu_usec": 123, "network": 30}
        host = usage_machine._host()
        assert (host["free"], host["load"], host["temperature"]) == (2048, 0.5, 51.234) and host["disk"] > 0
    with patch.multiple(usage_machine, CGROUP=tmp_path / "no", PROC=tmp_path / "no", THERMAL=tmp_path / "no"):
        assert set(usage_machine.container().values()) == {None} and set(usage_machine._host()) == {"disk"}


def test_counters_become_rates():
    def at(now, cpu, net):
        return usage_machine._measured("server", {"memory": 500, "cache": 200, "cpu_usec": cpu, "network": net}, now)

    assert at(100, 1_000_000, 1000) == {"server_memory": 300}
    assert at(160, 7_000_000, 7000) == {"server_memory": 300, "server_cpu": 10.0, "server_network": 100.0}
    assert at(220, 5, 5) == {"server_memory": 300}  # Started again.
    assert at(2000, 9_000_000, 9000) == {"server_memory": 300}  # Too long ago.
    assert usage_machine._measured("server", {}, 2060) == {}


def test_a_short_talk_between_two_samples_counts_as_talk():
    conn = NS(device_id=A, session_id="1")
    with patch.object(usage_machine, "gateway", lambda *_: ("down", {})), patch.object(usage_machine, "_seen", turn_record.activity()[0]):
        usage_machine.sample({})
        turn_record.connected(conn)
        turn_record._live.clear()
        usage_machine.sample({})
        usage_machine.sample({})
        turn_record.connected(conn)
        usage_machine.sample({})
        usage_machine.sample({})
    data = usage_machine.read()["days"][TODAY]
    assert (data["rest"].get("disk", [2])[0], data["talk"].get("disk", [3])[0]) == (2, 3)


def test_the_file_is_written_rarely_kept_for_sixty_days_and_never_fatal(caplog):
    path = Path(usage_machine.PATH)
    usage_machine.add("rest", {"load": 1.0}), usage_machine.add("rest", {"load": 3.0})
    usage_machine.save()
    assert json.loads(path.read_text())["days"][TODAY]["rest"]["load"] == [2, 4.0, 1.0, 3.0]
    usage_machine.add("rest", {"load": 9.0})
    usage_machine.save()
    assert json.loads(path.read_text())["days"][TODAY]["rest"]["load"][0] == 2
    usage_machine.save(now=True)
    usage_machine._data = None
    assert usage_machine.read()["days"][TODAY]["rest"]["load"] == [3, 13.0, 1.0, 9.0]
    usage_machine._data["days"].update({(date(2026, 1, 1) + timedelta(days=n)).isoformat(): {"talk": {}, "rest": {}, "adopted": 0} for n in range(70)})
    usage_machine.add("rest", {"load": 1.0})
    assert len(usage_machine.read()["days"]) == usage_machine.KEEP_DAYS
    for text in ("{", "[]", '{"days": {"x": {}}, "last": {}}'):
        path.write_text(text)
        usage_machine._data = None
        assert usage_machine.read() == {"days": {}, "last": {}}
        assert Path(usage_machine.PATH + ".damaged").read_text() == text and not path.exists()


def test_the_sampler_survives_a_failure_and_saves_at_the_stop():
    calls = []

    def sample(cfg):
        calls.append(cfg)
        if len(calls) == 1:
            raise RuntimeError
        usage_machine.add("rest", {"load": float(len(calls))})

    async def check():
        task = asyncio.create_task(usage_machine.run(NS(config="now")))
        while len(calls) < 5:
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with patch.multiple(usage_machine, sample=sample, EVERY=0.001):
        asyncio.run(check())
    assert calls[0] == "now"
    assert json.loads(Path(usage_machine.PATH).read_text())["days"][TODAY]["rest"]["load"][0] >= 4


@pytest.mark.parametrize("reply, state", ((answer(), "ok"), ({"x": 1}, "old"), ([], "old"), (404, "old"), (401, "down"), (OSError(), "down"), ("text", "down")))
def test_the_gateway_may_be_old_or_away(reply, state):
    asked = []

    def urlopen(request, timeout):
        asked.append((request.full_url, request.get_header("Authorization"), timeout))
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "", {}, io.BytesIO())
        return io.BytesIO((reply if isinstance(reply, str) else json.dumps(reply)).encode())

    cfg = config()
    llm_select.store(list(llm_select.MODELS)[1])
    with patch.object(usage_machine.urllib.request, "urlopen", urlopen):
        assert usage_machine.gateway(cfg, 0)[0] == state
        assert asked == [("http://gateway.test/v1/usage?days=0", "Bearer test-key", usage_machine.TIMEOUT)]
        cfg["selected_module"]["LLM"] = "other"
        assert usage_machine.gateway(cfg, 0) == usage_machine.gateway({}, 0) == ("none", {})
        assert len(asked) == 1


# --- The sums ----------------------------------------------------------------------------------------------------------------

def test_an_adopted_draft_is_an_answer_and_the_rest_was_wasted():
    for _ in range(3):
        usage_machine.adopted()
    day = numbers(answer=row(2, 1.0), draft=row(8, 1.0, dropped=4, usd_dropped=0.2), memory_day=row(1, 0.3), memory_fade=row(1, 0.1), chess=row(1, 0.1), learning=row(1, 0.0), unmarked=row(5, 7.0))
    used = view(data=answer({TODAY: day}))["today"]
    assert parts(used) == {"Válaszok": (5, 1.6, 64.0), "Eldobott gondolatok": (5, 0.4, 16.0), "Emlékezet": (2, 0.4, 16.0), "Sakk": (1, 0.1, 4.0), "Fonal": (0, 0.0, 0.0), "Készenlét": (0, 0.0, 0.0), "Egyéb": (1, 0.0, 0.0)}
    assert (used["calls"], used["usd"], used["others"]) == (14, 2.5, {"calls": 5, "usd": 7.0})
    assert [t["count"] for t in used["tokens"]] == [60, 600, 30, 120]


def test_without_a_known_price_the_calls_are_compared():
    used = view(data=answer({TODAY: numbers(answer=row(3, 0.0), chess=row(1, 0.0))}))["today"]
    assert [p["share"] for p in used["parts"]] == [75.0, 0.0, 0.0, 25.0, 0.0, 0.0, 0.0]


def test_days_and_iso_weeks():
    days = page.periods("day", date(2026, 12, 25))
    assert len(days) == 14 and [label for label, _ in days[:3]] == ["Ma", "Tegnap", "dec. 23., szerda"]
    weeks = page.periods("week", date(2027, 1, 5))
    assert len(weeks) == 8 and [label for label, _ in weeks[:3]] == ["Ez a hét (jan. 4–10.)", "Múlt hét (dec. 28–jan. 3.)", "52. hét (dec. 21–27.)"]
    assert weeks[1][1][0] == "2026-12-28" and weeks[1][1][-1] == "2027-01-03"
    with pytest.raises(ValueError):
        page.periods("month", date.today())


def test_the_windows_and_the_part_of_the_robot():
    now = time.time()
    limits = {"week": {"full": 0.85, "at": now, "resets": now + 100, "usd": 3.0}, "five_hour": {"full": 0.9, "at": now, "resets": now - 1, "usd": 1.0}}
    data = view(data=answer(limits=limits), cfg={**config(), "usage": {"week_usd": 60}})
    assert data["windows"]["week"]["full"] == 85 and data["windows"]["five_hour"]["full"] is None and data["share"] == 5.0
    assert data["warnings"] == ["A heti Claude-keret 85%-a elfogyott."]
    for week_usd in (None, 0, -1, "60", True, float("nan")):
        assert view(data=answer(limits=limits), cfg={**config(), "usage": {"week_usd": week_usd}})["share"] is None


def test_the_other_warnings():
    usage_machine.add("rest", {"free": 2.0**29, "disk": 5 * 2.0**30, "temperature": 80.4, "load": 1.0})
    cfg = config()
    cfg["_households"]["households"]["home"]["limits"] = {"llm_calls_per_day": 10}
    registry = ScopeRegistry(cfg)
    households.record(cfg, A, "llm_calls", 8)
    assert len(view(cfg=cfg, scopes=registry)["warnings"]) == 3
    households.record(cfg, A, "llm_calls", 1)
    assert view(cfg=cfg, scopes=registry)["warnings"] == [
        "Egy háztartás a napi hívásai 90%-át elhasználta. 100%-nál Robi aznap már nem válaszol.",
        "Kevés a szabad memória a Raspberry Pi-n: 512 MB.", "Kevés a szabad hely a lemezen: 5,0 GB.", "Meleg a Raspberry Pi: 80 °C."]
    usage_machine._data["last"]["ts"] -= page.FRESH + 1
    assert len(view(cfg=cfg, scopes=registry)["warnings"]) == 1 and view()["now"] == []


def test_the_speech_of_every_robot_counts_once():
    cfg = config()
    registry = ScopeRegistry(cfg)
    cfg["_households"]["devices"][B] = {"household": "away"}
    scopes = registry.scopes()
    assert len(scopes) == 2
    households.record(cfg, A, "asr_seconds", 90)
    second = next(s for s in scopes.values() if not s.legacy)
    households.record({"_scope_root": str(second.root), "_households": second._setup}, B, "asr_seconds", 30)
    tts_select.record(A, "x", chars=70), tts_select.record(A, "y", chars=5)
    data = view(cfg=cfg, scopes=registry)
    assert (data["periods"][0]["minutes"], data["periods"][1]["minutes"], data["periods"][0]["characters"]) == (2.0, 0, 75)
    assert view("week", cfg=cfg, scopes=registry)["periods"][0]["minutes"] == 2.0
    assert not any(word in json.dumps(data) for word in (A, B, "home", "away"))


def test_rest_and_talk_on_the_raspberry_pi():
    for state, cpu, free in (("rest", 1.0, 900.0), ("rest", 3.0, 700.0), ("talk", 40.0, 500.0)):
        usage_machine.add(state, {"server_cpu": cpu, "free": free})
    cpu, free = view()["periods"][0]["machine"]
    assert (cpu["rest"], cpu["talk"]) == ({"average": 2.0, "extreme": 3.0}, {"average": 40.0, "extreme": 40.0})
    assert free["rest"] == {"average": 800.0, "extreme": 700.0} and free["low"]


# --- The page ----------------------------------------------------------------------------------------------------------------

def admin(test, cfg=None):
    asyncio.run(test(Client(create_app(NS(config=cfg or config(), scope=NS(household="home", legacy=True, device_id=A))))))


@pytest.mark.parametrize("state", ("none", "old", "down"))
def test_the_page_works_without_the_gateway(state):
    async def check(client):
        with patch.object(usage_machine, "gateway", lambda *_: (state, {})):
            data = await client.json("/api/usage?by=week")
        assert data["problem"] == page.GATEWAY[state] and data["today"] is None and data["share"] is None and len(data["periods"]) == 8

    admin(check)


def test_only_the_superadmin_and_only_known_periods():
    async def check(client):
        with patch.object(usage_machine, "gateway", lambda *_: ("ok", answer())):
            assert (await client.get("/api/usage")).status == 200
            assert (await client.get("/api/usage?by=x")).status == 400
            assert (await client.request("PUT", "/api/usage", headers=GUARD, json={})).status == 405
            client.peer = "192.168.1.20"
            assert (await client.get("/api/usage", headers=GUARD)).status == 403

    admin(check)


def test_no_other_site_shows_the_numbers():
    root = Path(__file__).resolve().parents[1] / "core"
    users = {str(p.relative_to(root)) for p in root.rglob("*.py") if "usage_machine" in p.read_text(encoding="utf-8")}
    assert users == {"admin/thread.py", "admin/usage.py", "early_start.py", "usage_machine.py"}
