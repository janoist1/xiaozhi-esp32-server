"""Learn Hungarian Azure phrase hints from corrections, confirmations and retries.

In the ASR provider (speech_to_text / handle_voice_stop, before appending the
user message to conn.dialogue, not in connection.chat), after the correction table:
    phrase_learning.record_turn(conn.device_id, text, raw_text=raw,
                                bot_reply=phrase_learning.last_bot_reply(conn))
Before each recognition merge learned_phrases(conn.device_id, limit=N) into
PhraseListGrammar after higher-priority sources. Use record_correction for known
pairs, learned_entries for inspection, and add_phrase / forget for manual edits.

PHRASE_LEARNING_FILE defaults to data/learned_phrases.json relative to the
server cwd (persistent via the data/ symlink to /config on the Pi). Only
phrase statistics persist. Recent turns stay on their socket when attached to a robot.
"""
import copy
import difflib
import functools
import json
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path

TAG = __name__
try:
    from config.logger import setup_logging

    logger = setup_logging()
except ImportError:
    import logging

    logger = logging.getLogger(TAG)


def _log(level, msg):
    try:
        log = logger.bind(tag=TAG) if hasattr(logger, "bind") else logger
        getattr(log, level)(msg)
    except Exception:
        pass  # Logging must not interrupt recognition either.


_lock = threading.Lock()
_weights = {"manual": 5.0, "explicit": 3.0, "confirm": 2.5,
            "redo": 2.0, "repeat": 1.0, "table": 1.0}
_words = re.compile(r"\w+(?:-\w+)*").findall
_fillers = set("a az egy talán esetleg inkább hát".split())
_stop = set(("a az egy és is de hogy nem igen meg el fel le ki be ide oda ez az azt ezt "
             "mit mi én te ő ti ők van volt lesz nincs már még csak ha mert vagy sem se "
             "jó ja aha persze arra erre úgy így kérlek légyszi most").split())


def _guard(fallback=None):
    """Serialize public operations and isolate failures from the voice path."""
    def decorate(func):
        @functools.wraps(func)
        def guarded(*args, **kwargs):
            try:
                with _lock:
                    return func(*args, **kwargs)
            except Exception as exc:
                _log("warning", f"{func.__name__}: {exc}")
                return fallback() if fallback else None
        return guarded
    return decorate


def _device(device_id):
    return (device_id or "").strip().lower().replace("-", ":")


def _content(text):
    if not isinstance(text, str):
        return ""
    if text.lstrip().startswith("{"):
        try:
            value = json.loads(text).get("content")
            return value if isinstance(value, str) else ""
        except ValueError:
            pass
    return text


def _norm(text):
    return " ".join(_words(text)).lower()


def _trim(words):
    i = 0
    while i < len(words) and words[i].lower() in _fillers:
        i += 1
    return words[i:]


def _phrase(text):
    words = _trim(_words(text))
    phrase = " ".join(words)
    if (1 <= len(words) <= 4 and 3 <= len(phrase) <= 40
            and not all(w.replace("-", "").isdigit() for w in words)
            and not all(w.lower() in _stop for w in words)):
        return phrase
    return ""


def _ratio(a, b):
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _soundalike(a, b):
    a, b = _norm(a), _norm(b)
    suffix = 0
    for x, y in zip(reversed(a), reversed(b)):
        if x != y:
            break
        suffix += 1
    if suffix >= 2:
        a, b = a[:-suffix], b[:-suffix]
    return _ratio(a, b)


def _best_ngram(phrase, text):
    words = _words(text)
    size = len(_words(phrase))
    best = ("", 0.0)
    for n in (size, size - 1, size + 1):
        if n < 1:
            continue
        for i in range(len(words) - n + 1):
            candidate = " ".join(words[i:i + n])
            score = _ratio(phrase, candidate)
            if not best[0] or score > best[1]:
                best = candidate, score
                if score == 1:
                    return best
    return best


def _timestamp(now):
    value = time.time() if now is None else float(now)
    if not math.isfinite(value):
        raise ValueError("Invalid timestamp")
    return value


