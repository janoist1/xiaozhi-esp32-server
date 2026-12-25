"""Child process: the real robot server, cut off from the outside world.

  python isolated_server.py <sandbox> [unix time of the simulated "now"]

<sandbox> is a folder made by sandbox.py: links to this checkout plus its own `data` and `tmp`. The server code is
unchanged. Only these are replaced, before app.py is imported:

- network: any connection that is not to this machine is refused, so no real service can be reached by mistake
- voice activity and recognition: the simulated robot sends the sentence itself inside the "audio" (SPEECH + text)
- Azure speech synthesis: silence of realistic length; segmenting, emotions and playback pacing stay the real code
- the robot's device key: the connection counts as one that proved it
- the clock, when a simulated day is given (the monotonic clock is untouched)
"""
import asyncio
import os
import runpy
import sys
import time
import types

SPEECH, PAUSE = b"\x01SAY", b"\x01END"  # first bytes of a simulated microphone frame
MEANWHILE = "\n"  # between a sentence and what the child adds while the robot thinks
CHUNK_BYTES = 32000                      # the server's limit for one PCM message (1 s)
MS_PER_CHAR = 65                         # Hungarian neural voice at normal speed, about 15 characters per second
LOOPBACK = {"127.0.0.1", "::1", "localhost", None, "", "0.0.0.0", b"127.0.0.1", b"localhost"}


def speech_frames(text):
    """What the simulated robot sends for one spoken sentence: a voiced second and a silent one."""
    data = text.encode()
    voiced = SPEECH + len(data).to_bytes(4, "big") + data
    return [voiced.ljust(CHUNK_BYTES, b"\0"), PAUSE.ljust(CHUNK_BYTES, b"\0")]


def heard(pcm):
    start = pcm.find(SPEECH)
    if start < 0:
        return ""
    start += len(SPEECH) + 4
    return pcm[start:start + int.from_bytes(pcm[start - 4:start], "big")].decode()


def block_network():
    def guard(event, args):
        if event == "socket.connect":
            address = args[1]
            blocked = isinstance(address, tuple) and address[0] not in LOOPBACK
        elif event in ("socket.sendto", "socket.sendmsg"):
            address = args[1]
            blocked = isinstance(address, tuple) and address[0] not in LOOPBACK
        elif event == "socket.getaddrinfo":
            blocked = args[0] not in LOOPBACK
        else:
            return
        if blocked:
            raise PermissionError("scenario server: outside network is blocked")

    sys.addaudithook(guard)


def fake_vad():
    from core.providers.vad.base import VADProviderBase
    from core.utils import turn_timing

    class VADProvider(VADProviderBase):
        def __init__(self, config):
            pass

        def is_vad(self, conn, data):
            if data.startswith(SPEECH):
                conn.client_have_voice = True
                return True
            if data.startswith(PAUSE) and conn.client_have_voice:
                conn.client_voice_stop = True
                now = time.monotonic()
                turn_timing.mark(conn, "speech_end", now)
                turn_timing.mark(conn, "eot", now)
            return False

    return dict(VADProvider=VADProvider)


def fake_asr():
    from core.providers.asr.base import ASRProviderBase
    from core.providers.asr.dto.dto import InterfaceType

    class ASRProvider(ASRProviderBase):
        def __init__(self, config, delete_audio_file):
            super().__init__()
            self.interface_type = InterfaceType.NON_STREAM
            self.output_dir = config["output_dir"]
            self.delete_audio_file = True

        async def speech_to_text(self, opus_data, session_id, artifacts=None):
            text, _, beside = heard(b"".join(opus_data)).partition(MEANWHILE)
            if beside:  # What core/turn_repair.py does with it when the owner has switched "overhear" on.
                from core import thread_adapter

                asyncio.get_running_loop().call_later(0.5, thread_adapter.overheard, self.conn, beside)
            if os.environ.get("EARLY_START") and text:  # As azure_stream does it, but right at the end of the sentence.
                from core import early_start

                why = early_start.plain(self.conn, text)
                print(f"early start: {why or 'draft'}", flush=True)
                if not why:
                    early_start.start(self.conn, text)
            return text, None

        async def handle_voice_stop(self, conn, asr_audio_task):
            self.conn = conn
            await super().handle_voice_stop(conn, asr_audio_task)

    return dict(ASRProvider=ASRProvider)


class Silence:
    """What the synthesis service would send, without the voice."""

    def __init__(self, text, rate, speed=1, pause_ms=0):
        self.size = int((len(text) * MS_PER_CHAR / speed + pause_ms) / 1000 * rate) * 2

    def iter_content(self, chunk_size):
        for start in range(0, self.size, chunk_size):
            yield bytes(min(chunk_size, self.size - start))


def module(name, content):
    sys.modules[name] = types.ModuleType(name)
    sys.modules[name].__dict__.update(content)


def replace_services():
    module("core.providers.vad.silero", fake_vad())
    module("core.providers.asr.azure", fake_asr())
    from core.providers.tts import engines

    def synth(self, text, voice, style, rate):
        return Silence(text, rate, self.speed(style), int(style.get("pause_ms") or 0)).iter_content(4096), rate

    engines.AzureEngine._synth = synth


def prove_the_key():
    from core.websocket_server import WebSocketServer

    original = WebSocketServer._serve_robot

    async def serve(self, websocket, scope, *args):
        websocket.device_key_fingerprint = "scenario"
        if scope and getattr(self.scopes, "portal", None):
            await asyncio.to_thread(self.scopes.portal.status, scope)  # The owner has opened the admin's page: there is a family code.
        await original(self, websocket, scope, *args)

    WebSocketServer._serve_robot = serve


def listen_locally():
    """The admin listener binds every interface. Keep the sandbox on this machine."""
    from aiohttp import web

    original = web.TCPSite.__init__

    def init(self, runner, host=None, *args, **kwargs):
        original(self, runner, "127.0.0.1", *args, **kwargs)

    web.TCPSite.__init__ = init


def main(sandbox, now=None):
    if now:
        import time_machine

        time_machine.travel(float(now), tick=True).start()
    block_network()
    os.chdir(sandbox)
    # The sandbox comes first: config and data are found relative to it, never in the checkout.
    sys.path[0] = sandbox
    replace_services()
    prove_the_key()
    listen_locally()
    app = runpy.run_path(os.path.join(sandbox, "app.py"), run_name="scenario_app")

    async def no_console():
        await asyncio.Event().wait()

    app["main"].__globals__["monitor_stdin"] = no_console
    asyncio.run(app["main"]())


if __name__ == "__main__":
    main(*sys.argv[1:3])
