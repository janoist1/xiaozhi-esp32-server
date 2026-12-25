"""Clear requests without the model, and what the wait sounds like around a tool."""
import asyncio
import importlib
import json
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core import early_start
from core.kids import lines
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import borders, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import LEGS, conn, live  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)
from tests.test_thinking_filler import forget, player, thinking_filler

with patch.dict(sys.modules), patch.object(importlib.import_module("config.logger"), "setup_logging"):  # The log needs a configuration file.
    from core import direct
    from plugins_func.functions import home_control
    from plugins_func.functions.home_control_core import Device
    _PLUGINS = {name: module for name, module in sys.modules.items() if name.startswith("plugins_func")}
    _added = dict(sys.modules)
forget(_added)
Action, ActionResponse = thinking_filler.Action, thinking_filler.ActionResponse

ALL = frozenset({direct.STATUS, direct.VOLUME, direct.CAMERA, direct.MAGIC, direct.HOME})
STATUS = '{"audio_speaker": {"volume": 70}, "battery": {"level": 82, "charging": false}}'


def lamps(*names):
    devices = [Device(name, f"light.l{i}") for i, name in enumerate(names)] + [Device("fűtés", "climate.panel")]
    home = patch.object(home_control, "household_setup", return_value=("home", NS(devices=devices)))

    @contextmanager
    def both():
        with patch.dict(sys.modules, _PLUGINS), home:
            yield
    return both()


def steps(text, *results, tools=ALL, here=None, lights=("nappali lámpa",)):
    """What the request does: calls and texts, or None when the model gets it."""
    here = here or NS(dialogue=NS(dialogue=[]), headers={}, config={}, common_config={})
    with lamps(*lights):
        found = direct.find(here, text, tools)
        if found is None:
            return None
        done, results = [next(found)], list(results)
        while results:
            try:
                done.append(found.send(results.pop(0)))
            except StopIteration:
                break
        return done


# --- Which sentences -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, level", [
    ("Hangosabban!", 90), ("Halkabban!", 50), ("Robi, beszélj egy kicsit halkabban, légyszi!", 60), ("Beszélj sokkal hangosabban!", 100),
    ("Legyél hangosabb!", 90), ("Tudnál halkabban beszélni?", 50), ("Vedd fel a hangerőt!", 90), ("A hangerőt vedd lejjebb!", 50),
    ("Halkítsd le magad!", 50), ("Túl hangos vagy!", 50), ("Nem hallom, hangosabban!", 90),
    ("Beszélj hangosabban kicsit!", 80), ("Beszélj halkabban egy kicsit!", 60), ("Hangosabban sokkal!", 100), ("Még hangosabban!", 90), ("Beszélj még egy kicsit hangosabban!", 80)])
def test_the_volume(text, level):
    done = steps(text, STATUS, "true")
    assert done[:2] == [(direct.STATUS, {}), (direct.VOLUME, dict(volume=level))]
    assert done[2] == f"Rendben, {'hangosabb' if level > 70 else 'halkabb'} lettem."


@pytest.mark.parametrize("volume, text, said", [(100, "Hangosabban!", "hangosabb"), (10, "Halkabban!", "halkabb"), (0, "Halkabban!", "halkabb")])
def test_the_volume_at_its_end(volume, text, said):
    assert steps(text, json.dumps(dict(audio_speaker=dict(volume=volume)))) == [(direct.STATUS, {}), f"Ennél {said} már nem tudok lenni."]


@pytest.mark.parametrize("results", [("?",), ("[]",), ('{"audio_speaker": {}}',), (STATUS, "error"), (STATUS, "false")])
def test_an_unclear_result_is_left_to_the_model(results):
    assert all(isinstance(step, tuple) for step in steps("Hangosabban!", *results))


