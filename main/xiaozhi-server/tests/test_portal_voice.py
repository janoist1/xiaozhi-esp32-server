"""Sign-in with the family code and the spoken number: the robot's side. The real voice pipeline with a fake voice service."""
import asyncio
import json
import logging
import re
import sys
import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from loguru import logger

from core import portal
from core.device_scope import project_config
from core.kids import listener
from core.ota import consent
from core.portal import Sessions, voice
from core.utils import barge_in, hu_normalize, humor, private_speech, tts_select
from tests.test_portal import run, site  # noqa: F401
from tests.test_portal_signin import later, mount
from tests.test_tts_multi import Fake, FakeSSML, _import, multi

# Other test files load these handlers with stand-ins around them, so the real ones are here only while this file runs.
_import("core.utils.dialogue")
_before = set(sys.modules)
with patch.dict(sys.modules):
    intent = _import("core.handle.intentHandler")
    ota = _import("core.handle.textHandler.otaMessageHandler")
    report = _import("core.handle.reportHandle")
    send = _import("core.handle.sendAudioHandle")
    listen = _import("core.handle.textHandler.listenMessageHandler")
    executor = _import("core.providers.tools.server_plugins.plugin_executor")
    plugin = _import("plugins_func.functions.parent_sign_in")
    HANDLERS = {name: module for name, module in sys.modules.items() if name not in _before}


@pytest.fixture(autouse=True)
def handlers():
    with patch.dict(sys.modules, HANDLERS):
        yield


NUMBER = ["Szülői belépés", "Szülői belépést kérek!", "Kérek szülői belépést.", "Be szeretnék lépni a családi oldalra", "Mikrobi, be szeretnék lépni a családi oldalra!",
          "Szeretnék belépni a családi oldalra.", "Belépnék a szülői oldalra", "A családi oldalra szeretnék belépni.", "Kérek belépő számot", "Kérek egy új belépőszámot!",
          "Mondd a belépő számot!", "Szia Mikrobi! Kérek belépő számot, köszönöm!", "Kérlek, mondj egy belépő számot a családi oldalhoz!"]
ORDINARY = ["Kérek egy számot!", "Mondj egy számot tíz és húsz között!", "Be szeretnék lépni a kastélyba.", "A herceg be akart lépni a családi házba.", "Belépő", "Belépő nélkül nem lehet bemenni.",
            "Mi az a belépő szám?", "Nem kérek belépő számot.", "Ne mondd a belépő számot!", "Szülői értekezlet lesz holnap.", "Szülői belépés tilos!", "Mesélj egy mesét a családi oldalról!",
            "Apa azt mondta: „Szülői belépés”", "Hogyan lehet belépni a családi oldalra?", "Tizenkettő", "Mondd még egyszer!", "Mondd még egyszer a számot!", "Lépj ki!", "Léptess ki!",
            "Mindenkit szeretek.", "Ki léptet ki mindenkit?", "Ne léptess ki mindenkit!", "Nem mi voltunk.", "A király azt mondta: léptess ki mindenkit!", "Kérek jegyet és belépőt az állatkertbe."]


