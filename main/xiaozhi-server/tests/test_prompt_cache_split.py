"""ai-robot: the system prompt is sent as [static, dynamic] so the AI gateway can cache the static part.

The static part must be byte-identical between turns (no time, date, memory or speaker in it).
"""
import os
import sys
import types
from unittest import mock

from jinja2 import Template

try:
    from core.utils import dialogue as dialogue_mod
except FileNotFoundError:
    # No data/.config.yaml: voiceprint_provider sets up logging from the config at import. dialogue.py only needs
    # its UNKNOWN_SPEAKER_NAME, so stand in a minimal module (the real one is used whenever it imports).
    _stub = types.ModuleType("core.utils.voiceprint_provider")
    _stub.UNKNOWN_SPEAKER_NAME = "未知说话人"
    sys.modules["core.utils.voiceprint_provider"] = _stub
    sys.modules.pop("core.utils.dialogue", None)
    from core.utils import dialogue as dialogue_mod
    del sys.modules["core.utils.voiceprint_provider"]  # later imports get the real module (or its real error)

DYNAMIC_MARKER = dialogue_mod.DYNAMIC_MARKER
Dialogue = dialogue_mod.Dialogue
Message = dialogue_mod.Message
split_system_prompt = dialogue_mod.split_system_prompt

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "prompts", "agent-prompt.txt")


def _render(today_date="2026-12-20", today_weekday="vasárnap", family="Kinga: 6 éves, szereti a cicákat."):
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    # Same inputs as PromptManager.build_enhanced_prompt; current_time stays a placeholder for dialogue.py.
    return Template(tpl).render(
        base_prompt="Egy budapesti családnál élsz.", current_time="{{current_time}}", today_date=today_date,
        today_weekday=today_weekday, lunar_date="", local_address="", weather_info="", emojiList=[],
        device_id="aa:bb", client_ip="", dynamic_context="", language="magyar", emoji_enabled=True, family=family,
    )


def _system_parts(prompt, now="10:05", memory=None, speaker=None, voiceprint=None):
    d = Dialogue()
    d.update_system_message(prompt)
    d.put(Message(role="user", content="Mikor jön a busz?"))

    class _Now:
        @staticmethod
        def now():
            class _T:
                def strftime(self, fmt):
                    return now
            return _T()

    with mock.patch.object(dialogue_mod, "datetime", _Now):
        msgs = d.get_llm_dialogue_with_memory(memory, voiceprint or {}, speaker)
    return [m["content"] for m in msgs if m["role"] == "system"], msgs


def test_split_without_marker_keeps_one_part():
    assert split_system_prompt("just one prompt") == ["just one prompt"]


def test_split_at_marker():
    assert split_system_prompt(f"static rules\n{DYNAMIC_MARKER}\n<context>x</context>") == [
        "static rules", "<context>x</context>"]


def test_split_with_empty_side_falls_back_to_one_part():
    assert split_system_prompt(f"static only\n{DYNAMIC_MARKER}\n") == ["static only"]
    assert split_system_prompt(f"{DYNAMIC_MARKER}\ndynamic only") == ["dynamic only"]


def test_split_drops_repeated_markers():
    assert split_system_prompt(f"a{DYNAMIC_MARKER}b{DYNAMIC_MARKER}c") == ["a", "bc"]


def test_template_has_exactly_one_marker_before_context():
    prompt = _render()
    assert prompt.count(DYNAMIC_MARKER) == 1
    static, dynamic = split_system_prompt(prompt)
    assert "<context>" in dynamic and "<context>" not in static
    assert "{{current_time}}" in dynamic and "{{current_time}}" not in static


def test_dialogue_sends_two_system_messages_and_time_only_in_dynamic():
    parts, msgs = _system_parts(_render(), now="10:05")
    assert len(parts) == 2
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "system"
    assert "10:05" in parts[1] and "10:05" not in parts[0]
    assert DYNAMIC_MARKER not in parts[0] + parts[1]


def test_static_part_is_byte_identical_across_turns_and_days():
    a, _ = _system_parts(_render("2026-12-20", "vasárnap"), now="10:05")
    b, _ = _system_parts(_render("2026-12-21", "hétfő"), now="23:59")
    assert a[0] == b[0]
    assert a[1] != b[1]


def test_family_and_persona_stay_in_static_part():
    parts, _ = _system_parts(_render(family="Kinga: 6 éves, szereti a cicákat."))
    assert "Kinga: 6 éves" in parts[0]
    assert "<identity>" in parts[0]


def test_speaker_info_goes_to_dynamic_part():
    parts, _ = _system_parts(_render(), speaker="Kinga", voiceprint={"speakers": ["id1,Kinga,a kislány"]})
    assert "Kinga" in parts[1] and "speakers_info" in parts[1]
    assert "speakers_info" not in parts[0]


def test_prompt_without_marker_behaves_as_before():
    parts, _ = _system_parts("Te egy robot vagy. Idő: {{current_time}}", now="08:00")
    assert parts == ["Te egy robot vagy. Idő: 08:00"]
