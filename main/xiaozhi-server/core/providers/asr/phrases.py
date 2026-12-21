"""Build prioritized Azure phrase hints using only the standard library."""
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from itertools import chain, islice

from core.agent_policy import HUMOR_TOOLS

DEFAULT_PHRASE_LIMIT = 300

_ACCENT = re.compile(r"[áéíóöőúüű]", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]+")
_QUOTED = re.compile(r'''"([^"\n]+)"|[„“]([^”\n]+)”|(?<!\w)'([^'\n]+)'(?!\w)|‘([^’\n]+)’''')
_TITLE_WORD = r"[A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]+(?:[-’'][A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű]+)*"
_NAMES = re.compile(rf"(?<![\w-]){_TITLE_WORD}(?:[ \t]+{_TITLE_WORD})*(?![\w-])")
_SENTENCES = re.compile(r"[.!?…\n]+")
_LABEL = re.compile(r"[A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű\d .'’–—-]+")
_HUNGARIAN_WORDS = {
    "busz", "jaj", "kapcsold", "latod", "latsz", "meselj", "mikor", "mit",
    "mondd", "nagyon", "nekem", "szeretnek", "szia", "tudod", "villamos",
}
_GENERIC_RESULTS = {"ok", "success", "error", "failed", "none", "null", "true", "false", "unknown"}
_COMMON_CONTEXT_WORDS = {
    "beszélgetés", "egyszerűen", "köszönjük", "köszönöm", "következő", "pillanat",
    "szeretnék", "szeretném", "természetesen", "valamilyen", "válaszolj",
}


def _clean(value):
    if not isinstance(value, str):
        return ""
    return unicodedata.normalize("NFC", " ".join(value.split()))


def _fits(phrase, max_words=6):
    # placeholders from the prompt ("<valami>", "Egy ...-t látok") are not speech
    if any(ch in phrase for ch in "<>{}[]…") or "..." in phrase:
        return False
    return 2 <= len(phrase) <= 50 and len(phrase.split()) <= max_words


def build_phrases(sources, limit=DEFAULT_PHRASE_LIMIT, exclude=()):
    """Return phrases and counts of accepted phrases per source.

    Each source is (name, priority, iterable). Higher priorities win ties
    between duplicates. Sources with the same priority retain input order.
    """
    ordered = sorted(sources, key=lambda source: source[1], reverse=True)
    counts = dict.fromkeys((name for name, _, _ in ordered), 0)
    phrases = []
    # exclude: known MISHEARINGS (the correction table's "heard" side) – boosting them would make them win
    seen = {_clean(x).strip(" .,!?").casefold() for x in exclude}
    for name, _, values in ordered:
        if len(phrases) >= limit:
            break
        for value in (values,) if isinstance(values, str) else values:
            phrase = _clean(value)
            if not _fits(phrase):
                continue
            key = phrase.strip(" .,!?").casefold()
            if key in seen:
                continue
            seen.add(key)
            phrases.append(phrase)
            counts[name] += 1
            if len(phrases) >= limit:
                break
    return phrases, counts


def _looks_hungarian(text):
    return bool(_ACCENT.search(text) or _HUNGARIAN_WORDS.intersection(_WORD.findall(text.casefold())))


def _quotes(text):
    for match in _QUOTED.finditer(text):
        yield match.end(), next(value for value in match.groups() if value is not None)


def _hungarian_quotes(text):
    if isinstance(text, str):
        for _, value in _quotes(text):
            value = _clean(value).strip(" .,!?:;…")
            if _fits(value, max_words=5) and _looks_hungarian(value):
                yield value


def _proper_names(text, allow_unaccented=False):
    for sentence in _SENTENCES.split(text):
        sentence = sentence.lstrip(" \t\r\"'“”„‘’«»([{—–-")
        # A sentence start can capitalize any word.
        first_word = _WORD.match(sentence)
        start = first_word.end() if first_word else 0
        for match in _NAMES.finditer(sentence, start):
            name = match.group()
            if allow_unaccented or _ACCENT.search(name):
                yield name


@lru_cache(maxsize=128)
def extract_prompt_phrases(prompt):
    """Extract Hungarian hints and cache them by the prompt text."""
    if not isinstance(prompt, str):
        return ()
    prompt = unicodedata.normalize("NFC", prompt)
    return tuple(chain(_hungarian_quotes(prompt), _proper_names(prompt)))


def _schema_phrases(schema):
    if not isinstance(schema, Mapping):
        return
    yield from _hungarian_quotes(schema.get("description"))
    values = schema.get("enum")
    if isinstance(values, (list, tuple)):
        yield from (value for value in values if isinstance(value, str))
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        for property_schema in properties.values():
            yield from _schema_phrases(property_schema)
    yield from _schema_phrases(schema.get("items"))


def extract_tool_phrases(functions):
    """Read quoted descriptions and enums from OpenAI-style tool definitions."""
    for entry in functions or ():
        if not isinstance(entry, Mapping):
            continue
        function = entry.get("function", entry)
        # A transcript has not yet opted into any per-turn humor tools.
        if isinstance(function, Mapping) and function.get("name") not in HUMOR_TOOLS:
            yield from _hungarian_quotes(function.get("description"))
            yield from _schema_phrases(function.get("parameters"))


def _json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _json_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _json_strings(item)


def _tool_labels(content):
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (ValueError, RecursionError):
            for end, value in _quotes(content):
                # Plain text results can contain inline key/value pairs.
                if not content[end:].lstrip().startswith(":"):
                    yield value
            return
    yield from _json_strings(content)


def _recent_content(messages, roles):
    for message in reversed(tuple(messages)):
        if getattr(message, "role", None) in roles and not getattr(message, "is_temporary", False):
            content = getattr(message, "content", None)
            if content:
                yield content


def extract_tool_results(messages):
    """Read short names, titles and route labels from tool results."""
    for content in _recent_content(messages, {"tool"}):
        for value in _tool_labels(content):
            label = _clean(value)
            if (_fits(label) and label.casefold() not in _GENERIC_RESULTS
                    and _LABEL.fullmatch(label) and _WORD.search(label)):
                yield label


def extract_context_phrases(messages):
    """Prefer names, then long accented words used once in the last six messages."""
    recent = list(islice(
        (unicodedata.normalize("NFC", content) for content in _recent_content(messages, {"user", "assistant"})
         if isinstance(content, str) and content.strip()),
        6,
    ))
    names = (name for text in recent for name in _proper_names(text, _looks_hungarian(text)))
    words = [word for text in recent for word in _WORD.findall(text)]
    frequency = Counter(word.casefold() for word in words)
    rare = (word for word in words if len(word) >= 8 and _ACCENT.search(word)
            and frequency[word.casefold()] == 1 and word.casefold() not in _COMMON_CONTEXT_WORDS)
    phrases, _ = build_phrases([("context", 0, chain(names, rare))], limit=40)
    return phrases
