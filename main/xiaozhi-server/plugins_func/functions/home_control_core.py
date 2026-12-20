"""ai-robot: Home Assistant voice control, the pure part (no xiaozhi or HTTP imports).

The household's allowlist lives in households.yaml:

  households:
    home:
      home_assistant:
        url: http://homeassistant:8123      # from the add-on; http://<ip>:8123 elsewhere
        # token: key HA_TOKEN_<HOUSEHOLD> or HA_TOKEN in plugins.home_control.tokens_file,
        # or name the key explicitly:  token_env: HA_TOKEN_HOME
        devices:
          - {name: nappali lámpa, entity: light.nappali, area: nappali, aliases: [nagy lámpa]}
          - {name: fűtés, entity: climate.panel, area: nappali, min: 15, max: 26}
          - {name: nappali hőmérséklet, entity: sensor.panel_temperature, area: nappali}

Only the listed entities are reachable, and only in the domains of ALLOWED_DOMAINS (locks, alarms, covers
and everything else are refused in code, whatever the file says). Replies are ready Hungarian sentences
with the numbers in words, spoken without a second LLM round.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Mapping

ALLOWED_DOMAINS = ("light", "climate", "sensor")
ACTIONS = ("status", "turn_on", "turn_off", "set_brightness", "set_temperature")
DOMAIN_ACTIONS = {
    "light": {"status", "turn_on", "turn_off", "set_brightness"},
    "climate": {"status", "turn_on", "turn_off", "set_temperature"},
    "sensor": {"status"},
}
_ENTITY_RE = re.compile(r"(light|climate|sensor)\.[a-z0-9_]+")
TEMP_MIN, TEMP_MAX = 10.0, 30.0

UNAVAILABLE = "Az okosotthon most nem érhető el, próbáld újra kicsit később."
NOT_CONFIGURED = "Ebben az otthonban nincs beállítva okosotthon-vezérlés."


# ---------------------------------------------------------------- config
@dataclass(frozen=True)
class Device:
    name: str
    entity: str
    area: str = ""
    aliases: tuple = ()
    min: float = TEMP_MIN
    max: float = TEMP_MAX

    @property
    def domain(self) -> str:
        return self.entity.split(".", 1)[0]


@dataclass
class HomeConfig:
    url: str
    token_env: str = ""
    devices: list = field(default_factory=list)


def _num(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_config(household: Mapping | None) -> HomeConfig | None:
    """The household's HA config with only valid, allowed devices; None if there is nothing usable."""
    raw = (household or {}).get("home_assistant")
    if not isinstance(raw, Mapping) or not raw.get("url"):
        return None
    devices, seen = [], set()
    for item in raw.get("devices") or []:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        entity = str(item.get("entity") or "").strip().lower()
        if not name or not _ENTITY_RE.fullmatch(entity) or fold(name) in seen:
            continue
        seen.add(fold(name))
        aliases = tuple(str(a).strip() for a in (item.get("aliases") or []) if str(a).strip())
        lo = max(TEMP_MIN, _num(item.get("min"), TEMP_MIN))
        hi = min(TEMP_MAX, _num(item.get("max"), TEMP_MAX))
        if lo > hi:
            lo, hi = TEMP_MIN, TEMP_MAX
        devices.append(Device(name, entity, str(item.get("area") or "").strip(), aliases, lo, hi))
    if not devices:
        return None
    return HomeConfig(str(raw["url"]).rstrip("/"), str(raw.get("token_env") or ""), devices)


def resolve_token(tokens: Mapping[str, str], household_name: str, cfg: HomeConfig) -> str | None:
    if cfg.token_env:
        # An explicit binding must never fall back to another home's token.
        return tokens.get(cfg.token_env)
    if household_name:
        suffix = "".join(c if c.isalnum() else "_" for c in household_name.upper())
        token = tokens.get("HA_TOKEN_" + suffix)
        if token:
            return token
    return tokens.get("HA_TOKEN")


