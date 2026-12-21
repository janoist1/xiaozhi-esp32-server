"""Exercise the public demo against an isolated test server with synthetic audio."""

import argparse
import asyncio
import json
import re
import wave
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID


class CheckFailed(Exception):
    pass


def check(condition, message):
    if not condition:
        raise CheckFailed(message)


def read_wav(path):
    with wave.open(str(path), "rb") as wav:
        check((wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype())
              == (16000, 1, 2, "NONE"), "Expected 16 kHz mono signed 16-bit PCM WAV")
        pcm = wav.readframes(wav.getnframes())
        check(bool(pcm), "Empty input")
        return pcm


def write_wav(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm)


async def mint(client, args, full=False):
    async with client.post(args.base + "/xiaozhi/demo/session", headers={"Origin": args.origin},
                           json={}, allow_redirects=False) as response:
        data = await response.json()
        if full:
            check(response.status == 503 and data.get("status") == "busy" and data.get("reason") == "full",
                  "Expected busy/full at capacity")
            return
        check(response.status == 201 and data.get("status") == "ok", "Mint failed")
        check(data["websocket"]["url"] == "wss://" + urlsplit(args.origin).netloc + "/xiaozhi/v1/?demo=1",
              "Unexpected socket URL")
        return data


async def send(ws, kind, **fields):
    await ws.send(json.dumps(dict(type=kind, **fields)))


async def handshake(ws, ticket, ms):
    await send(ws, "hello", version=1, transport="websocket", features={"mcp": True, "emoji": True},
               audio_params={"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": ms},
               auth={"device_id": ticket["device_id"], "client_id": ticket["client_id"],
                     "authorization": "Bearer " + ticket["websocket"].pop("token")})
    hello = json.loads(await ws.recv())
    sid = hello["session_id"]
    check(UUID(sid).version == 4 and hello == {
        "type": "hello", "version": 1, "transport": "websocket", "session_id": sid,
        "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": ms},
    }, "Invalid server hello")
    for index, method in enumerate(("initialize", "tools/list"), 1):
        params = {"protocolVersion": "2024-11-05", "capabilities": {},
                  "clientInfo": {"name": "XiaozhiClient", "version": "1.0.0"}}
        payload = {"jsonrpc": "2.0", "id": index, "method": method}
        if index == 1:
            payload["params"] = params
        check(json.loads(await ws.recv()) == {"type": "mcp", "payload": payload}, "Invalid MCP request")
    for index, result in enumerate((
        {"protocolVersion": "2024-11-05", "capabilities": {},
         "serverInfo": {"name": "MikrobiWeb", "version": "1.0.0"}}, {"tools": []},
    ), 1):
        await send(ws, "mcp", payload={"jsonrpc": "2.0", "id": index, "result": result})
    return sid


def caption(index, speaker, text):
    # Even an unexpected credential-shaped response must stay out of terminal logs.
    safe = re.sub(r"(?i)(?:bearer\s+|d1_)[^\s]+", "[redacted]", text)
    print(f"[{index}] {speaker}  " + "".join(c for c in safe if c.isprintable()))


