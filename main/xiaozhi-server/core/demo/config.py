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
    enabled: bool = True
    origin: str = "https://mikrobi.istvan.io"
    max_sessions: int = 3
    ticket_s: int = 30
    hello_s: int = 5
    session_s: int = 240
    idle_s: int = 45
    listen_idle_s: int = 10
    goodbye_grace_s: int = 5
    utterance_s: int = 15
    max_turns: int = 12
    auto_vad: bool = True
    mint_per_ip: int = 20
    mint_window_s: int = 600
    trusted_proxy_cidrs: tuple = ()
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
    tts_key: str = field(default="", repr=False)
    tts_region: str = ""
    base_url: str = ""
    rate: int = 0
    pitch: int = 0
    robot_fx: tuple = ()
    api_key: str = field(default="", repr=False)
    challenge_secret: str = field(default="", repr=False)

    @classmethod
    def from_config(cls, config):
        try:
            options = dict(config.get("demo", {}))
            if options.get("enabled") is False:
                return cls(enabled=False)
            options["daily"] = DailyLimits(**options.get("daily", {}))
            challenge = options["turnstile"] = Turnstile(**options.get("turnstile", {}))
            options["trusted_proxy_cidrs"] = tuple(
                ip_network(cidr) for cidr in options.get("trusted_proxy_cidrs", ()))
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
            asr_key, asr_region = _speech(config["ASR"][selected["ASR"]])
            tts_key, tts_region = _speech(config["TTS"][selected["TTS"]])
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
            name = selected["LLM"] if s.llm is None else _required(s.llm)
            llm = config["LLM"][name]
            url = _required(llm["base_url"]).rstrip("/")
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
                       asr_region=asr_region, tts_key=tts_key, tts_region=tts_region,
                       base_url=url, rate=rate, pitch=pitch, robot_fx=robot_fx,
                       api_key=_required(llm["api_key"]), challenge_secret=secret)
        except Exception:
            # A broken public profile must never prevent the other listeners starting.
            return cls()