@pytest.mark.parametrize("text", [
    "Mondd hangosabban!", "Ne beszélj hangosabban!", "Hangosabban ugat a kutya.", "Halkabban, mert alszik a baba!", "Vedd fel a hangot!", "Hangosabb.",
    "Mesélj halkabban!", "Mennyi az idő Londonban?", "Mennyi az idő, és mesélj!", "Hány óra van a pályán egy meccsben?", "Milyen nap van holnap?",
    "Mit látsz a képen?", "Mit látsz, amikor alszol?", "Mondd el újra a mesét!", "Mit mondtál a kutyáról?", "Az anyukám telefonja lemerült.",
    "Varázsolj nyulat a kalapból!", "Varázsolj el engem!", "Varázsolj egy pisztolyt a táskára!", "Varázsolj egy halott cicát!",
    "Varázsolj egy pillangót, amit mutatok!", "Varázsolj egy mesét!", "Varázsolt egy pillangót.", "Kapcsold fel a tévét!", "Kapcsold ki a fűtést!",
    "Ne kapcsold fel a lámpát!", "Kapcsold fel a lámpát, ha hazaérek!", "Szeretem a lámpát.", "Igen.", "", "Nem tudom."])
def test_everything_else_goes_to_the_model(text):
    assert steps(text) is None


@pytest.mark.parametrize("text", ["Mennyi az akkud?", "Hány százalékon vagy?", "Fel vagy töltve?", "Robi, mennyi az akkumulátorod?", "Hogy áll az akkud?"])
def test_the_battery(text):
    assert steps(text, STATUS) == [(direct.STATUS, {}), "Az akkum nyolcvankét százalékon áll."]


def test_the_battery_is_low_or_charging():
    def said(**battery):
        return steps("Mennyi az akkud?", json.dumps(dict(battery=battery)))[1:]
    assert said(level=15, charging=False) == ["Az akkum tizenöt százalékon áll. Jó lenne feltölteni."]
    assert said(level=15, charging=True) == ["Az akkum tizenöt százalékon áll, és éppen töltődöm."]
    assert said(level=100, charging=True) == ["Az akkum tele van."] and said() == []


@pytest.mark.parametrize("text", ["Mennyi az idő?", "Hány óra van?", "Szia Robi, mennyi most az idő?", "Mondd meg, hány óra van!", "Meg tudod mondani, mennyi az idő?"])
def test_asking_for_the_time(text):
    assert steps(text)[0].endswith(" van.")


@pytest.mark.parametrize("at, said", [
    ((0, 5), "Éjjel tizenkét óra öt perc van."), ((7, 0), "Reggel hét óra van."), ((10, 2), "Délelőtt tíz óra két perc van."),
    ((0, 0), "Éjfél van."), ((4, 0), "Hajnali négy óra van."), ((22, 0), "Este tíz óra van."), ((12, 0), "Pont dél van."),
    ((12, 5), "Tizenkét óra öt perc van."), ((14, 32), "Délután két óra harminckét perc van."), ((19, 45), "Este hét óra negyvenöt perc van.")])
def test_the_time_in_words(at, said):
    assert next(direct._clock(datetime(2026, 12, 24, *at))) == said


def test_the_day():
    assert steps("Milyen nap van ma?")[0].startswith("Ma ") and steps("Ma milyen nap van?") and steps("Hányadika van ma?")
    assert next(direct._date(datetime(2026, 12, 24))) == "Ma december huszonnegyedike van."
    assert next(direct._date(datetime(2026, 5, 1))) == "Ma május elseje van."


@pytest.mark.parametrize("text, lights, call", [
    ("Kapcsold fel a lámpát!", ["álló lámpa"], ("álló lámpa", "turn_on")), ("A lámpát kapcsold le!", ["álló lámpa"], ("álló lámpa", "turn_off")),
    ("Kapcsold le a villanyt, légyszi!", ["álló lámpa"], ("álló lámpa", "turn_off")), ("Oltsd el a lámpát!", ["álló lámpa"], ("álló lámpa", "turn_off")),
    ("Kapcsold fel az álló lámpát!", ["álló lámpa", "konyhai lámpa"], ("álló lámpa", "turn_on")),
    ("Kapcsold fel a lámpát!", ["álló lámpa", "konyhai lámpa"], None), ("Kapcsold fel a lámpát!", [], None),
    ("Kapcsold fel a nappali lámpát!", ["álló lámpa"], None)])
