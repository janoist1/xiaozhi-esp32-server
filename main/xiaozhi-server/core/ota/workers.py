"""Bounded workers shared by OTA's public, WebSocket, and admin entry points."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial


MAX_PENDING = 16


class OtaBusy(RuntimeError):
    """The OTA worker queue is full."""


class OtaWorkers:
    def __init__(self, *, max_workers=2, max_pending=None, thread_name_prefix="ota"):
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._max_pending = max_pending
        self._pending = 0

    def submit(self, func, *args, essential=False, **kwargs):
        self._try_acquire(essential)
        return self._start(func, *args, **kwargs)

    def _try_acquire(self, essential=False):
        # All callers run on the listener event loop. There is no await or waiter queue.
        limit = MAX_PENDING if self._max_pending is None else self._max_pending
        if self._pending >= limit and not essential:
            raise OtaBusy()
        self._pending += 1

    def _start(self, func, *args, **kwargs):
        try:
            loop = asyncio.get_running_loop()
            job = loop.run_in_executor(self._pool, copy_context().run, partial(func, *args, **kwargs))
        except BaseException:
            self._pending -= 1
            raise
        job.add_done_callback(self._done)
        return job

    def _done(self, job):
        self._pending -= 1
        if not job.cancelled():
            job.exception()  # A disconnected caller may no longer be awaiting this result.

    async def run(self, func, *args, **kwargs):
        return await asyncio.shield(self.submit(func, *args, **kwargs))

    @contextmanager
    def reserve(self):
        """Hold capacity for one operation while reading a bounded request body."""
        self._try_acquire()
        started = False

        async def run(func, *args, **kwargs):
            nonlocal started
            if started:
                raise RuntimeError("OTA reservation already used")
            started = True
            return await asyncio.shield(self._start(func, *args, **kwargs))

        try:
            yield run
        finally:
            if not started:
                self._pending -= 1

    async def run_queued(self, func, *args, **kwargs):
        # Compatibility with the boot POST. Admission is now nonblocking for all callers.
        return await self.run(func, *args, **kwargs)

    def close(self):
        self._pool.shutdown(wait=False)