class Conn:
    """What the voice code needs of a connection."""

    def __init__(self, home, svc, engines, **section):
        section.setdefault("cache", {"enabled": True, "dir": str(home.registry.data.parent / "cache")})
        with patch.object(multi, "build_engines", lambda _: dict(engines)):
            self.tts = multi.TTSProvider({"type": "multi", "engines": {n: {"type": "azure"} for n in engines}, **section}, True)
        self.scope, self.services, self.device_id = svc.scope, svc, svc.scope.device_id
        self.device_key_verified, self.loop, self.stop_event = True, asyncio.get_running_loop(), threading.Event()
        self.websocket, self.session_id, self.logger, self.headers = NS(send=AsyncMock()), "session", logger, {}
        self.config = {"tts_audio_send_delay": 1, "exit_phrase_fallback": True, "barge_in": {"enabled": True, "record": True}}
        self.features, self.sample_rate, self.audio_format = {"barge_in": True, "emoji": False}, 16000, "pcm"
        self._turn_lock, self.sentence_id, self.client_abort, self.client_is_speaking = threading.Lock(), None, False, False
        self.dialogue, self.report_queue, self.asr, self.story_active = NS(dialogue=[], put=lambda m: self.dialogue.dialogue.append(m)), Mock(), None, False
        self.read_config_from_api, self.need_bind, self.report_tts_enable, self.chat_history_conf = True, False, True, 2
        self.calling = self.close_after_chat = self.client_aec = self.conn_from_mqtt_gateway = False
        self.max_output_size, self.turn_count, self.last_activity_time, self.cmd_exit, self.intent_type = 0, 1, 0, [], "function_call"
        self.kids_question = self.drawing_to_delete = self._pending_riddle = self._pending_board = self._history_turn = None
        self.active_riddle, self.portal_quiet = object(), None

    def clearSpeakStatus(self):
        self.client_is_speaking = False

    def _finish_riddle_start(self, *_, **__):
        pass

    @property
    def shown(self):
        """The sentences the robot got."""
        messages = [json.loads(c.args[0]) for c in self.websocket.send.await_args_list if isinstance(c.args[0], str)]
        return " ".join(m["text"] for m in messages if m.get("state") == "sentence_start")

    async def played(self, times=1):
        for _ in range(1000):
            messages = [c.args[0] for c in self.websocket.send.await_args_list if isinstance(c.args[0], str)]
            if sum('"stop"' in m for m in messages) >= times:
                return
            await asyncio.to_thread(time.sleep, 0.01)  # conftest.py shortens asyncio.sleep.
        raise AssertionError("nothing was played to its end")


@pytest.fixture
def home(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tts_select, "SELECT_PATH", "voices.json")
    monkeypatch.setattr(tts_select, "METRICS_PATH", "metrics.json")
    tts_select.reset_cache()
    yield mount(site)
    tts_select.reset_cache()


async def connect(home, svc=None, engines=None, **section):
    conn = Conn(home, svc or home.a, engines or {"azure": FakeSSML("azure", {})}, **section)
    await conn.tts.open_audio_channels(conn)
    return conn


async def frame(conn, voiced=False):
    await voice.check(conn, voiced)


async def silence(conn):
    """Long enough for a notice."""
    await frame(conn)
    conn.portal_quiet = conn.portal_quiet and conn.portal_quiet - voice.QUIET
    await frame(conn)


def digits_of(home, svc=None):
    return home.sessions.live((svc or home.a).scope.device_id).digits


# --- Which sentences -----------------------------------------------------------------------------------------------------------

@run
async def test_clear_wordings(home):
    conn = await connect(home)
    for text in NUMBER:
        assert voice._wanted(conn, text) == "number", text
    for text in ("Léptess ki mindenkit!", "Mikrobi, léptess ki mindenkit a családi oldalról!", "Mindenkit léptess ki!", "Jelentkeztess ki mindenkit!",
                 "Nem mi voltunk, léptess ki mindenkit!", "Jaj, nem én voltam! Léptess ki mindenkit!", "Nem, léptess ki mindenkit!", "Léptess ki mindenkit, légy szíves!",
                 "Léptess ki mindenkit most azonnal!", "Léptessél ki mindenkit!", "Nem voltam én! Léptess ki mindenkit!", "Nem mi vagyunk, léptess ki mindenkit!",
                 "Nem ismerem, léptess ki mindenkit!", "Léptess ki mindenkit, legyen szíves!", "Lépj ki mindenkit!"):
        assert voice._wanted(conn, text) == "out", text
    for text in ORDINARY:
        assert voice._wanted(conn, text) is None, text
    home.sessions.number(home.a.scope)
    assert voice._wanted(conn, "Mondd még egyszer a belépő számot!") == voice._wanted(conn, "A belépő számot mondd újra!") == "number"
    for text in ("Mondd még egyszer!", "Mondd újra a számot!"):
        assert voice._wanted(conn, text) is None  # It may belong to a quiz question.
    conn.sentence_id = private_speech.new_sid()
    assert voice._wanted(conn, "Mondd még egyszer!") == voice._wanted(conn, "Még egyszer!") == voice._wanted(conn, "Mondd újra a számot!") == "number"
    for text in ORDINARY:
        assert "egyszer" in text or voice._wanted(conn, text) is None, text
    conn.stop_event.set()