def test_only_one_lamp_that_fits(text, lights, call):
    assert steps(text, lights=lights) == (call and [(direct.HOME, dict(device=call[0], action=call[1]))])


@pytest.mark.parametrize("text, what, bag", [
    ("Varázsolj egy pillangót!", "egy pillangó", ""), ("Varázsolj egy pillangót a táskára!", "egy pillangó", ""),
    ("Varázsolj egy piros szívet Panni táskájára!", "egy piros szív", "Panni táskája"), ("Robi, varázsolj nekem unikornist!", "egy unikornis", "")])
def test_magic_of_a_known_picture(text, what, bag):
    assert steps(text, "Elindult.") == [(direct.MAGIC, dict(description=what, bag=bag))]  # The model words the answer of the bag.


@pytest.mark.parametrize("text", ["Kapcsold be az összes táska fényét!", "Kapcsold be az összes táskát!", "Kapcsold ki mindegyik táskát!", "Kapcsold ki az összes táska fényét!"])
def test_all_bags_are_for_the_model_not_for_a_lamp(text):
    from core.utils.exit_phrases import is_exit_phrase

    assert steps(text, lights=("nappali lámpa", "karácsonyfa")) is None and steps(text, lights=("lámpa",)) is None and not is_exit_phrase(text)


def test_magic_alone_asks_and_seeing_asks_the_camera():
    assert steps("Varázsolj!") == steps("Varázsolj valamit a táskára!") == ["Varázsoljunk! Mit rajzoljak, és melyik táskára?"]
    assert steps("Mit látsz, Robi?") == [(direct.CAMERA, dict(question="Mit látsz, Robi?"))]


@pytest.mark.parametrize("text", ["Hangosabban!", "Mit látsz?", "Varázsolj!", "Mennyi az akkud?", "Kapcsold fel a lámpát!"])
def test_a_robot_without_the_tool(text):
    assert steps(text, tools=frozenset()) is None


@pytest.mark.parametrize("text", [
    "Varázsolj egy...", "Varázsolj egy", "Varázsolj,", "Varázsolj…", "Hangosabban,", "Kapcsold fel a...", "Kapcsold fel a lámpát,", "Mennyi az", "Mondd újra, hogy",
    "Varázsolj egy pillangót,", "Varázsolj egy pillangót a", "Varázsolj egy piros", "Mit látsz a", "Hány óra van,"])
def test_an_unfinished_sentence_starts_nothing(text):
    assert steps(text, STATUS, "true", here=spoke("Jó", kept="Jó.")) is None


# --- The last answer -----------------------------------------------------------------------------------------------------

def spoke(*texts, kept=None, whole=True, **known):
    said = " ".join(texts)
    return NS(dialogue=NS(dialogue=[NS(role="assistant", content=kept, is_temporary=False)] if kept else []), headers={}, config={}, common_config={},
              _spoken_turn=dict(sid="a", texts=list(texts)), heard_reply=("a", said, time.monotonic()) if whole else None, previous_sentence_id="a", **known)


@pytest.mark.parametrize("text", ["Mondd újra!", "Gond újra.", "Mit mondtál?", "Nem értettem, mondd még egyszer!", "Ismételd meg!", "Az előbb mit mondtál?"])
def test_the_last_answer_again(text):
    kept = "🙂 A csiga lassú. Te láttál már?"
    assert steps(text, here=spoke("Hmm, gondolkodom", "A csiga lassú", "Te láttál már?", kept=kept)) == [kept]
    assert steps(text, here=spoke("Jó, játsszunk", kept="Régi válasz.")) == ["Jó, játsszunk."]  # The server's own words are not in the history.


@pytest.mark.parametrize("here", [
    spoke("Egy", kept="Egy.", whole=False), spoke("Egyszer volt", kept="Egyszer volt.", story_active=True), spoke("szó " * 61),
    NS(dialogue=NS(dialogue=[]), headers={}, config={})])
