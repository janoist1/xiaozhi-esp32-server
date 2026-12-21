"""Exercise the speech pool with real children and an offline Speech SDK fixture."""

import asyncio
import os
import subprocess
import sys
import threading
import time
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock, patch

from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")


def fake_sdk():
    sdk = ModuleType("azure.cognitiveservices.speech")
    recognized, stopped = Mock(), Mock()
    stream = Mock()
    hung = False

    def write(frame):
        nonlocal hung
        hung = frame[0] == 1
        if frame[0] == 2:
            os._exit(1)

    def finish():
        recognized.connect.call_args.args[0](NS(result=NS(reason="speech", text="Szia!", offset=0, duration=0)))
        stopped.connect.call_args.args[0](None)

    def wait_for_start():
        if hung:
            threading.Event().wait()

    stream.write.side_effect = write
    stream.close.side_effect = finish
    sdk.audio = Mock()
    sdk.audio.PushAudioInputStream.return_value = stream
    sdk.ResultReason = NS(RecognizedSpeech="speech")
    sdk.CancellationReason = NS(EndOfStream="end")
    sdk.PropertyId = NS(Speech_SegmentationSilenceTimeoutMs="segmentation")
    sdk.SpeechConfig = Mock()
    sdk.SpeechRecognizer = Mock(return_value=Mock(recognized=recognized, session_stopped=stopped))
    sdk.SpeechRecognizer.return_value.start_continuous_recognition_async.return_value.get = wait_for_start
    return {
        "azure": ModuleType("azure"),
        "azure.cognitiveservices": ModuleType("azure.cognitiveservices"),
        "azure.cognitiveservices.speech": sdk,
        "opuslib_next": Mock(),
    }


class SpeechPool(f.Case):
    async def start_pool(self, max_sessions, *, launch_gate=None, child_gate=None):
        self.setup_service(max_sessions=max_sessions)
        with patch.dict(sys.modules, fake_sdk()):
            pool = f.providers.ProviderPool(self.settings)
        self.launches = []
        self.lifecycle = []
        self.loop_thread = threading.get_ident()
        popen = subprocess.Popen

        def launch(args, **kwargs):
            self.lifecycle.append(("spawn", threading.get_ident()))
            self.assertEqual(args[-1], "core.demo.speech_worker")
            self.assertNotIn(self.settings.asr_key, str(args))
            if launch_gate is not None and not launch_gate.wait(2):
                raise RuntimeError("The launch gate timed out")
            started = time.perf_counter()
            worker_args = [args[0], "-B", "-m", "tests.test_demo_speech"]
            if child_gate is not None:
                worker_args.append(str(child_gate))
            process = popen(worker_args, env={}, **kwargs)
            self.launches.append((process, started))
            for name in ("kill", "wait"):
                operation = getattr(process, name)

                def track(*args, operation=operation, name=name, **kwargs):
                    self.lifecycle.append((name, threading.get_ident()))
                    return operation(*args, **kwargs)

                setattr(process, name, track)
            return process

        patcher = patch.object(f.providers.subprocess, "Popen", launch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addAsyncCleanup(pool.close)
        self.assertFalse(pool.workers or self.launches)
        return pool

    async def until(self, condition):
        async def poll():
            while not condition():
                await asyncio.sleep(0.001)
        await asyncio.wait_for(poll(), 5)

    def assert_reaped_off_loop(self):
        self.assertTrue(all(process.returncode is not None for process, _ in self.launches))
        self.assertTrue({"spawn", "wait", "kill"} <= {name for name, _ in self.lifecycle})
        self.assertTrue(all(thread != self.loop_thread for _, thread in self.lifecycle))

    async def test_pool_prewarm_and_shutdown_during_spawn(self):
        gate = threading.Event()
        pool = await self.start_pool(2, launch_gate=gate)
        self.service.providers = pool
        try:
            pool()
            await self.until(lambda: len(self.lifecycle) == 2)
            self.assertEqual(len(pool.workers), 2)
            self.assertFalse(self.launches)
            self.assertTrue(all(thread != self.loop_thread for _, thread in self.lifecycle))

            closing = asyncio.create_task(self.service.shutdown())
            await asyncio.sleep(0)
            self.assertTrue(pool.closed)
        finally:
            gate.set()
        await asyncio.wait_for(closing, 5)
        self.assertEqual(len(self.launches), 2)
        self.assertFalse(pool.workers)
        self.assert_reaped_off_loop()

    async def test_spawn_to_ready_and_replacement_after_success_crash_and_timeout(self):
        pool = await self.start_pool(1)
        media = pool()
        timings = []

        async def ready(number):
            await self.until(lambda: len(self.launches) == number
                             and any(worker.ready and not worker.stopping for worker in pool.workers))
            process, started = self.launches[-1]
            timings.append((time.perf_counter() - started) * 1000)
            return process

        successful = await ready(1)
        turn = media.recognize(True)
        with self.assertRaises(f.providers.Overloaded):
            media.recognize(False)
        turn.write(b"\x03" + bytes(1919))
        for _ in range(20):
            turn.write(bytes(1920))
        await asyncio.wait_for(turn.auto_stop.wait(), 5)
        self.assertTrue(turn.heard.is_set())
        self.assertEqual(await asyncio.wait_for(turn.finish(), 5), "Szia!")
        self.assertEqual(successful.returncode, 0)
        await turn.close()

        crashed = await ready(2)
        turn = media.recognize(False)
        turn.write(b"\x02" + bytes(639))
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(turn.finish(), 5)
        self.assertEqual(crashed.returncode, 1)

        stalled = await ready(3)
        self.media.recognize = media.recognize
        ws = await self.socket()
        with patch.object(f.session, "RECOGNITION_TIMEOUT_S", 0.1):
            await self.drive(lambda sock: sock.turn(b"packet"), ws)
        self.assertEqual(ws.closed, (1011, "unavailable"))
        self.assertLess(stalled.returncode, 0)
        self.assertFalse(self.service.active or self.ledger.held)

        idle = await ready(4)
        await asyncio.to_thread(idle.kill)
        await ready(5)

        await pool.close()
        self.assertFalse(pool.workers)
        self.assert_reaped_off_loop()
        print("\nFake Speech SDK spawn-to-ready (ms): " + ", ".join(f"{ms:.1f}" for ms in timings))

    async def test_startup_timeout_reaps_and_replaces(self):
        gate = self.path.parent / "ready"
        pool = await self.start_pool(1, child_gate=gate)
        with patch.object(f.providers, "SPEECH_START_TIMEOUT_S", 0.1):
            turn = pool().recognize(False)
            turn.write(bytes(640))
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(turn.finish(), 5)
        self.assertLess(self.launches[0][0].returncode, 0)
        gate.touch()
        turn = pool.recognize(False, 0)
        turn.write(bytes(640))
        self.assertEqual(await asyncio.wait_for(turn.finish(), 5), "Szia!")
        await pool.close()
        self.assert_reaped_off_loop()


if __name__ == "__main__":
    # Called only by the child process. Give the worker its SDK without sound or network I/O.
    if len(sys.argv) > 1:
        from pathlib import Path

        gate = Path(sys.argv[1])
        while not gate.exists():
            time.sleep(0.005)
    with (patch.dict(sys.modules, fake_sdk()),
          patch.object(f.worker, "_Detector", return_value=NS(voice=lambda frame: any(frame)))):
        f.worker.main()