def fold(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def find_device(cfg: HomeConfig, spoken: str) -> Device | None:
    key = fold(spoken)
    if not key:
        return None
    for dev in cfg.devices:
        if key == fold(dev.name) or key in (fold(a) for a in dev.aliases):
            return dev
    # "a nappali lámpa" / "lámpa a nappaliban": unique word-subset match on name + area
    words = set(key.split()) - {"a", "az"}
    hits = [d for d in cfg.devices
            if words and words <= set(fold(f"{d.name} {d.area} {' '.join(d.aliases)}").split())]
    return hits[0] if len(hits) == 1 else None


_VOWELS = "aáeéiíoóöőuúüű"
_FRONT = set("eéiíöőüű")


def accusative(name: str) -> str:
    """Hungarian accusative of a device name's last word: 'álló lámpa' -> 'álló lámpát'."""
    head, _, word = name.rpartition(" ")
    low = word.lower()
    if not low:
        return name
    if low[-1] == "a":
        word = word[:-1] + "át"
    elif low[-1] == "e":
        word = word[:-1] + "ét"
    elif low[-1] in _VOWELS or low.endswith(("s", "z", "n", "ny", "l", "ly", "r", "j")):
        word += "t"
    else:
        vowels = [c for c in low if c in _VOWELS]
        last = vowels[-1] if vowels else "a"
        word += ("öt" if last in "öőüű" else "et") if last in _FRONT else "ot"
    return f"{head} {word}" if head else word


def spoken_examples(cfg: HomeConfig) -> list:
    """Quoted Hungarian commands for the schema: the ASR phrase list picks them up (extract_tool_phrases), so
    the short verb prefixes (le/fel/ki/be) are recognized inside a whole phrase, both directions equally."""
    out = []
    for d in cfg.devices:
        if d.domain == "light":
            obj = f"{art(d.name)} {accusative(d.name)}"
            out += [f"kapcsold fel {obj}", f"kapcsold le {obj}", f"kapcsold ki {obj}"]
        elif d.domain == "climate":
            out += [f"állítsd {art(d.name)} {accusative(d.name)}", f"kapcsold ki {art(d.name)} {accusative(d.name)}"]
    # no bare "kapcsold be": Azure already hears "le" as "be"; boosting it made that worse (live test 2026-12-20)
    out += ["kapcsold le", "kapcsold fel", "kapcsold ki", "hány fok van"]
    seen, uniq = set(), []
    for phrase in out:
        if phrase not in seen and len(phrase.split()) <= 5:
            seen.add(phrase)
            uniq.append(phrase)
    return uniq


def describe(cfg: HomeConfig) -> dict:
    """OpenAI tool schema for this household (device names as an enum)."""
    lines = []
    for d in cfg.devices:
        extra = [x for x in ([d.area] if d.area else []) + list(d.aliases)]
        kind = {"light": "lámpa", "climate": "termosztát/fűtés", "sensor": "szenzor"}[d.domain]
        lines.append(f"{d.name} ({kind}{', ' + ', '.join(extra) if extra else ''})")
    return {
        "type": "function",
        "function": {
            "name": "home_control",
            "description": (
                "Control or read this home's smart devices (Home Assistant): switch a light on/off, "
                "set its brightness, set the thermostat, read a temperature or a device's state. "
                "The tool itself speaks a short Hungarian confirmation: do not say anything before or "
                "after calling it. Only these devices exist: " + "; ".join(lines) + "."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "device": {"type": "string", "enum": [d.name for d in cfg.devices],
                               "description": "Which device."},
                    "action": {"type": "string", "enum": list(ACTIONS),
                               "description": "status = read state/temperature. Spoken e.g. "
                               + ", ".join(f"„{p}”" for p in spoken_examples(cfg)) + "."},
                    "value": {"type": "number",
                              "description": "set_brightness: percent 1-100; set_temperature: °C."},
                },
                "required": ["device", "action"],
            },
        },
    }


# ---------------------------------------------------------------- planning
@dataclass(frozen=True)
class Plan:
    """What to do in Home Assistant: a service call, or a state read (service None)."""
    device: Device
    action: str
    service: str | None = None
    data: dict = field(default_factory=dict)
    value: float | None = None


def plan(cfg: HomeConfig, device: str, action: str, value=None) -> Plan | str:
    """A Plan, or a Hungarian sentence to speak when the request is not allowed / not understood."""
    dev = find_device(cfg, device)
    if dev is None:
        return "Ilyen eszközt nem találok az otthoni listában."
    if dev.domain not in ALLOWED_DOMAINS:  # parse_config already filters; keep the guard local too
        return "Ezt az eszközt nem vezérelhetem."
    action = (action or "").strip()
    if action not in DOMAIN_ACTIONS[dev.domain]:
        return f"{cap(art(dev.name))} {dev.name} ezt nem tudja."
    base = {"entity_id": dev.entity}
    if action == "status":
        return Plan(dev, action)
    if action in ("turn_on", "turn_off"):
        return Plan(dev, action, f"{dev.domain}.{action}", base)
    if action == "set_brightness":
        pct = _num(value, None)
        if pct is None:
            return "Hány százalékra állítsam?"
        pct = round(pct)
        if pct <= 0:
            return Plan(dev, "turn_off", "light.turn_off", base)
        pct = min(100, pct)
        return Plan(dev, action, "light.turn_on", {**base, "brightness_pct": pct}, pct)
    # set_temperature
    temp = _num(value, None)
    if temp is None:
        return "Hány fokra állítsam?"
    temp = round(temp * 2) / 2
    if not dev.min <= temp <= dev.max:
        return (f"{cap(art(dev.name))} {dev.name} csak {say_number(dev.min)} és "
                f"{say_number(dev.max)} fok között állítható.")
    return Plan(dev, action, "climate.set_temperature", {**base, "temperature": temp}, temp)