class _Store:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv("PHRASE_LEARNING_FILE") or "data/learned_phrases.json")
        self.max_entries = 150
        self.half_life = 30 * 86400
        self.stamp = None
        self.phrases = {}
        self.blocked = set()

    def _stamp(self):
        try:
            stat = self.path.stat()
            return stat.st_mtime_ns, stat.st_ino, stat.st_size
        except FileNotFoundError:
            return None

    def load(self):
        stamp = self._stamp()
        if stamp == self.stamp:
            return
        phrases, blocked = {}, set()
        if stamp is not None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if (data["version"] != 1 or not isinstance(data["phrases"], dict)
                        or not isinstance(data["blocked"], list)):
                    raise ValueError("Invalid phrase store")
                blocked = {_norm(s) for s in data["blocked"]}
                for key, entry in data["phrases"].items():
                    if (not isinstance(entry["text"], str)
                            or not all(math.isfinite(entry[k]) for k in
                                       ("score", "updated", "count", "first_seen", "last_seen"))
                            or not isinstance(entry["sources"], dict)
                            or not all(isinstance(n, int) for n in entry["sources"].values())
                            or not isinstance(entry["heard"], list)
                            or not all(isinstance(s, str) for s in entry["heard"])
                            or not isinstance(entry["devices"], list)):
                        raise ValueError(f"Invalid entry: {key}")
                    entry["devices"] = [_device(d) for d in entry["devices"]]
                    phrases[_norm(key)] = entry
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                bad = self.path.with_name(self.path.name + ".bad")
                self.path.replace(bad)
                _log("warning", f"Moved invalid phrase store to {bad}: {exc}")
                phrases, blocked, stamp = {}, set(), None
        self.phrases, self.blocked, self.stamp = phrases, blocked, stamp

    def save(self):
        # A failed write must force the next reader to reload the committed file.
        self.stamp = object()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "phrases": self.phrases, "blocked": sorted(self.blocked)}
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as f:
                temp = f.name
                json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
            os.replace(temp, self.path)
            temp = None
            self.stamp = self._stamp()
        finally:
            if temp is not None:
                os.unlink(temp)

    def score(self, entry, now):
        age = now - entry["updated"]
        return entry["score"] * 0.5 ** (age / self.half_life)

    def prune(self, now):
        ranked = [(self.score(e, now), e["last_seen"], key) for key, e in self.phrases.items()]
        changed = False
        for score, _, key in sorted(ranked):
            if score >= 0.05 and len(self.phrases) <= self.max_entries:
                break
            del self.phrases[key]
            changed = True
        return changed

    def learn(self, device, candidates, now, weight=None):
        self.load()
        old_count = len(self.phrases)
        events = []
        for text, source, heard in candidates:
            phrase = _phrase(text)
            key = phrase.lower()
            if not key or key in self.blocked:
                continue
            points = _weights.get(source, 1.0) if weight is None else float(weight)
            if not math.isfinite(points) or points <= 0:
                raise ValueError("Invalid learning weight")
            variant = _norm(heard) if heard else ""
            entry = self.phrases.setdefault(key, {
                "score": 0.0, "updated": now, "count": 0, "first_seen": now,
                "sources": {}, "heard": [], "devices": [],
            })
            entry.update(text=phrase, score=self.score(entry, now) + points,
                         updated=now, count=entry["count"] + 1, last_seen=now)
            sources = entry["sources"]
            sources[source] = sources.get(source, 0) + 1
            if device and device not in entry["devices"]:
                entry["devices"].append(device)
            variants = entry["heard"]
            if variant and variant != key and all(_norm(v) != variant for v in variants):
                variants.append(heard)
                del variants[:-5]
            events.append(dict(phrase=phrase, source=source, heard=heard, weight=points))
        if events and self.prune(now):
            # A weak new candidate may have been immediately evicted.
            events = [e for e in events if e["phrase"].lower() in self.phrases]
        if events or len(self.phrases) != old_count:
            self.save()
        return events

    def ranked(self, device, limit, min_score, now):
        self.load()
        if self.prune(now):
            self.save()
        rows = []
        for key, entry in self.phrases.items():
            score = self.score(entry, now)
            if key not in self.blocked and score >= min_score:
                priority = score * (1.5 if device in entry["devices"] else 1)
                rows.append(dict(entry, score_now=score, priority=priority))
        rows.sort(key=lambda e: (e["priority"], e["last_seen"]), reverse=True)
        return rows[:max(0, limit)]


_store = _Store()
_turns = {}


@functools.lru_cache(maxsize=128)
def _scoped_store(path):
    return _Store(path)


def _for(scope):
    if scope is None or scope.legacy:
        return _store
    return _scoped_store(scope.path("learned_phrases.json"))


