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


async def talk(index, ws, sid, pcm, ms):
    import opuslib_next as opus

    encoder = opus.Encoder(16000, 1, opus.APPLICATION_AUDIO)
    decoder = opus.Decoder(24000, 1)
    await send(ws, "listen", state="start", mode="manual", session_id=sid)
    size = 32 * ms
    for pos in range(0, len(pcm), size):
        await ws.send(encoder.encode(pcm[pos:pos + size].ljust(size, b"\0"), size // 2))
        await asyncio.sleep(ms / 1000)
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
    from websockets.asyncio.client import connect

    pcm = read_wav(args.wav)
    count = args.sessions
    check(count > 0, "Expected at least one session")
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                     timeout=aiohttp.ClientTimeout(total=10)) as client:
        tickets = await asyncio.gather(*(mint(client, args) for _ in range(count)))
        for key in ("device_id", "client_id"):
            check(len({ticket[key] for ticket in tickets}) == count, "Duplicate minted identity")
        for ticket in tickets:
            check(len(pcm) / 32000 + args.frame_ms / 1000 < ticket["limits"]["utterance_s"],
                  "Use a clip shorter than the utterance limit")
        async with AsyncExitStack() as stack:
            async def open_socket(ticket):
                url = ticket["websocket"]["url"]
                if args.ws_base:
                    url = args.ws_base + "/xiaozhi/v1/?demo=1"
                ws = await stack.enter_async_context(connect(url, origin=args.origin, open_timeout=8))
                sid = await asyncio.wait_for(handshake(ws, ticket, args.frame_ms), 6)
                return ws, sid

            sessions = await asyncio.gather(*(open_socket(ticket) for ticket in tickets))
            check(len({sid for _, sid in sessions}) == count, "Duplicate session")
            if count == args.cap:
                await mint(client, args, full=True)
                print("Capacity check passed")
            # Allow for STT, a late first sentence, 30 seconds of playback and network overhead.
            replies = await asyncio.wait_for(asyncio.gather(*(
                talk(i, ws, sid, pcm, args.frame_ms) for i, (ws, sid) in enumerate(sessions, 1)
            )), len(pcm) / 32000 + 60)
            first = sessions[0][0]
            await send(first, "mcp", payload={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                             "params": {"name": "home_control", "arguments": {}}})
            await asyncio.wait_for(first.wait_closed(), 5)
            check(first.close_code == 4403, "Forged call was not denied with 4403")
            check(all(ws.close_code is None for ws, _ in sessions[1:]), "Another tab was disconnected")
    if args.save:
        write_wav(args.save, replies[0])
    print(f"Passed {count} sessions and forged-call rejection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Mint server base URL")
    parser.add_argument("wav", type=Path, help="Short synthetic 16 kHz mono signed 16-bit PCM WAV")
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