@run
async def test_nothing_without_the_key_the_demo_or_the_portal(home):
    conn = await connect(home)
    live = home.sessions.number(home.a.scope)[0]
    home.sessions.robots["unit1"]["notices"].append("signin")
    conn.portal_wish = time.monotonic()

    async def nothing():
        assert not voice.ready(conn) and not voice.holds(conn)
        for text in (*NUMBER, "Mondd még egyszer a belépő számot!", "Léptess ki mindenkit!"):
            assert not await voice.handle(conn, text)
        conn.portal_wish = time.monotonic()
        await silence(conn)
        assert not conn.websocket.send.await_count and conn.tts.tts_text_queue.empty()
        assert home.sessions.live("unit1") is live

    assert voice.ready(conn)
    for value in (False, None, 1, Mock()):
        conn.device_key_verified = value
        await nothing()
    conn.device_key_verified, scope = True, conn.scope
    conn.scope = None  # the public demo
    await nothing()
    conn.scope, conn.tts.private_speech = scope, False  # a voice whose logs hold the text
    await nothing()
    conn.tts.private_speech, home.registry.portal = True, None
    await nothing()
    conn.stop_event.set()


@run
async def test_not_ready_without_proxies_or_with_a_missing_pin(home):
    conn = await connect(home)
    home.sessions.trusted = ()
    assert not voice.ready(conn) and not await voice.handle(conn, NUMBER[0])
    home.sessions.trusted, home.sessions.pin_required = (1,), True
    assert not voice.ready(conn) and not await voice.handle(conn, NUMBER[0])
    assert voice._wanted(conn, "Léptess ki mindenkit!") == "out"  # Sessions of the owner's link can exist all the same.
    conn.stop_event.set()


# --- The number is said, and nothing else keeps it --------------------------------------------------------------------------------

def spoken_words(digits):
    return [hu_normalize.normalize(pair) for pair in re.findall("..", digits)]


def everything_written(home, conn, captured):
    files = {p: p.read_bytes().decode("utf-8", "replace") for p in home.registry.data.parent.rglob("*") if p.is_file()}
    state = {k: v for k, v in vars(conn).items() if k not in ("websocket", "tts", "scope", "services", "loop", "logger")}
    return "\n".join([*captured, *map(str, files), *files.values(), repr(state), repr(conn.report_queue.mock_calls),
                      repr(vars(conn._barge_spotter)) if getattr(conn, "_barge_spotter", None) else ""])


def assert_no_digits(home, conn, captured, digits):
    text = everything_written(home, conn, captured)
    pairs = re.findall("..", digits)
    assert digits not in text and ", ".join(pairs[:2]) not in text and ", ".join(pairs[-2:]) not in text
    for line in captured:
        said = re.sub(r"\d\d:\d\d:\d\d\S*|\d{4}-\d\d-\d\d|0x[0-9a-f]+|\d+\.\d+|chars=\d+|:\d+|\d+ ?ms\b|\d+ 个包", "", line)
        assert not re.search(r"(?<!\d)(?:" + "|".join(pairs) + r")(?!\d)", said), line
        assert not any(re.search(rf"\b{word}\b", said) for word in spoken_words(digits)), line


def _parts(value):
    if isinstance(value, (tuple, list)):
        return [part for item in value for part in _parts(item)]
    return [value]


ENGINES = {
    "streaming": lambda: {"azure": FakeSSML("azure", {})},
    "fallback": lambda: {"azure": Fake("azure", {"mode": "error"}), "piper": Fake("piper", {})},
    "crash": lambda: {"azure": Fake("azure", {"mode": "crash"}), "piper": Fake("piper", {})},
    "broken": lambda: {"azure": Fake("azure", {"mode": "broken"})},
    "failed": lambda: {"azure": Fake("azure", {"mode": "error"})},
    "empty": lambda: {"azure": Fake("azure", {"mode": "empty"})},
}