@_guard()
def configure(path=None, max_entries=None, half_life_days=None):
    global _store
    if path is not None and Path(path) != _store.path:
        new = _Store(path)
        new.max_entries, new.half_life = _store.max_entries, _store.half_life
        _store = new
        _turns.clear()
    if max_entries is not None:
        _store.max_entries = max(0, int(max_entries))
    if half_life_days is not None:
        seconds = float(half_life_days) * 86400
        if seconds <= 0 or not math.isfinite(seconds):
            raise ValueError("Invalid half-life")
        _store.half_life = seconds


@_guard()
def reset_for_tests():
    """Simulate a new process. Reapply configure() for non-default settings."""
    global _store
    _store = _Store()
    _turns.clear()


@_guard(list)
def learned_entries(device_id=None, limit=50, min_score=0.3, now=None, *, scope=None):
    """Snapshot of stored fields plus decayed score_now and device-adjusted priority."""
    return copy.deepcopy(_for(scope).ranked(_device(device_id), limit, min_score, _timestamp(now)))


@_guard(list)
def learned_phrases(device_id=None, limit=50, min_score=0.3, now=None, *, scope=None):
    rows = _for(scope).ranked(_device(device_id), limit, min_score, _timestamp(now))
    return [row["text"] for row in rows]


@_guard()
def record_correction(device_id, heard, meant, source="table", now=None, *, scope=None):
    _for(scope).learn(_device(device_id), [(meant, source, heard)], _timestamp(now))


@_guard()
def add_phrase(phrase, weight=5.0, device_id=None, *, scope=None):
    _for(scope).learn(_device(device_id), [(phrase, "manual", None)], time.time(), weight)


@_guard()
def forget(phrase, block=True, *, scope=None):
    store = _for(scope)
    key = _phrase(phrase).lower()
    if not key:
        return
    store.load()
    changed = store.phrases.pop(key, None) is not None
    if block and key not in store.blocked:
        store.blocked.add(key)
        changed = True
    if changed:
        store.save()


@_guard()
def last_bot_reply(conn):
    for message in reversed(conn.dialogue.dialogue):
        if message.role == "assistant" and not getattr(message, "tool_calls", None):
            if isinstance(message.content, str) and message.content.strip():
                return message.content
    return None


_redo = re.compile(
    r"\b(?:nem (?:azt|ezt) (?:mondtam|kérdeztem)|nem erre gondoltam|"
    r"rosszul hallottad|nem jól hallottad|félreértettél|nem értetted)\b"
)
_clarify = re.compile(
    r"\b(?:nem értettem|nem értem|megismételnéd|mondd újra|ismételd meg|"
    r"mit mondtál|nem hallottam|nem egészen értem|mire gondolsz)\b"
)
_yes = re.compile(r"^(?:igen|aha|ja|persze|pontosan|így van|úgy van|arra|jól|hát igen)\b")
_pronouns = set("mit azt ezt valamit semmit mindent ugyanezt hogy".split())


def _deaccusative(word):
    ending = word[-2:].lower()
    if ending == "-t":
        return word[:-2]
    if ending in ("át", "ét"):
        vowel = "a" if ending == "át" else "e"
        return word[:-2] + (vowel.upper() if word[-2].isupper() else vowel)
    if len(ending) == 2 and ending[1] == "t" and ending[0] in "iíóőuúüűlrnszjy":
        return word[:-1]
    return word


def _contrast(left, right, prev, bot):
    left, right = _trim(left), _trim(right)
    if not (1 <= len(left) <= 4 and 1 <= len(right) <= 4):
        return None
    heard, meant = " ".join(left), " ".join(right)
    if (_soundalike(heard, meant) >= 0.34 and
            max(_best_ngram(heard, prev)[1], _best_ngram(heard, bot)[1]) >= 0.75):
        return [(meant, "explicit", heard)]
    return None