def test_a_tale_or_half_an_answer_is_not_said_again(here):
    assert steps("Mondd újra!", here=here) is None


# --- A whole turn --------------------------------------------------------------------------------------------------------

SLOW = object()


@pytest.fixture
def house(talk, robot):  # noqa: F811
    real, _, say = talk
    module, own = robot[0], robot[0].thinking_filler  # The harness loads its modules anew, with an Action of their own.
    calls, answers = [], {}

    async def run(conn, data, speaker=None, **_):
        calls.append((data["name"], json.loads(data["arguments"])))
        found = answers[data["name"]]
        if found is SLOW:
            await asyncio.Event().wait()
        if isinstance(found, Exception):
            raise found
        if isinstance(found, ActionResponse):
            return module.ActionResponse(module.Action[found.action.name], found.result, found.response)
        return module.ActionResponse(module.Action.REQLLM, found)
    functions = [dict(type="function", function=dict(name=name)) for name in ALL]
    with patch.object(real.func_handler, "get_functions", lambda: functions), patch.object(real.func_handler, "handle_llm_function_call", run), \
            patch.object(module.direct, "_lamp", lambda conn, words: direct._switch("lámpa", "turn_on") if words == "kapcsold fel a lampat" else None), \
            patch.multiple(own, Action=module.Action, ActionResponse=module.ActionResponse):
        yield real, say, calls, answers


def told(real):
    return "".join(getattr(m, "content_detail", None) or "" for m in real.queued).strip()


def test_a_direct_turn_leaves_the_trace_of_any_other(house):
    real, say, calls, answers = house
    answers.update({direct.STATUS: STATUS, direct.VOLUME: "true"})
    say("Hangosabban!")
    assert not real.llm.response_with_functions.called
    assert calls == [(direct.STATUS, {}), (direct.VOLUME, dict(volume=90))] and told(real) == "Rendben, hangosabb lettem."
    trace = [(m.role, getattr(m, "content", None) or m.tool_calls[0]["function"]["name"]) for m in real.dialogue.dialogue if not getattr(m, "is_temporary", False)][-6:]
    assert trace == [("user", "Hangosabban!"), ("assistant", direct.STATUS), ("tool", STATUS), ("assistant", direct.VOLUME), ("tool", "true"),
                     ("assistant", "Rendben, hangosabb lettem.")]
    assert borders(real) == ["FIRST", "LAST"]


@pytest.mark.parametrize("failure", [ActionResponse(Action.ERROR, response="工具调用请求超时"), ActionResponse(Action.NOTFOUND, response="x"), TimeoutError("x")])
def test_the_model_tells_a_failure(house, failure):
    real, say, calls, answers = house
    answers.update({direct.STATUS: STATUS, direct.VOLUME: failure})
    say("Hangosabban!", "Ez most nem sikerült.")
    assert told(real) == "Ez most nem sikerült." and real.said == [] and real.dialogue.dialogue[-2].content.startswith(direct.FAILED)
    ends = type(real).chat.__globals__["turn_record"].tool_end.call_args_list
    assert [call.args[4] for call in ends] == [False, True]  # The record of the turn shows the failure.


def test_a_tool_that_takes_too_long_is_a_failure_of_a_direct_request(house):
    real, say, calls, answers = house
    answers[direct.STATUS] = SLOW
    with patch.dict(real.config, tool_call_timeout=0):
        say("Hangosabban!", "Ez most nem sikerült.")
    assert told(real) == "Ez most nem sikerült." and real.said == [] and direct.VOLUME not in dict(calls)


