"""Project a small, immutable public configuration at startup."""

import os
import re
from dataclasses import dataclass, field, fields
from ipaddress import ip_network
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

GOODBYE = "Köszönöm a beszélgetést! Szia!"
FALLBACK = "Itt csak beszélgetni tudok. Kérsz egy találós kérdést?"
ROOT = Path(__file__).resolve().parents[2]
COMPLETION_LIMIT_S = 20
PLAYBACK_LIMIT_S = 30
WAKE_BUFFER_MS = 3000


@dataclass(frozen=True)
class DailyLimits:
    timezone: str = "Europe/Budapest"
    stt_seconds: int = 900
    tts_chars: int = 16000
    llm_tokens: int = 1500000
    llm_turns: int = 120


@dataclass(frozen=True)
class Turnstile:
    enabled: bool = False
    site_key: str = None
    secret_env: str = "DEMO_TURNSTILE_SECRET"


def _required(value):
    if not isinstance(value, str) or not value.strip() or value.startswith("<"):
        raise ValueError
    return value.strip()


def _setting(entry, name):
    env = name + "_env"
    if env in entry:
        if name in entry:
            raise ValueError
        return _required(os.environ[_required(entry[env])])
    return _required(entry[name])


def _endpoint(entry, name, scheme):
    if name not in entry and name + "_env" not in entry:
        return None
    url = _setting(entry, name)
    parsed = urlsplit(url)
    if (parsed.scheme != scheme or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.port == 0):
        raise ValueError
    return url


def _speech(entry):
    if entry["type"] not in ("azure", "azure_stream"):
        raise ValueError
    key = _required(entry.get("api_key") or os.getenv("AZURE_SPEECH_KEY"))
    region = entry.get("region") or os.getenv("AZURE_SPEECH_REGION", "northeurope")
    if not re.fullmatch("[a-z0-9-]+", region):
        raise ValueError
    return key, region


@dataclass(frozen=True)
class _Options:
    enabled: bool = False
    origin: str = "https://mikrobi.istvan.io"
    max_sessions: int = 3
    ticket_s: int = 10
    hello_s: int = 2
    max_pending_hellos: int = 6
    max_pending_hellos_per_ip: int = 3
    max_mints: int = 6
    body_timeout_s: int = 3
    session_s: int = 240
    idle_s: int = 45
    listen_idle_s: int = 10
    goodbye_grace_s: int = 5
    utterance_s: int = 15
    max_turns: int = 12
    auto_vad: bool = True
    mint_per_ip: int = 20
    mint_window_s: int = 600
    trusted_proxies: tuple = ()
    turnstile: Turnstile = Turnstile()
    input_bytes: int = 9216
    output_tokens: int = 220
    reply_chars: int = 360
    daily: DailyLimits = DailyLimits()
    llm: str = None
    model_name: str = None
    voice: str = None