def _explicit(words, prev, bot):
    """Return None for no match, [] for a restatement the ASR already got right."""
    low = [w.lower() for w in words]
    if len(words) <= 12 and low[0] == "nem" and "hanem" in low:
        split = low.index("hanem")
        left = " ".join(words[:split])
        right = " ".join(words[split + 1:])
        left = re.sub(r"^nem (?:nem )?(?:azt (?:mondtam|kértem|kérdeztem) (?:hogy )?)?",
                      "", left, flags=re.I)
        right = re.sub(r"^(?:azt mondtam (?:hogy )?|hogy )", "", right, flags=re.I)
        right = re.sub(r" (?:mondtam|kértem|akartam mondani)$", "", right, flags=re.I)
        return _contrast(left.split(), right.split(), prev, bot)
    if not prev:
        return None
    if len(words) <= 6 and "nem" in low[1:]:
        split = low.index("nem", 1)
        contrast = _contrast(words[split + 1:], words[:split], prev, bot)
        if contrast:
            return contrast

    start = 0
    if low[0] in ("nem", "de"):
        start += 1
    if low[start:start + 1] == ["én"]:
        start += 1
    if low[start:start + 3] == ["azt", "mondtam", "hogy"]:
        rest = _trim(words[start + 3:])
        if not 1 <= len(rest) <= 4:
            return None
    elif low[-1] == "mondtam":
        rest = _trim(words[start:-1])
        if not 1 <= len(rest) <= 2 or any(w.lower() in _pronouns for w in rest):
            return None
        if _norm(" ".join(rest)) in _norm(prev):
            return []
        rest[-1] = _deaccusative(rest[-1])
    else:
        return None
    meant = " ".join(rest)
    if _norm(meant) in _norm(prev):
        return []
    heard, score = _best_ngram(meant, prev)
    return [(meant, "explicit", heard if score >= 0.34 else None)]


def _guess(bot):
    for segment in reversed(bot.split("?")[:-1]):
        question = re.split(r"[.!…]", segment)[-1]
        text = " ".join(_words(question))
        match = re.search(r"\b(?:arra (?:gondolsz|gondoltál) hogy|úgy érted(?: hogy)?|"
                          r"azt mondtad hogy) (.+)$", text, re.I)
        if match:
            return _phrase(match[1])
        # Ignore a lead-in like "Nem értettem, Kamillára gondolsz?"
        words = _trim(_words(re.split(r"[:,]", question)[-1]))
        if not 2 <= len(words) <= 4:
            continue
        verb = words.pop().lower()
        last = words[-1]
        if verb in ("gondolsz", "gondoltál") and last.lower().endswith(("ra", "re")):
            stem = last[:-2].rstrip("-")
            if not stem or last.lower() in ("arra", "erre", "mire"):
                continue
            words[-1] = stem[:-1] + stem[-1].translate(str.maketrans("áéÁÉ", "aeAE"))
        elif verb == "mondtad" and last.lower().endswith("t"):
            words[-1] = _deaccusative(last)
        else:
            continue
        return _phrase(" ".join(words))
    return ""


def _replacements(old, words, source, threshold=0):
    before = _words(old)
    after = [w.lower() for w in words]
    diff = difflib.SequenceMatcher(None, [w.lower() for w in before], after)
    for op, i, j, a, b in diff.get_opcodes():
        if op != "replace":
            continue
        heard = " ".join(before[i:j])
        if threshold and _soundalike(heard, " ".join(words[a:b])) < threshold:
            continue
        # Azure capitalizes this command at sentence start. It isn't a name.
        command = a == 0 and after[:2] == ["mondd", "újra"]
        if b == a + 1 and (command or not words[a][0].isupper()):
            if b < len(words):
                b += 1
            elif a:
                a -= 1
        yield " ".join(words[a:b]), source, heard


@_guard(list)
def record_turn(device_id, text, raw_text=None, bot_reply=None, now=None, *, scope=None, turns=None):
    """Record a final utterance and return the evidence learned on this turn."""
    words = _words(_content(text))
    if not words:
        return []
    device, now = _device(device_id), _timestamp(now)
    current = " ".join(words)
    normalized = current.lower()
    bot = bot_reply or ""
    turns = _turns if turns is None else turns
    prev, when, pending = turns.get(device, ("", now, None))
    age = now - when
    recent = prev if 0 <= age <= 120 else ""

    candidates = []
    raw = _content(raw_text)
    if raw and _norm(raw) != normalized:
        candidates.extend(_replacements(raw, words, "table"))

    correction = _explicit(words, recent, bot)
    if correction is not None:
        candidates.extend(correction)
    elif len(words) <= 8 and "hanem" not in normalized.split() and _redo.search(normalized):
        turns[device] = prev, when, now + 60
        return []
    else:
        if len(words) <= 4 and _yes.match(normalized):
            guess = _guess(bot)
            if guess and guess.lower() not in prev.lower():
                candidates.append((guess, "confirm", None))
        if recent and age <= 90 and recent.lower() != normalized:
            signaled = (pending is not None and now <= pending) or _clarify.search(_norm(bot))
            if _ratio(recent, current) >= (0.4 if signaled else 0.6):
                candidates.extend(_replacements(recent, words, "redo" if signaled else "repeat",
                                                0.34 if signaled else 0.5))

    turns[device] = current, now, None
    return _for(scope).learn(device, candidates, now) if candidates else []
