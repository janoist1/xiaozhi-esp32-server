"""Best-effort monotonic timing from speech end to the first real reply packet."""
import logging
import threading
import time


_STEPS = (
    ("eot", "speech_end>eot"),
    ("asr_final", ">asr"),
    ("llm_start", ">llm_start"),
    ("llm_first", ">first_token"),
    ("seg_first", ">first_seg"),
    ("pcm_first", ">first_pcm"),
    ("opus_first", ">first_opus"),
)
# Chat and the TTS worker can overlap. Keep the sid check and mutation together.
_lock = threading.Lock()


def _marks(conn):
    marks = getattr(conn, "turn_t", None)
    if not isinstance(marks, dict):
        conn.turn_t = marks = {}
    return marks


def mark(conn, name, t=None, only_once=False, *, sid=None):
    """Return True if recorded. Late chunks must not restart a reported or replaced reply."""
    try:
        with _lock:
            marks = _marks(conn)
            if sid is not None and marks.get("sid") != sid:
                return False
            if only_once and name in marks:
                return False
            marks[name] = time.monotonic() if t is None else t
            return True
    except Exception:
        return False


def begin_reply(conn, sentence_id):
    """Keep the incoming speech/ASR marks, even when the previous reply was aborted."""
    try:
        with _lock:
            marks = _marks(conn)
            for name in tuple(marks):
                if name not in ("speech_end", "eot", "asr_final"):
                    del marks[name]
            marks.update(sid=sentence_id, llm_start=time.monotonic())
    except Exception:
        pass


# ai-robot: expose the same deltas (seconds) even when playback was interrupted.
def _breakdown(times):
    result = {}
    previous = times.get("speech_end")
    fields = ("eot", "asr", "llm_start", "first_token", "first_seg", "first_pcm", "first_opus")
    for (name, _), field in zip(_STEPS, fields):
        current = times.get(name)
        result[field] = None if current is None or previous is None else round(current - previous, 3)
        if current is not None:
            previous = current
    start = times.get("speech_end", times.get("eot"))
    end = times.get("opus_first")
    result["total"] = None if start is None or end is None else round(end - start, 3)
    return result


def snapshot(conn, sid):
    with _lock:
        marks = _marks(conn)
        return _breakdown(marks if marks.get("sid") == sid else {})


def report(conn, *, sid=None):
    try:
        with _lock:
            marks = _marks(conn)
            if not marks or (sid is not None and marks.get("sid") != sid):
                return
            # Drain in place before logging so a new turn can start during log I/O.
            times = marks.copy()
            marks.clear()

        # ai-robot: hand timing to the matching turn before logging.
        from core.utils import turn_record
        latency = _breakdown(times)
        turn_record.timing(conn, times.get("sid"), latency, "filler" in times)
        if getattr(conn, "early_turn", None):
            from core import early_start
            early_start.heard(conn, latency["total"])
        parts = []
        previous = times.get("speech_end")
        for name, label in _STEPS:
            current = times.get(name)
            delta = "-" if current is None or previous is None else f"{current - previous:.2f}"
            parts.append(f"{label} {delta}")
            if current is not None:
                previous = current

        start = times.get("speech_end", times.get("eot"))
        end = times.get("opus_first")
        total = "-" if start is None or end is None else f"{end - start:.2f}s"
        parts.append(f"total {total}")
        if "filler" in times:
            if start is not None:
                parts.append(f"filler at {times['filler'] - start:.2f}s")
            elif "llm_start" in times:
                parts.append(f"filler at {times['filler'] - times['llm_start']:.2f}s from llm_start")
        if "asr_final" in times:
            interface = getattr(getattr(conn, "asr", None), "interface_type", None)
            kind = {"NON_STREAM": "rest", "STREAM": "stream"}.get(getattr(interface, "name", None))
            if kind:
                parts.append(f"asr={kind}")
        log = getattr(conn, "logger", None) or logging.getLogger(__name__)
        if hasattr(log, "bind"):
            log = log.bind(tag=__name__)
        log.info("turn timing: " + " | ".join(parts))
        return latency
    except Exception:
        pass