@pytest.mark.parametrize("engines", ENGINES)
@pytest.mark.parametrize("way", ["wording", "tool"])
@run
async def test_digits_reach_only_the_voice_and_the_robot(home, caplog, way, engines):
    caplog.set_level(logging.DEBUG)
    captured, made = [], ENGINES[engines]()
    sink = logger.add(captured.append, level=0)
    conn = await connect(home, engines=made, default="azure", fallback=["piper"])
    try:
        with patch.object(barge_in.barge_in_record, "enabled", return_value=True), patch.object(barge_in, "_Session") as recording, patch.object(barge_in, "sent_audio") as reference, \
                patch.object(home.a.history, "enabled", True):
            conn.story_active = True
            if way == "wording":
                assert await intent.handle_user_intent(conn, NUMBER[0])
            else:
                result = await plugin.parent_sign_in(conn)
                assert result.action == plugin.Action.RECORD and not re.search(r"\d", result.result + result.response)
                await frame(conn)
            conn.client_is_speaking = True
            assert barge_in.intercept(conn, b"\0" * 1920, True) and not recording.called  # The microphone hears the number, too.
            digits = digits_of(home)
            await conn.played()
        assert not reference.called and not any(isinstance(part, (bytes, bytearray)) for c in conn.report_queue.put.call_args_list for part in _parts(c.args))
        home.a.history.pending.join()
        captured += [r.getMessage() for r in caplog.records]
        assert captured and conn.story_active
        assert_no_digits(home, conn, captured, digits)
        assert not conn.dialogue.dialogue and conn._playback_only_sid == conn.sentence_id
        asked = " ".join(text for engine in made.values() for text, *_ in engine.calls)
        assert spoken_words(digits)[0] in hu_normalize.normalize(asked)  # The service has to get it.
        if engines not in ("failed", "empty"):
            # With soxr (as on the Pi) a stream that breaks at once gives no sound, and a piece without sound is not shown.
            assert re.sub(r"\D", "", conn.shown) == digits or engines == "broken" and not conn.shown
        if engines not in ("failed", "empty", "broken"):
            assert "Mondom a belépő számot" in conn.shown and "Három percig jó" in conn.shown and "senkinek ne mondd el" in conn.shown
            assert getattr(conn, "_barge_pending_ref", None) in (None, bytearray())
        rows = home.a.history.read(home.a.history.dates()[0]) if way == "wording" else []
        assert [r["user"] for r in rows] == NUMBER[:len(rows)] and (way == "tool" or not conn.shown or "Mondom a belépő számot" in rows[0]["assistant"])
        assert not list(home.registry.data.parent.rglob("*.flac")) + list((home.registry.data.parent / "cache").rglob("*.*"))
    finally:
        conn.stop_event.set()
        logger.remove(sink)


@run
async def test_ordinary_sentences_are_logged_and_cached_as_before(home):
    captured = []
    sink = logger.add(captured.append, level=0)
    conn = await connect(home)
    try:
        await voice.follow_up.speak(conn, "Ez itt a 47, és kész.")
        await conn.played()
        assert "47" in "".join(captured) and conn.report_queue.put.called
        assert list((home.registry.data.parent / "cache").rglob("*.*"))
    finally:
        conn.stop_event.set()
        logger.remove(sink)


@run
async def test_a_queued_caption_stays_private_when_a_newer_turn_begins(home):
    conn = await connect(home)
    conn.sentence_id = sid = private_speech.new_sid()
    conn.audio_rate_controller, conn.audio_flow_control = Mock(), {"sentence_id": sid}
    with patch.object(send, "sendAudio", AsyncMock()):
        await send.sendAudioMessage(conn, send.SentenceType.FIRST, None, "A belépő szám: 47, 83, 12", sid)
    message = conn.audio_rate_controller.add_message.call_args.args[0]
    conn.sentence_id = "newer"
    await message()
    assert conn._spoken_turn["texts"] == ["A belépő szám: …"]
    conn.stop_event.set()


def test_the_pairs_are_read_as_numbers():
    assert hu_normalize.normalize("47, 83, 12, 65, 90") == "negyvenhét, nyolcvanhárom, tizenkettő, hatvanöt, kilencven"
    assert private_speech.clean(private_speech.new_sid(), "A belépő szám: 47, 83, 12, 65, 90. Három percig jó.") == "A belépő szám: …. Három percig jó."
    assert private_speech.clean("ordinary", "47") == "47"


# --- Repeating, limits, other questions ----------------------------------------------------------------------------------------------