async def upload(ws, encoder, pcm, ms, auto):
    size = 32 * ms
    pos = 0
    while auto or pos < len(pcm):
        # Auto listens continuously, including real-time encoded silence after the clip.
        frame = pcm[pos:pos + size].ljust(size, b"\0")
        await ws.send(encoder.encode(frame, size // 2))
        pos += size
        await asyncio.sleep(ms / 1000)


async def talk(index, ws, sid, pcm, args, encoder, decoder):
    auto = args.mode == "auto"
    await send(ws, "listen", state="start", mode=args.mode, session_id=sid)
    if auto:
        sender = asyncio.create_task(upload(ws, encoder, pcm, args.frame_ms, True))
        try:
            stop = json.loads(await ws.recv())
            check(stop == {"type": "listen", "state": "stop", "session_id": sid},
                  "Expected server listen stop before recognition")
        finally:
            sender.cancel()
            try:
                await sender
            except asyncio.CancelledError:
                pass
    else:
        await upload(ws, encoder, pcm, args.frame_ms, False)
        await send(ws, "listen", state="stop", session_id=sid)

    reply = bytearray()
    heard = started = emotion = speaking = False
    while True:
        raw = await ws.recv()
        if isinstance(raw, bytes):
            check(speaking, "Audio before caption")
            packet = decoder.decode(raw, 1440)
            check(len(packet) == 2880, "Invalid 24 kHz downlink frame")
            reply.extend(packet)
            continue
        msg = json.loads(raw)
        check(msg.get("session_id") == sid, "Cross-session response")
        check("[[ALVÁS]]" not in msg.get("text", ""), "Private sleep marker reached the client")
        kind, state = msg["type"], msg.get("state")
        if kind == "stt" and not heard:
            caption(index, "Te", msg["text"])
            heard = True
        elif kind == "tts" and state == "start" and heard:
            started = True
        elif kind == "llm" and started and msg.get("emotion"):
            emotion = True
        elif kind == "tts" and state == "sentence_start" and emotion:
            caption(index, "Mikrobi", msg["text"])
            speaking = True
        elif kind == "tts" and state == "stop" and reply:
            return bytes(reply)
        else:
            raise CheckFailed("Unexpected response or empty recognition")


async def run(args):
    import aiohttp
    import opuslib_next as opus
    from websockets.asyncio.client import connect

    clips = [read_wav(path) for path in args.wav]
    expect_sleep = args.expect_sleep
    if expect_sleep is None:
        expect_sleep = args.mode == "auto" and len(clips) > 1
    count = args.sessions
    check(count > 0, "Expected at least one session")
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                     timeout=aiohttp.ClientTimeout(total=10)) as client:
        async with AsyncExitStack() as stack:
            async def open_socket(ticket):
                url = ticket["websocket"]["url"]
                if args.ws_base:
                    url = args.ws_base + "/xiaozhi/v1/?demo=1"
                ws = await stack.enter_async_context(connect(url, origin=args.origin, open_timeout=8))
                sid = await asyncio.wait_for(handshake(ws, ticket, args.frame_ms), 6)
                return ws, sid

            # A source may hold only one unclaimed ticket. Claim each before
            # minting again, then exercise all sessions concurrently.
            tickets, sessions = [], []
            for _ in range(count):
                ticket = await mint(client, args)
                limits = ticket["limits"]
                check(args.mode == "manual" or limits["auto_vad"], "Auto mode is disabled")
                check(len(clips) <= limits["max_turns"], "Too many WAVs for a single session")
                check(all(len(pcm) / 32000 + args.frame_ms / 1000 < limits["utterance_s"] for pcm in clips),
                      "Use a clip shorter than the utterance limit")
                tickets.append(ticket)
                sessions.append(await open_socket(ticket))
            for key in ("device_id", "client_id"):
                check(len({ticket[key] for ticket in tickets}) == count, "Duplicate minted identity")
            check(len({sid for _, sid in sessions}) == count, "Duplicate session")
            if count == args.cap:
                await mint(client, args, full=True)
                print("Capacity check passed")
            probe = not expect_sleep or (count > 1 and len(clips) > 1)

            async def conversation(index, ws, sid):
                encoder = opus.Encoder(16000, 1, opus.APPLICATION_AUDIO)
                decoder = opus.Decoder(24000, 1)
                first = None
                for turn, pcm in enumerate(clips, 1):
                    reply = await asyncio.wait_for(talk(index, ws, sid, pcm, args, encoder, decoder),
                                                   tickets[index - 1]["limits"]["utterance_s"] + 60)
                    if first is None:
                        first = reply
                    # Keep one tab for the denial probe. The others exercise sleep.
                    if probe and index == count and (expect_sleep or turn == len(clips)):
                        await send(ws, "mcp", payload={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                                       "params": {"name": "home_control", "arguments": {}}})
                        await asyncio.wait_for(ws.wait_closed(), 5)
                        check(ws.close_code == 4403, "Forged call was not denied with 4403")
                        return first
                if expect_sleep:
                    await asyncio.wait_for(ws.wait_closed(), 5)
                    check((ws.close_code, ws.close_reason) == (1000, "sleep"), "Expected sleep after goodbye")
                return first

            replies = await asyncio.gather(*(conversation(i, ws, sid)
                                             for i, (ws, sid) in enumerate(sessions, 1)))
            if not expect_sleep:
                check(all(ws.close_code is None for ws, _ in sessions[:-1]), "Another tab was disconnected")
    if args.save:
        write_wav(args.save, replies[0])
    print(f"Passed {count} sessions" + (", forged-call rejection" if probe else "")
          + (", sleep after goodbye" if expect_sleep else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Mint server base URL")
    parser.add_argument("wav", type=Path, nargs="+", help="One short synthetic 16 kHz mono PCM WAV per turn")
    parser.add_argument("--mode", choices=("manual", "auto"), default="manual")
    parser.add_argument("--expect-sleep", action=argparse.BooleanOptionalAction,
                        help="Expect the last WAV to end the session (default for multiple auto WAVs)")
    parser.add_argument("--origin", help="Configured HTTPS Origin (defaults to base)")
    parser.add_argument("--ws-base", help="Override socket host for isolated split-port staging")
    parser.add_argument("-n", "--sessions", type=int, default=3)
    parser.add_argument("--cap", type=int, default=3, help="Check one extra mint when sessions equals cap")
    parser.add_argument("--frame-ms", type=int, choices=(20, 40, 60), default=60)
    parser.add_argument("--save", type=Path, help="Write the first decoded answer as a 24 kHz WAV")
    args = parser.parse_args()
    args.base = args.base.rstrip("/")
    args.origin = (args.origin or args.base).rstrip("/")
    if args.ws_base:
        args.ws_base = args.ws_base.rstrip("/")
    try:
        asyncio.run(run(args))
    except CheckFailed as exc:
        parser.exit(1, f"Failed — {exc}\n")
    except Exception as exc:
        parser.exit(1, f"Failed — {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