def test_the_model_tells_a_failure_in_its_own_turn_too(house):
    """The voice read "工具调用请求超时" aloud."""
    real, say, calls, answers = house
    answers[direct.VOLUME] = ActionResponse(Action.ERROR, response="工具调用请求超时")
    call = NS(index=0, id="c1", type="function", function=NS(name=direct.VOLUME, arguments='{"volume": 30}'))
    real.llm.response_with_functions.side_effect = [iter([(None, [call])]), iter([("Ez most nem sikerült.", None)])]

    async def run():
        real.loop = asyncio.get_running_loop()
        await asyncio.to_thread(real.chat, "Legyen a hangerő harminc!")
    asyncio.run(run())
    assert told(real) == "Ez most nem sikerült." and real.said == []
    result = next(m.content for m in reversed(real.dialogue.dialogue) if m.role == "tool")
    assert result.startswith(direct.FAILED) and "超时" in result


def after_a_tale(real, told):
    """The state behind a tale. told: as the history kept it."""
    real.story_active, real.story_told, real.config["story_mode"] = True, True, {"enabled": True}
    real.dialogue.dialogue += [NS(role="user", content="Mesélj!", is_temporary=False, tool_calls=None), NS(role="assistant", content=told, is_temporary=False, tool_calls=None)]


@pytest.mark.parametrize("level, asked", [(70, [direct.STATUS, direct.VOLUME]), (100, [direct.STATUS])])
def test_a_tale_goes_on_after_another_volume(house, level, asked):
    from core.utils import story_mode
    real, say, calls, answers = house
    after_a_tale(real, "Élt egyszer egy kis róka. [félbeszakítva]")
    answers.update({direct.STATUS: json.dumps(dict(audio_speaker=dict(volume=level))), direct.VOLUME: "true"})
    say("Hangosabban!", "A róka elindult az erdőbe.")
    assert [name for name, _ in calls] == asked and told(real) == "A róka elindult az erdőbe." and real.story_active
    request = real.llm.response_with_functions.call_args.args[1]
    assert any(story_mode.RESUME in str(m.get("content")) for m in request if m["role"] == "system")
    say("Mi a kedvenc színed?", "A kék.")
    assert not real.story_active and not real.story_resumes


def test_a_tale_that_was_told_to_its_end_does_not_begin_again(house):
    real, say, calls, answers = house
    after_a_tale(real, "Itt a vége, fuss el véle!")
    answers.update({direct.STATUS: STATUS, direct.VOLUME: "true"})
    say("Hangosabban!")
    assert told(real) == "Rendben, hangosabb lettem." and not real.story_active and not real.llm.response_with_functions.called


@pytest.mark.parametrize("text", ["Hangosabban!", "Halkabban, Robi!", "Túl halk vagy!"])
def test_words_about_the_volume(text):
    assert direct.louder_or_softer(text) and not direct.louder_or_softer("A róka hangosabban kiabált?") and not direct.louder_or_softer("Mesélj hangosabban egy másikat!")


def test_the_lamp_speaks_for_itself(house):
    real, say, calls, answers = house
    answers[direct.HOME] = ActionResponse(Action.RESPONSE, "A lámpa felkapcsolva.", "A lámpa felkapcsolva.")
    say("Kapcsold fel a lámpát!")
    assert real.said == ["A lámpa felkapcsolva."] and not real.llm.response_with_functions.called


def test_in_a_game_or_beside_a_lesson_nothing_changes(house):
    real, say, calls, _ = house
    real.active_riddle = humor.Riddle(LEGS, time.monotonic())
    assert direct.responses(real, "Mennyi az idő?", 0, "s", []) is None
    real.active_riddle = None
    assert direct.responses(real, "Mennyi az idő?", 0, "s", [])
    assert direct.wanted(real, "Mennyi az idő?", frozenset()) and not direct.wanted(real, "Miért?", ALL) and not direct.wanted(real, None, ALL)
    real.intent_type = "function_call"
    with patch.object(early_start.llm_request, "tools", return_value=[{"function": {"name": n}} for n in ALL]), patch.dict(sys.modules, {"core.direct": direct}), patch.object(sys.modules["core"], "direct", direct):
        assert early_start._local(real, "Mennyi az idő?") and early_start._local(real, "Hangosabban!") and not early_start._local(real, "Miért?")
    real.lesson = NS()
    assert not direct.wanted(real, "Mennyi az idő?", ALL)
    assert direct.responses(real, "Mennyi az idő?", 0, "s", []) is None