@run
async def test_repeat_limit_and_open_questions(home):
    conn = await connect(home)
    game = conn.active_riddle
    with patch.object(listen, "_speak_once") as said:
        sentence = lambda: said.call_args.args[1]  # noqa: E731
        assert await voice.handle(conn, NUMBER[0])
        first = sentence()
        assert private_speech.private(conn.sentence_id) and re.sub(r"\D", "", first) == digits_of(home)
        with later(100):
            await voice.handle(conn, "Mondd még egyszer!")
        assert sentence() == first.replace("Három percig", "Egy percig")
        assert conn.active_riddle is game  # The quiz goes on.
        with later(200):
            home.sessions.made["unit1"].extend([time.monotonic()] * 9)
            await voice.handle(conn, NUMBER[0])
        assert re.search(r"nem mondhatok több új számot.* \d+ perc múlva", sentence()) and not private_speech.private(conn.sentence_id)
        home.sessions.unblock(home.a.scope)
        home.sessions.numbers.clear()
        for question in (dict(kids_question=listener.Question("quiz", "")), dict(drawing_to_delete=NS(turn=conn.turn_count))):
            vars(conn).update(question)
            await voice.handle(conn, NUMBER[0])
            assert sentence() == voice.ASKED and home.sessions.live("unit1") is None
            vars(conn).update(dict.fromkeys(question))
    conn.stop_event.set()


@run
async def test_an_open_riddle_can_be_solved_afterwards(home):
    conn = await connect(home)
    item = humor._catalog("riddles")[0]
    conn.active_riddle = humor.Riddle(item, time.monotonic())
    with patch.object(listen, "_speak_once"):
        assert await voice.handle(conn, NUMBER[0])
    move = humor.current_move(conn, item["answer"])
    assert move.action == "correct" and item["explanation"] in move.text
    conn.stop_event.set()


@run
async def test_number_and_update_question_exclude_each_other(home):
    conn = await connect(home)
    assert not ota._busy(conn)
    voice.wish(conn)
    assert ota._busy(conn)
    conn.portal_wish = None
    home.sessions.number(home.a.scope)
    assert ota._busy(conn)
    with later(181):
        assert not ota._busy(conn)
    home.sessions.numbers.clear()
    with patch.object(consent, "blocked", return_value=True):
        await voice.handle(conn, NUMBER[0])
        voice.wish(conn)
        await frame(conn)
    assert home.sessions.live("unit1") is None
    conn.stop_event.set()


@run
async def test_the_wish_of_the_model_waits_for_its_turn_and_not_for_ever(home):
    conn = await connect(home)
    with patch.object(voice.follow_up, "speak", AsyncMock()) as speak:
        for state in (dict(_history_turn={"sid": 1}), dict(client_is_speaking=True), dict(client_abort=False, close_after_chat=True)):
            voice.wish(conn)
            before = {k: getattr(conn, k) for k in state}
            vars(conn).update(state)
            await frame(conn)
            vars(conn).update(before)
            assert not speak.called and conn.portal_wish
        await voice.handle(conn, "Hány óra van?")  # The user went on to something else.
        await frame(conn)
        voice.wish(conn)
        conn.portal_wish -= voice.WISH_TTL + 1
        await frame(conn)
        assert not speak.called
        voice.wish(conn)
        await frame(conn)
        await frame(conn)
        assert speak.await_count == 1 and private_speech.private(speak.await_args.kwargs["sid"])
    conn.stop_event.set()


# --- Signing out and notices -----------------------------------------------------------------------------------------------------------

@run
async def test_signing_everybody_out(home):
    conn = await connect(home)
    token, theirs = [home.sessions.login(home.sessions.issue(svc.scope)) for svc in (home.a, home.b)]
    live = home.sessions.number(home.a.scope)[0]
    pending = home.sessions.issue(home.a.scope)
    with patch.object(listen, "_speak_once") as said:
        with patch.object(portal, "atomic_json", side_effect=OSError):
            assert await voice.handle(conn, "Léptess ki mindenkit!")
            assert said.call_args.args[1] == voice.NOT_SAVED  # Not "kész" before it is written.
            with pytest.raises(OSError):
                home.sessions.resolve(token)
        assert await voice.handle(conn, "Léptess ki mindenkit!")
        assert said.call_args.args[1] == voice.SIGNED_OUT
    assert not home.sessions.resolve(token) and not home.sessions.login(pending) and home.sessions.live("unit1") is None and live
    assert home.sessions.resolve(theirs) == home.b.scope
    conn.stop_event.set()


