"""Check a deployed robot's OTA and WebSocket proof-of-possession endpoints."""

import argparse
import asyncio
import base64
import hmac
import json
import os
import re
import secrets
import stat
import ipaddress
from urllib.parse import urlsplit

import aiohttp


TIMEOUT = 10
KEY = re.compile(rb"[A-Za-z0-9_-]{43}")
CHALLENGE = re.compile(r"([0-9]{1,16})\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{22}")


class ProbeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "probe invalid arguments (see --help)\n")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def read_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError
        encoded = stream.read(46).removesuffix(b"\n").removesuffix(b"\r")
    if not KEY.fullmatch(encoded):
        raise ValueError
    key = base64.urlsafe_b64decode(encoded + b"=")
    if b64url(key) != encoded:
        raise ValueError
    return key


def proof(key, scope, device_id, client_id, timestamp, nonce):
    device_id = device_id.strip().lower().replace("-", ":")
    canonical = "\n".join(("xiaozhi-devauth-v1", scope, device_id, client_id, str(timestamp), nonce))
    signature = b64url(hmac.digest(key, canonical.encode("utf-8"), "sha256")).decode("ascii")
    return f"v1 ts={timestamp} nonce={nonce} sig={signature}"


def valid_url(url, schemes, *, base=False):
    parts = urlsplit(url)
    return (parts.scheme in schemes and parts.hostname and parts.username is None
            and not parts.fragment and (not base or (parts.path in ("", "/") and not parts.query)))


class RedirectRefused(Exception):
    pass


async def refuse_redirect(session, context, params):
    # aiohttp's WebSocket handshake shares the session's redirect handling.
    raise RedirectRefused(params.response.status)


async def probe(args, key):
    identity = {"Device-Id": args.device_id, "Client-Id": args.client_id}
    headers = {**identity, "Device-Auth-Version": "1"}
    ota_url = args.base.rstrip("/") + "/xiaozhi/ota/"
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(refuse_redirect)
    phase = "ota challenge"

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT), trace_configs=[trace]) as http:
            async with http.post(ota_url, headers=headers, json={}, allow_redirects=False) as response:
                print(f"{phase} HTTP {response.status}")
                if response.status != 401:
                    return 1
                challenge = (await response.json())["device_auth"]["challenge"]
                match = CHALLENGE.fullmatch(challenge)
                if match is None:
                    print(f"{phase} invalid response")
                    return 1

            phase = "ota retry"
            headers["Device-Auth"] = proof(key, "ota", args.device_id, args.client_id, match[1], challenge)
            async with http.post(ota_url, headers=headers, json={}, allow_redirects=False) as response:
                print(f"{phase} HTTP {response.status}")
                if response.status != 200:
                    return 1
                server_ms = (await response.json())["server_time"]["timestamp"]
                if type(server_ms) is not int or server_ms <= 0:
                    print(f"{phase} invalid server time")
                    return 1
            phase = "ws"
            timestamp = server_ms // 1000
            nonce = b64url(secrets.token_bytes(16)).decode("ascii")
            headers = {**identity, "Device-Auth": proof(key, "ws", args.device_id, args.client_id, timestamp, nonce)}
            async with http.ws_connect(args.ws_url, headers=headers) as ws:
                await ws.send_json({"type": "hello", "version": 1, "transport": "websocket", "audio_params": {
                    "format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60,
                }})
                message = await ws.receive(timeout=TIMEOUT)
                if message.type != aiohttp.WSMsgType.TEXT:
                    print("ws closed before hello")
                    return 1
                reply = json.loads(message.data)
                if not isinstance(reply, dict) or reply.get("type") != "hello":
                    print("ws unexpected hello response")
                    return 1
            print("ws ok")
            return 0
    except RedirectRefused as error:
        print(f"{phase} HTTP {error.args[0]} redirect refused")
    except aiohttp.WSServerHandshakeError as error:
        print(f"ws HTTP {error.status}")
    except asyncio.TimeoutError:
        print(f"{phase} timeout")
    except (aiohttp.ContentTypeError, KeyError, TypeError, ValueError):
        print(f"{phase} invalid response")
    except (aiohttp.ClientError, OSError):
        print(f"{phase} connection error")
    return 1


def cleartext_off_host(url):
    """True for http/ws URLs that leave the host: proofs would cross the network unencrypted."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "ws"):
        return False
    host = (parts.hostname or "").strip("[]")
    if host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def main(argv=None):
    parser = ProbeParser(description=__doc__)
    parser.add_argument("--base", required=True, help="HTTP(S) origin for OTA")
    parser.add_argument("--ws-url", required=True, help="robot WS(S) URL")
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--key-file", required=True)
    args = parser.parse_args(argv)
    try:
        if not (valid_url(args.base, ("http", "https"), base=True)
                and valid_url(args.ws_url, ("ws", "wss"))
                and all(value and value.isascii() and value.isprintable() and value == value.strip()
                        for value in (args.device_id, args.client_id))):
            raise ValueError
    except ValueError:
        parser.error("invalid URL or identity")
    if any(cleartext_off_host(url) for url in (args.base, args.ws_url)):
        parser.error("refusing cleartext http/ws to a non-loopback host; use https/wss or a loopback address")

    try:
        key = read_key(args.key_file)
    except (OSError, ValueError):
        print("probe invalid key file (expected a 0600 file with an unpadded base64url key)")
        return 1
    try:
        return asyncio.run(probe(args, key))
    except KeyboardInterrupt:
        print("probe interrupted")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
