"""Shared log suppression for public demos and isolated physical robots."""
from contextvars import ContextVar

private_logs = ContextVar("private_logs", default=False)
