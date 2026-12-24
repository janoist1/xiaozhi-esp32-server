"""Shared log suppression for public demos and isolated physical robots."""
import traceback
from contextvars import ContextVar
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
private_logs = ContextVar("private_logs", default=False)


def error_place(exc):
    """The type of an error and where our own code met it: "OSError in start, quiz.py:138". Never its text, which can hold what was said."""
    frames = traceback.extract_tb(exc.__traceback__)
    own = [f for f in frames if Path(f.filename).is_relative_to(_ROOT) and "site-packages" not in f.filename] or frames
    return f"{type(exc).__name__} in {own[-1].name}, {Path(own[-1].filename).name}:{own[-1].lineno}" if own else type(exc).__name__