def test_an_error_here_never_costs_the_turn(house):
    real, say, *_ = house
    with patch.object(type(real).chat.__globals__["direct"], "find", side_effect=RuntimeError("private")):
        say("Mennyi az idő?", "Kettő.")
    assert told(real) == "Kettő."


# --- The wait around a tool ----------------------------------------------------------------------------------------------

def around(name, result, *, arguments="{}", ran=0.0, during=False):
    """The phrase that comes when the timer rings while the tool runs, or after it, and the delays that were set."""
    here, delays, rings = player(), [], []

    def timer(delay, run, args):
        if delay in thinking_filler.SLOW_BAG_S:  # tests/test_thinking_filler.py
            return Mock()
        delays.append(delay)
        rings.append(lambda: run(*args))
        return Mock()

    async def turn():
        async def work():
            if during:
                running = here._robot_filler["running"]
                entry = running[0]
                running[0] = (entry[0] - ran, entry[1])
                rings[-1]()
                running[0] = entry
            return result
        await thinking_filler.during(here, "s", dict(name=name, arguments=arguments), work())
    with patch.object(thinking_filler.threading, "Timer", timer), patch.object(thinking_filler.thinking_look, "end", AsyncMock()) as eyes:
        thinking_filler.arm(here, "s", "Csináld!")
        asyncio.run(turn())
        if not during:
            rings[-1]()
    queue = here.tts.tts_text_queue
    return (queue.get_nowait().content_detail.strip() if not queue.empty() else None), delays, eyes.await_count


def test_after_a_sure_action_one_short_confirmation():
    said, delays, eyes = around(direct.VOLUME, ActionResponse(Action.REQLLM, "true"))
    assert said in lines.catalog()["filler.done"] and delays[-1] == 1.0 and eyes == 1


def test_an_action_that_may_have_failed_in_words_gets_silence():
    assert around(direct.MAGIC, ActionResponse(Action.REQLLM, "Nem látok bekapcsolt táskát."))[::2] == (None, 1)


@pytest.mark.parametrize("name, arguments, result", [
    (direct.VOLUME, "{}", ActionResponse(Action.ERROR, "x")), (direct.VOLUME, "{}", None), ("get_departures", "{}", ActionResponse(Action.REQLLM, "7:05")),
    (direct.HOME, '{"action": "status"}', ActionResponse(Action.REQLLM, "Bent húsz fok van."))])
def test_after_a_failure_or_a_look_the_model_may_still_think(name, arguments, result):
    said, delays, eyes = around(name, result, arguments=arguments)
    assert said in lines.catalog()["filler"] and len(delays) == 1 and eyes == 0


@pytest.mark.parametrize("name, ran, key", [(direct.MAGIC, 3.0, "filler.work"), (direct.MAGIC, 0.5, None), ("get_departures", 0.1, "filler.look")])
def test_while_a_tool_runs_the_phrase_says_what_happens(name, ran, key):
    said, delays, _ = around(name, ActionResponse(Action.REQLLM, "Elindult."), ran=ran, during=True)
    assert (said in lines.catalog()[key]) if key else (said is None and delays[1] == pytest.approx(1.5, abs=0.1))


def test_a_direct_answer_is_decided_before_an_early_draft(house):
    real, say, *_ = house
    with patch.object(type(real).chat.__globals__["early_start"], "adopt") as adopt:
        say("Mennyi az idő?")
        assert told(real).endswith(" van.") and not adopt.called


def test_no_confirmation_while_another_tool_may_still_fail():
    here = player()
    thinking_filler.arm(here, "s", "Hangosabban, és mit látsz?")
    st = here._robot_filler
    st["timer"].cancel()
    st.update(acted=True, sure=True, running=[(time.monotonic(), False)])
    thinking_filler._fire(here, st)
    assert st["phrase"] in lines.catalog()["filler.look"]