@run
async def test_notice_waits_for_silence_and_is_told_once(home):
    conn, other = await connect(home), await connect(home, home.b)
    number = home.sessions.number(home.a.scope)[0]
    assert home.sessions.sign_in(home.sessions.check(number.digits, code=home.codes[0]), None, "Telefon, Chrome")
    home.registry.portal = home.sessions = again = Sessions(home.registry)  # A restart in between.
    again.reconcile()
    await silence(other)
    assert not other.websocket.send.await_count
    for state in (dict(client_have_voice=True), dict(client_is_speaking=True), dict(_history_turn={"sid": 1})):
        before = {k: getattr(conn, k, None) for k in state}
        vars(conn).update(state)
        await silence(conn)
        vars(conn).update(before)
    await frame(conn)
    assert not conn.websocket.send.await_count
    await silence(conn)
    await conn.played()
    assert conn.shown.startswith("Valaki belépett a családi oldalra") and "Léptess ki mindenkit" in conn.shown
    await frame(conn)
    await conn.portal_task
    assert not again.notices("unit1") and not json.loads(again.path.read_text())["robots"]["unit1"]["notices"]
    await silence(conn)
    assert sum('"start"' in str(c) for c in conn.websocket.send.await_args_list) == 1
    for c in (conn, other):
        c.stop_event.set()


@run
async def test_cut_off_notice_comes_again_but_not_for_ever(home):
    conn = await connect(home)
    home.sessions.robots["unit1"]["notices"].append("approval")
    with patch.object(voice.follow_up, "speak", AsyncMock()) as speak:
        for _ in range(4):
            await silence(conn)
        assert speak.await_count == voice.TIMES and speak.await_args.args[1] == "Valaki engedélyt kapott a családi oldalon."
        fresh = await connect(home)
        await silence(fresh)
        assert speak.await_count == voice.TIMES + 1
    for c in (conn, fresh):
        c.stop_event.set()


@run
async def test_a_newer_turn_does_not_unmask_the_number(home):
    conn = await connect(home)
    lines = []
    sink = logger.add(lines.append, level=0, format="{message}")
    try:
        for _ in range(2):
            sid = conn.sentence_id = private_speech.new_sid()

            async def newer(*_):
                conn.sentence_id = "newer"
            conn.tts.tts_audio_first_sentence = True
            with patch.object(send, "send_tts_message", AsyncMock(side_effect=newer)), patch.object(send, "sendAudio", AsyncMock(side_effect=newer)):
                await send.sendAudioMessage(conn, send.SentenceType.FIRST, None, "A belépő szám: 47, 83, 12", sid)
        written = "".join(map(str, lines))
        assert "FIRST" in written and "belépő szám: …" in written and not re.search("47|83", written)
    finally:
        logger.remove(sink)
        conn.stop_event.set()


# --- The tool ---------------------------------------------------------------------------------------------------------------------------

@run
async def test_tool_is_offered_last_and_only_when_ready(home):
    named = []
    for svc in (home.a, home.b):
        conn = await connect(home, svc)
        # As every robot but the owner's gets it: all local tools are named there.
        base = {"Intent": {"function_call": {"functions": []}}, "selected_module": {"Intent": "function_call"}, "TTS": {}}
        conn.config = {**base, **project_config(dict(home.registry.config, **base), svc.scope)}
        named.append("parent_sign_in" in conn.config["Intent"]["function_call"]["functions"])
        tools = lambda: list(executor.ServerPluginExecutor(conn).get_tools())  # noqa: E731
        with_it = tools()
        assert with_it[-1] == "parent_sign_in"
        conn.device_key_verified = False
        assert tools() == with_it[:-1]
        with patch.object(home.registry, "portal", None):
            conn.device_key_verified = True
            assert tools() == with_it[:-1]
        conn.device_key_verified = False
        result = await plugin.parent_sign_in(conn)
        assert result.action == plugin.Action.REQLLM and not getattr(conn, "portal_wish", None)
        conn.stop_event.set()
    assert True in named
    assert plugin.DESC["function"]["parameters"]["properties"] == {} and len(json.dumps(plugin.DESC)) < 420


@run
async def test_two_devices_of_two_homes(home):
    first, second = await connect(home), await connect(home, home.b)
    with patch.object(listen, "_speak_once") as said:
        for conn in (first, second):
            await voice.handle(conn, NUMBER[0])
        spoken = [re.sub(r"\D", "", c.args[1]) for c in said.call_args_list]
    assert spoken == [digits_of(home), digits_of(home, home.b)] and spoken[0] != spoken[1]
    for conn in (first, second):
        conn.stop_event.set()