# ---------------------------------------------------------------- speech
def art(word: str) -> str:
    """Hungarian definite article for a word (by its first letter)."""
    w = str(word).lstrip()
    return "az" if w[:1].lower() in "aáeéiíoóöőuúüű" else "a"


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


_ONES = ["nulla", "egy", "két", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc"]
_TENS = {1: ("tíz", "tizen"), 2: ("húsz", "huszon"), 3: ("harminc",) * 2, 4: ("negyven",) * 2,
         5: ("ötven",) * 2, 6: ("hatvan",) * 2, 7: ("hetven",) * 2, 8: ("nyolcvan",) * 2,
         9: ("kilencven",) * 2}


def _int_words(n: int) -> str:
    if n < 10:
        return _ONES[n]
    if n < 100:
        t, o = divmod(n, 10)
        whole, prefix = _TENS[t]
        return whole if o == 0 else prefix + _ONES[o]
    if n < 1000:
        h, rest = divmod(n, 100)
        head = "száz" if h == 1 else _ONES[h] + "száz"
        return head if rest == 0 else head + _int_words(rest)
    return str(n)


def say_number(value) -> str:
    """Attributive Hungarian number words: 22 -> 'huszonkét', 20.8 -> 'húsz egész nyolc tized'."""
    x = round(float(value), 1)
    sign = "mínusz " if x < 0 else ""
    x = abs(x)
    whole, tenth = int(x), int(round((x - int(x)) * 10))
    if tenth == 10:
        whole, tenth = whole + 1, 0
    if tenth == 0:
        return sign + _int_words(whole)
    if tenth == 5:
        return sign + _int_words(whole) + " és fél"
    return f"{sign}{_int_words(whole)} egész {_ONES[tenth]} tized"


def _float(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


_ACTION = {"heating": "most fűt", "cooling": "most hűt", "idle": "most nem fűt", "drying": "most szárít"}


def confirm(p: Plan) -> str:
    """Sentence after a successful service call."""
    name = p.device.name
    the = cap(art(name))
    if p.action == "turn_on":
        return f"{the} {name} bekapcsolva." if p.device.domain == "climate" else f"{the} {name} felkapcsolva."
    if p.action == "turn_off":
        return f"{the} {name} kikapcsolva." if p.device.domain == "climate" else f"{the} {name} lekapcsolva."
    if p.action == "set_brightness":
        return f"{the} {name} {say_number(p.value)} százalékra állítva."
    return f"{the} {name} {say_number(p.value)} fokra állítva."


def already(p: Plan, state: Mapping) -> str | None:
    """A question back when a switch request matches the current state (often "le" misheard as "be"/"fel").
    None = go ahead with the service call."""
    if p.action not in ("turn_on", "turn_off") or not isinstance(state, Mapping):
        return None
    value = str(state.get("state", ""))
    if value in ("unavailable", "unknown", ""):
        return None
    is_on = value != "off"
    if (p.action == "turn_on") != is_on:
        return None
    the, name = cap(art(p.device.name)), p.device.name
    if p.device.domain == "light":
        return f"{the} {name} már ég. Lekapcsoljam?" if is_on else f"{the} {name} már nem ég. Felkapcsoljam?"
    return (f"{the} {name} már be van kapcsolva. Kikapcsoljam?" if is_on
            else f"{the} {name} már ki van kapcsolva. Bekapcsoljam?")


def status_text(dev: Device, state: Mapping) -> str:
    """Sentence from a /api/states/<entity> response."""
    name, the = dev.name, cap(art(dev.name))
    value = str(state.get("state", ""))
    attrs = state.get("attributes") or {}
    if value in ("unavailable", "unknown", ""):
        return f"{the} {name} most nem elérhető."
    if dev.domain == "light":
        if value != "on":
            return f"{the} {name} nem ég."
        b = _float(attrs.get("brightness"))
        if b is not None and b > 0:
            return f"{the} {name} ég, {say_number(max(1, round(b * 100 / 255)))} százalékon."
        return f"{the} {name} ég."
    if dev.domain == "climate":
        cur, target = _float(attrs.get("current_temperature")), _float(attrs.get("temperature"))
        out = f"Bent {say_number(cur)} fok van. " if cur is not None else ""
        if value == "off":
            return out + f"{the} {name} ki van kapcsolva."
        tail = f" {say_number(target)} fokra van állítva" if target is not None else " be van kapcsolva"
        action = _ACTION.get(str(attrs.get("hvac_action") or ""))
        return out + f"{the} {name}{tail}" + (f", és {action}" if action else "") + "."
    # sensor
    num = _float(value)
    unit = str(attrs.get("unit_of_measurement") or "")
    if num is None:
        return f"{the} {name} értéke: {value}."
    unit_words = {"°C": "fok", "%": "százalék", "°F": "Fahrenheit-fok", "hPa": "hektopascal",
                  "lx": "lux", "ppm": "ppm"}.get(unit, unit)
    return f"{the} {name} {say_number(num)}{' ' + unit_words if unit_words else ''}."
