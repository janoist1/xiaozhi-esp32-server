"""Bounded workers shared by OTA's public, WebSocket, and admin entry points."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial


class OtaBusy(RuntimeError):
    """The OTA worker queue is full."""


class OtaWorkers:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ota")
        self._pending = 0

    def submit(self, func, *args, essential=False, **kwargs):
        if self._pending >= 16 and not essential:
            raise OtaBusy()
        loop = asyncio.get_running_loop()
        job = loop.run_in_executor(self._pool, copy_context().run, partial(func, *args, **kwargs))
        self._pending += 1
        job.add_done_callback(self._done)
        return job

    def _done(self, job):
        self._pending -= 1
        if not job.cancelled():
            job.exception()  # A disconnected caller may no longer be awaiting this result.

    async def run(self, func, *args, **kwargs):
        return await asyncio.shield(self.submit(func, *args, **kwargs))

    def close(self):
        self._pool.shutdown(wait=False)
