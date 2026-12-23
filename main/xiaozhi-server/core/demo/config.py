"""Project a small, immutable public configuration at startup."""

import logging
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
logger = logging.getLogger(__name__)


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


def _multi_azure(tts):
    engines = {name: entry or {} for name, entry in (tts.get("engines") or {}).items()
               if entry is None or isinstance(entry, dict)}
    default = tts.get("default")
    if default not in engines:
        default = next(iter(engines), None)
    # MultiTTS uses only a Piper fallback when fallback is omitted.
    fallback = tts.get("fallback") or ()
    if isinstance(fallback, str):
        fallback = (fallback,)
    for name in (default, *fallback):
        if name in engines and engines[name].get("type", name) == "azure":
            return {**engines[name], "type": "azure"}
    return None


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
        path = "demo"
        try:
            demo = config.get("demo")
            if not isinstance(demo, dict) or demo.get("enabled") is not True:
                return cls()
            enabled = True
            options = dict(demo)
            azure = options.pop("azure", None)
            gateway = options.pop("llm", None)
            path = "demo.daily"
            options["daily"] = DailyLimits(**options.get("daily", {}))
            path = "demo.turnstile"
            challenge = options["turnstile"] = Turnstile(**options.get("turnstile", {}))
            path = "demo.trusted_proxies"
            proxies = options.get("trusted_proxies", ())
            if not isinstance(proxies, (list, tuple)):
                raise ValueError
            options["trusted_proxies"] = tuple(ip_network(_required(cidr)) for cidr in proxies)
            path = "demo"
            s = _Options(**options)
            for section, prefix in ((s, "demo"), (s.daily, "demo.daily"), (challenge, "demo.turnstile")):
                for f in fields(section):
                    value = getattr(section, f.name)
                    invalid_int = f.type is int and (type(value) is not int or value <= 0)
                    invalid_bool = f.type is bool and type(value) is not bool
                    if invalid_int or invalid_bool:
                        path = f"{prefix}.{f.name}"
                        raise ValueError
            path = "demo.daily.timezone"
            ZoneInfo(s.daily.timezone)
            path = "demo.origin"
            origin = urlsplit(s.origin)
            if (not origin.hostname or origin.username is not None or not s.origin.isprintable()
                    or " " in s.origin or "\\" in s.origin
                    or s.origin != "https://" + origin.netloc or origin.port == 0):
                raise ValueError
            secret = ""
            if challenge.enabled:
                path = "demo.turnstile.site_key"
                _required(challenge.site_key)
                path = "demo.turnstile.secret_env"
                secret = _required(os.environ[challenge.secret_env])
            path = "server.auth or server.vision_test_client"
            server = config["server"]
            auth = server["auth"]
            if (auth.get("enabled") is not True or server.get("vision_test_client")
                    or not (auth.get("households_file") or auth.get("known_devices_file"))):
                raise ValueError

            path = "selected_module"
            selected = config["selected_module"]
            tts_path = path = "TTS entry selected by selected_module.TTS"
            tts = config["TTS"][selected["TTS"]]
            if tts.get("type") == "multi":
                tts_path = path = "Azure engine in the selected type: multi TTS chain"
                tts = _multi_azure(tts)
                if tts is None:
                    if azure is None or not s.voice:
                        logger.warning("Web demo unavailable: selected_module.TTS (type: multi) has no Azure engine "
                                       "in its default/fallback chain. Configure demo.azure and demo.voice.")
                        return cls(enabled=True)
                    tts = {}
            asr_endpoint = tts_endpoint = None
            if azure is None:
                path = "ASR entry selected by selected_module.ASR (requires azure or azure_stream credentials)"
                asr_key, asr_region = _speech(config["ASR"][selected["ASR"]])
                path = f"{tts_path} (requires azure or azure_stream credentials)"
                tts_key, tts_region = _speech(tts)
            else:
                path = "demo.azure"
                if set(azure) - {"api_key", "api_key_env", "region", "region_env",
                                 "asr_endpoint", "asr_endpoint_env", "tts_endpoint", "tts_endpoint_env"}:
                    raise ValueError
                path = "demo.azure.api_key or demo.azure.api_key_env"
                asr_key = tts_key = _setting(azure, "api_key")
                path = "demo.azure.region or demo.azure.region_env"
                asr_region = tts_region = _setting(azure, "region")
                if not re.fullmatch("[a-z0-9-]+", asr_region):
                    raise ValueError
                path = "demo.azure.asr_endpoint or demo.azure.asr_endpoint_env"
                asr_endpoint = _endpoint(azure, "asr_endpoint", "wss")
                path = "demo.azure.tts_endpoint or demo.azure.tts_endpoint_env"
                tts_endpoint = _endpoint(azure, "tts_endpoint", "https")
            path = "demo.voice" if s.voice else f"voice on the {tts_path}"
            voice = s.voice or tts.get("voice") or "hu-HU-NoemiNeural"
            if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}-[a-zA-Z0-9-]+Neural", voice):
                raise ValueError
            path = f"voices on the {tts_path}"
            if tts.get("voices"):
                from core.providers.tts.engines import voice_tuning
                tts = {**tts, **voice_tuning(tts["voices"]).get(voice, {})}
            path = f"rate or pitch on the {tts_path}"
            rate, pitch = int(tts.get("rate") or 0), int(tts.get("pitch") or 0)
            if not (-50 <= rate <= 100 and -50 <= pitch <= 50):
                raise ValueError
            path = f"robot_fx on the {tts_path}"
            fx = tts.get("robot_fx") or {}
            robot_fx = tuple(sorted((str(k), float(v)) for k, v in fx.items()))
            path = "demo.llm or LLM entry selected by selected_module.LLM"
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
            path = "prompts/demo-hu.txt, demo.input_bytes or demo.reply_chars"
            prompt = _required((ROOT / "prompts/demo-hu.txt").read_text(encoding="utf-8"))
            if len(prompt.encode()) >= s.input_bytes or s.reply_chars < len(FALLBACK):
                raise ValueError
            options["llm"] = name
            options["voice"] = voice
            path = "demo.model_name or LLM model_name"
            options["model_name"] = _required(s.model_name or llm["model_name"])
            path = "LLM api_key or api_key_env (demo.llm or selected LLM entry)"
            return cls(**options, available=True, prompt=prompt, asr_key=asr_key,
                       asr_region=asr_region, asr_endpoint=asr_endpoint, tts_key=tts_key,
                       tts_region=tts_region, tts_endpoint=tts_endpoint,
                       base_url=url, rate=rate, pitch=pitch, robot_fx=robot_fx,
                       api_key=_setting(llm, "api_key"), challenge_secret=secret)
        except Exception:
            # A broken public profile must never prevent the other listeners starting.
            logger.warning("Web demo unavailable: invalid or missing configuration at %s.", path)
            return cls(enabled=enabled)
