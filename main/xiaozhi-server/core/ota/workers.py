"""Bounded workers shared by OTA's public, WebSocket, and admin entry points."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial


MAX_PENDING = 16


class OtaBusy(RuntimeError):
    """The OTA worker queue is full."""


class OtaWorkers:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ota")
        self._pending = 0
        self._room = asyncio.Event()
        self._room.set()

    def submit(self, func, *args, essential=False, **kwargs):
        if self._pending >= MAX_PENDING and not essential:
            raise OtaBusy()
        loop = asyncio.get_running_loop()
        job = loop.run_in_executor(self._pool, copy_context().run, partial(func, *args, **kwargs))
        self._pending += 1
        if self._pending >= MAX_PENDING:
            self._room.clear()
        job.add_done_callback(self._done)
        return job

    def _done(self, job):
        self._pending -= 1
        if self._pending < MAX_PENDING:
            self._room.set()
        if not job.cancelled():
            job.exception()  # A disconnected caller may no longer be awaiting this result.

    async def run(self, func, *args, **kwargs):
        return await asyncio.shield(self.submit(func, *args, **kwargs))

    async def enqueue(self, func, *args, **kwargs):
        # Wait to submit instead of rejecting proof traffic or growing the executor queue.
        while self._pending >= MAX_PENDING:
            await self._room.wait()
        return self.submit(func, *args, **kwargs)

    async def run_queued(self, func, *args, **kwargs):
        return await asyncio.shield(await self.enqueue(func, *args, **kwargs))

    def close(self):
        self._pool.shutdown(wait=False)