@dataclass(frozen=True)
class DemoSettings(_Options):
    available: bool = False
    prompt: str = ""
    asr_key: str = field(default="", repr=False)
    asr_region: str = ""
    asr_endpoint: str = field(default=None, repr=False)
    tts_key: str = field(default="", repr=False)
    tts_region: str = ""
    tts_endpoint: str = field(default=None, repr=False)
    base_url: str = field(default="", repr=False)
    rate: int = 0
    pitch: int = 0
    robot_fx: tuple = ()
    api_key: str = field(default="", repr=False)
    challenge_secret: str = field(default="", repr=False)

    @classmethod
    def from_config(cls, config):
        enabled = False
        try:
            demo = config.get("demo")
            if not isinstance(demo, dict) or demo.get("enabled") is not True:
                return cls()
            enabled = True
            options = dict(demo)
            azure = options.pop("azure", None)
            gateway = options.pop("llm", None)
            options["daily"] = DailyLimits(**options.get("daily", {}))
            challenge = options["turnstile"] = Turnstile(**options.get("turnstile", {}))
            proxies = options.get("trusted_proxies", ())
            if not isinstance(proxies, (list, tuple)):
                raise ValueError
            options["trusted_proxies"] = tuple(ip_network(_required(cidr)) for cidr in proxies)
            s = _Options(**options)
            for section in (s, s.daily, challenge):
                for f in fields(section):
                    value = getattr(section, f.name)
                    if f.type is int and (type(value) is not int or value <= 0):
                        raise ValueError
                    if f.type is bool and type(value) is not bool:
                        raise ValueError
            ZoneInfo(s.daily.timezone)
            origin = urlsplit(s.origin)
            if (not origin.hostname or origin.username is not None or not s.origin.isprintable()
                    or " " in s.origin or "\\" in s.origin
                    or s.origin != "https://" + origin.netloc or origin.port == 0):
                raise ValueError
            secret = ""
            if challenge.enabled:
                _required(challenge.site_key)
                secret = _required(os.environ[challenge.secret_env])
            server = config["server"]
            auth = server["auth"]
            if (auth.get("enabled") is not True or server.get("vision_test_client")
                    or not (auth.get("households_file") or auth.get("known_devices_file"))):
                raise ValueError

            selected = config["selected_module"]
            asr_endpoint = tts_endpoint = None
            if azure is None:
                asr_key, asr_region = _speech(config["ASR"][selected["ASR"]])
                tts_key, tts_region = _speech(config["TTS"][selected["TTS"]])
            else:
                if set(azure) - {"api_key", "api_key_env", "region", "region_env",
                                 "asr_endpoint", "asr_endpoint_env", "tts_endpoint", "tts_endpoint_env"}:
                    raise ValueError
                asr_key = tts_key = _setting(azure, "api_key")
                asr_region = tts_region = _setting(azure, "region")
                if not re.fullmatch("[a-z0-9-]+", asr_region):
                    raise ValueError
                asr_endpoint = _endpoint(azure, "asr_endpoint", "wss")
                tts_endpoint = _endpoint(azure, "tts_endpoint", "https")
            # Mikrobi's public voice: the selected TTS entry's voice, prosody and timbre effect.
            # Never `private_voice` (a household override).
            tts = config["TTS"][selected["TTS"]]
            voice = s.voice or tts.get("voice") or "hu-HU-NoemiNeural"
            if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}-[a-zA-Z0-9-]+Neural", voice):
                raise ValueError
            rate, pitch = int(tts.get("rate") or 0), int(tts.get("pitch") or 0)
            if not (-50 <= rate <= 100 and -50 <= pitch <= 50):
                raise ValueError
            fx = tts.get("robot_fx") or {}
            robot_fx = tuple(sorted((str(k), float(v)) for k, v in fx.items()))
            if isinstance(gateway, dict):
                if set(gateway) - {"type", "base_url", "base_url_env", "api_key", "api_key_env", "model_name"}:
                    raise ValueError
                name = None
                llm = {"type": "openai", **gateway}
            else:
                name = selected["LLM"] if gateway is None else _required(gateway)
                llm = config["LLM"][name]
            url = _setting(llm, "base_url").rstrip("/")
            root = urlsplit(url)
            if (llm["type"] != "openai" or root.scheme not in ("http", "https")
                    or not root.hostname or root.username is not None or root.query
                    or root.fragment or root.port == 0):
                raise ValueError
            prompt = _required((ROOT / "prompts/demo-hu.txt").read_text(encoding="utf-8"))
            if len(prompt.encode()) >= s.input_bytes or s.reply_chars < len(FALLBACK):
                raise ValueError
            options["llm"] = name
            options["voice"] = voice
            options["model_name"] = _required(s.model_name or llm["model_name"])
            return cls(**options, available=True, prompt=prompt, asr_key=asr_key,
                       asr_region=asr_region, asr_endpoint=asr_endpoint, tts_key=tts_key,
                       tts_region=tts_region, tts_endpoint=tts_endpoint,
                       base_url=url, rate=rate, pitch=pitch, robot_fx=robot_fx,
                       api_key=_setting(llm, "api_key"), challenge_secret=secret)
        except Exception:
            # A broken public profile must never prevent the other listeners starting.
            return cls(enabled=enabled)