def test_the_sign_in_number_is_not_said_again():
    from core.utils import private_speech

    said = NS(role="assistant", content="Mondom a belépő számot! Három percig jó.", is_temporary=False)
    for sid, again in ((private_speech.new_sid(), False), ("s", True)):
        here = NS(dialogue=NS(dialogue=[said]), headers={}, config={}, common_config={}, _spoken_turn=dict(sid=sid, texts=[said.content]))
        with patch.object(direct.spoken_history, "last_reply", return_value=said.content):
            assert (direct._last_answer(here) != "") is again


def test_six_is_not_a_filler_word_and_learning_a_voice_is_for_the_model(house):
    assert steps("Varázsolj hat halat!") is None and steps("Hát varázsolj egy halat!")
    here = house[0]
    assert direct._free(here)
    here.voice_enrollment = object()
    assert not direct._free(here)


# --- A held turn in the real chat() ---------------------------------------------------------------------------------------

@pytest.fixture
def held(house):
    real, say, calls, answers = house
    repair = type(real).chat.__globals__["turn_repair"]
    real.logger, real.client_listen_mode, real.client_is_speaking, real.intent_type = Mock(), "auto", False, "function_call"

    def hold(text, sid, *results):
        """One turn that was heard, up to the first sound."""
        real._held_turn = repair.Held(text, None, firsts=getattr(real, "_joined_turn", ()))
        repair.own(real, sid)
        real.sentence_id = sid
        real.llm.response_with_functions.side_effect = [iter([(result, None)]) if isinstance(result, str) else result for result in results]

        async def run():
            real.loop, real.stop_event, real.asr = asyncio.get_running_loop(), asyncio.Event(), NS(_turn=None)
            await asyncio.to_thread(real.chat, text, current_sentence_id=sid)
        with patch.dict(sys.modules, {"core.handle.sendAudioHandle": NS(send_tts_message=AsyncMock())}):
            asyncio.run(run())
    return real, repair, hold, calls, answers


def said(real):
    return [(m.role, m.content) for m in real.dialogue.dialogue if not getattr(m, "is_temporary", False) and m.role in ("user", "assistant") and m.content]


def test_a_joined_turn_replaces_the_first_half_in_the_history(held):
    real, repair, hold, _, _ = held
    hold("Szeretem a macskákat.", "s1", "Én is!")
    before = said(real)
    hold("Képzeld tegnap.", "s2", "Mi volt tegnap?")
    first = real._held_turn
    assert said(real)[len(before):] == [("user", "Képzeld tegnap."), ("assistant", "Mi volt tegnap?")]
    first.cancelled, first.expects, real._replaced_sids = True, "Elestem.", ["s2"]
    text = repair.take(real, "Elestem.")
    assert text == "Képzeld tegnap. Elestem."
    hold(text, "s3", "Jaj, fáj még?")
    assert said(real) == before + [("user", text), ("assistant", "Jaj, fáj még?")]


def go_on(real, repair, text):
    """The child goes on with text while the reply is held."""
    async def run():
        await repair.heard(real, text)
        real._held_turn.guard.cancel() if real._held_turn.guard else None
    with patch.object(type(real).chat.__globals__["board"].hub, "interrupt", create=True), patch.object(repair.voiceid, "invalidate"), patch.object(repair.thinking_look, "end", AsyncMock()):
        asyncio.run(run())
    repair.expect(real, text)
    return repair.take(real, text)


def test_a_joined_request_that_the_server_answers_touches_no_other_turn(held):
    real, repair, hold, _, _ = held
    hold("Mondj egy", "s2", "Mit mondjak?")
    text = go_on(real, repair, "jó viccet most!")
    assert text == "Mondj egy jó viccet most!"
    hold(text, "s3", "x")
    joke = said(real)
    assert ("user", "Mondj egy") not in joke and not real._joined_turn
    hold("Ezt nem értem.", "s4", "Elmagyarázom.")
    assert said(real) == joke + [("user", "Ezt nem értem."), ("assistant", "Elmagyarázom.")]


