"""The thread ("fonal") of a conversation: a note of what the child is trying to say or get. Fast and slow: a model in the background keeps the note
(keeper.py), the one that talks only reads it.

This package is the logic and nothing else. It imports only itself and the standard library, so that another server can take it as it is; the clock and the
model are handed in, and everything that goes in or comes out is plain data. What belongs to this server is in core/thread_adapter.py.
Rules and measurements: ai-robot/docs/THREAD.md."""
from .thread import Job, Thread, View

__all__ = ["Job", "Thread", "View"]
