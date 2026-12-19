"""Offline tests for the per-connection timing marks."""
import sys as _sys
from pathlib import Path as _P
_sys.path.insert(0, str(_P(__file__).resolve().parent))
from ai_robot_paths import ROOT, patch_path, patch_dir_for  # noqa: E402
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


path = patch_path("turn_timing.py")
spec = importlib.util.spec_from_file_location("turn_timing", path)
timing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)


def test_marks_and_new_reply():
    conn = SimpleNamespace()
    timing.mark(conn, "speech_end", 0.0)
    timing.mark(conn, "speech_end", 1.0, only_once=True)
    timing.mark(conn, "eot", 0.5)
    timing.mark(conn, "eot", 0.75)
    marks = conn.turn_t
    marks.update(asr_final=1.0, sid="old", llm_start=1.1, llm_first=1.2,
                 seg_first=1.3, pcm_first=1.4, opus_first=1.5, filler=1.6)
    with patch.object(timing, "time", SimpleNamespace(monotonic=lambda: 2.0)):
        timing.begin_reply(conn, "new")
        timing.mark(conn, "llm_first", sid="old")
        timing.report(conn, sid="old")
    assert conn.turn_t is marks
    assert marks == dict(speech_end=0.0, eot=0.75, asr_final=1.0, sid="new", llm_start=2.0)
    timing.mark(conn, "llm_first", 2.1, only_once=True, sid="new")
    timing.mark(conn, "llm_first", 2.2, only_once=True, sid="new")
    assert marks["llm_first"] == 2.1


@pytest.mark.parametrize("interface,kind", [("STREAM", "stream"), ("NON_STREAM", "rest")])
def test_report(interface, kind):
    marks = dict(sid="reply", speech_end=10.0, eot=10.74, asr_final=11.72, llm_start=11.73,
                 llm_first=12.35, seg_first=12.38, pcm_first=12.85, opus_first=12.86, filler=12.0)
    conn = SimpleNamespace(turn_t=marks, logger=Mock(),
                           asr=SimpleNamespace(interface_type=SimpleNamespace(name=interface)))
    timing.report(conn)
    timing.mark(conn, "llm_first", sid="reply")
    timing.report(conn)
    conn.logger.bind.return_value.info.assert_called_once_with(
        "turn timing: speech_end>eot 0.74 | >asr 0.98 | >llm_start 0.01 | >first_token 0.62 | "
        f">first_seg 0.03 | >first_pcm 0.47 | >first_opus 0.01 | total 2.86s | filler at 2.00s | asr={kind}"
    )
    assert conn.turn_t is marks and not marks


def test_missing_steps_use_previous_present_mark():
    conn = SimpleNamespace(logger=Mock(), turn_t=dict(eot=0.0, llm_start=1.0, seg_first=1.5, opus_first=2.25))
    timing.report(conn)
    conn.logger.bind.return_value.info.assert_called_once_with(
        "turn timing: speech_end>eot - | >asr - | >llm_start 1.00 | >first_token - | "
        ">first_seg 0.50 | >first_pcm - | >first_opus 0.75 | total 2.25s"
    )


def test_missing_total_and_broken_logger():
    conn = SimpleNamespace(logger=Mock(), turn_t={"llm_start": 3.0, "filler": 6.0, "opus_first": 7.0})
    timing.report(conn)
    info = conn.logger.bind.return_value.info
    assert info.call_args.args[0].endswith(">first_opus 4.00 | total - | filler at 3.00s from llm_start")
    info.side_effect = RuntimeError()
    timing.begin_reply(conn, "reply")
    timing.report(conn)
    assert conn.turn_t == {}


@pytest.mark.parametrize("conn", [None, object(), SimpleNamespace(), SimpleNamespace(turn_t=None)])
def test_missing_state_never_breaks_a_turn(conn):
    timing.report(conn)
    timing.mark(conn, "eot")
    timing.begin_reply(conn, "reply")
    timing.report(conn)