def test_two_joins_while_the_worker_between_them_is_late(held):
    real, repair, hold, _, _ = held
    before = said(real)
    hold("Képzeld tegnap.", "s2", "Mi volt tegnap?")
    second = go_on(real, repair, "Elestem.")
    real._held_turn = repair.Held(second, None, firsts=real._joined_turn)
    repair.own(real, "s3")
    real.sentence_id = "s3"  # Its worker has not begun.
    third = go_on(real, repair, "És sírtam.")
    hold(third, "s4", "Jaj!")
    assert said(real) == before + [("user", "Képzeld tegnap. Elestem. És sírtam."), ("assistant", "Jaj!")]


def test_a_tale_and_what_it_is_about_are_one_request(held):
    real, repair, hold, _, _ = held
    real.story_active = False
    hold("Mesélj egy mesét!", "s2", "Hol volt, hol nem volt.")
    real.story_active = True  # As the request for a tale leaves it.
    assert go_on(real, repair, "A kis sárkányról!") == "Mesélj egy mesét! A kis sárkányról!"


def test_an_answer_that_nobody_heard_is_not_in_the_history_as_said(held):
    real, repair, hold, _, _ = held
    hold("Képzeld tegnap.", "s2", "Mi volt tegnap?")
    for message in real.dialogue.dialogue:
        message.tool_calls = getattr(message, "tool_calls", None)  # The harness's messages have none.
    assert go_on(real, repair, "Viszlát!") == "Viszlát!"  # It stands by itself.
    assert said(real)[-2:] == [("user", "Képzeld tegnap."), ("assistant", "[félbeszakítva]")]


def test_a_cancelled_turn_that_comes_late_leaves_nothing(held):
    real, repair, hold, _, _ = held
    before = said(real)
    real._replaced_sids = ["s2"]
    hold("Képzeld tegnap.", "s2", "Mi volt tegnap?")
    assert said(real) == before and not real.llm.response_with_functions.called


def test_a_tool_that_acts_closes_the_microphone_first(held):
    real, repair, hold, calls, answers = held
    answers[direct.VOLUME], answers[direct.STATUS] = "true", STATUS
    hold("Hangosabban!", "s2")
    assert [name for name, _ in calls] == [direct.STATUS, direct.VOLUME] and real._held_turn.opened
    hold("Mennyi az akkud?", "s3")
    assert not real._held_turn.opened


def test_a_resumed_tale_that_is_cut_again_goes_on_after_the_second_cut(house):
    real, _, _, answers = house
    answers.update({direct.STATUS: STATUS, direct.VOLUME: "true"})
    from tests.test_early_draft import Dialogue, Message

    asked = []
    type(real).chat.__globals__["Message"], real.dialogue = Message, Dialogue()
    real.dialogue.put(Message(role="system", content="You are a robot."))
    after_a_tale(real, "Élt egyszer egy róka. [félbeszakítva]")

    def model(_sid, messages, functions=None):
        asked.append(json.dumps(messages, ensure_ascii=False, default=str))
        yield "Elindult az erdőbe. ", None
        if len(asked) == 1:  # The button, while the model still writes.
            real._spoken_turn = dict(sid=real.sentence_id, texts=["Elindult az erdőbe."])
            real._spoken_aborted_sid, real.client_abort = real.sentence_id, True
        yield "Találkozott a farkassal.", None

    def say(text):
        async def run():
            real.loop = asyncio.get_running_loop()
            await asyncio.to_thread(real.chat, text)
        asyncio.run(run())

    with patch.object(real.llm, "response_with_functions", model):
        say("Hangosabban!")
        kept = [m.content for m in real.dialogue.dialogue if m.role == "assistant" and m.content][-1]
        real.client_abort = False
        say("Még hangosabban!")
    assert kept == "Elindult az erdőbe. [félbeszakítva]" and "farkassal" not in asked[1]
    assert "Elindult az erdőbe. [félbeszakítva]" in asked[1] and "cut short only because" in asked[1]
