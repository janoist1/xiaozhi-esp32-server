"""Public Hungarian speech rules. All timing and recognition state is turn-local."""

import re
import unicodedata


def _fold(text):
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))


# Port of core/utils/exit_phrases.py and core/handle/intentHandler.py.
# Match the entire request. "Elég jó" and a greeting just after wake are not goodbyes.
_FILLER = r"(?:robi|mikrobi|kérlek|légyszi|most már|akkor|na|jó|oké|köszi|kösz|köszönöm)"
_TRAILER = r"(?:robi|mikrobi|kérlek|légyszi|akkor|oké|köszi|kösz|köszönöm)"
_EXIT = re.compile(_fold(
    rf"(?:(?:figyelj robi|mondom hogy|{_FILLER}) )*"
    r"(?:ne figyelj(?: tovább| rám)?|most ne figyelj|"
    r"aludj|menj aludni|pihenj(?: le)?|menj pihenni|elég|elég lesz|"
    r"ennyi|ennyi volt|szia|viszlát|jó éjt|jó éjszakát|csá|"
    r"kapcsolj ki|kapcsold ki magad|hagyj békén|ne zavarj|"
    r"lépj(?:él)? ki(?: figyelő üzemmódból)?|befejeztük)"
    rf"(?: {_TRAILER})*"
))
_GREETING = re.compile(_fold(rf"(?:{_FILLER} )*(?:szia|csá)(?: {_TRAILER})*"))


def wants_sleep(text, has_dialogue):
    if "?" in text or "？" in text:
        return False
    words = " ".join(re.findall(r"[^\W_]+", _fold(text)))
    return bool(_EXIT.fullmatch(words) and (has_dialogue or not _GREETING.fullmatch(words)))


# Public subset of core/providers/asr/turn_end.py, with the fixed AzureStreamASR
# defaults from ai-robot/config.example.yaml. No learned phrases or shared pause history.
_NAMES = ("robi", "mikrobi", "robika", "robot")
_GREETINGS = set("szia szió helló hello hali halló hé hej figyelj figyi jó napot reggelt estét kedves te".split())
_QUICK = {
    "mondd újra", "ismételd meg", "igen", "nem", "jó", "oké", "köszönöm", "köszi",
    "hangosabban", "halkabban", "állj", "stop", "elég", "csend", "szia", "viszlát", "jó éjt",
    "mit látsz", "mikor jön a busz", "mikor jön a villamos",
}
_OPEN = set("""
    a az egy és s vagy hogy mert de ha mint hanem illetve sőt pedig majd ezért amikor ami amit amiről
    aki akit akinek ahol ahova ahonnan amelyik amíg nagyon olyan ilyen minden néhány pár sok kevés több
    legalább valamint továbbá mégis bár izé szóval tehát például na nos hát szeretnék szeretném szeretnéd
    akarok akarom akarod tudnál tudnád tudod kérnék kérném mondd mondjad mutass keress kérdezd tegyél
    rakj játszd játssz kapcsold
""".split())
QUESTION_WORDS = set("""
    mi mit mikor hol hová hova honnan hogyan miért ki kit kinek hány mennyi melyik milyen merre mire miről mivel
""".split())
_IMPERATIVES = set("""
    ismételd ismételjed nézd nézz nézzed mutasd mutass mondd mondjad csináld csinálj keresd keress
    kérdezd kérdezz hallgasd hallgass várd várj állj állítsd próbáld jegyezd értsd számold old add írd
    rajzold nyisd fogd tanuld tanítsd mentsd vedd tedd magyarázd
""".split())


def pause_ms(text):
    text = (text or "").strip()
    words = re.findall(r"\w+", text.lower())
    if not words:
        return 1200
    names = {w for w in words if len(w) >= 3 and any(n.startswith(w) for n in _NAMES)}
    if names and all(w in names or w in _GREETINGS for w in words):
        return 2000
    if text.endswith((",", "...", "…", "-", "–", "—")):
        return 1800
    if (len(words) <= 6 and text.endswith(("?", "!"))) or " ".join(words) in _QUICK:
        return 450
    last = words[-1]
    if (last in _OPEN or re.fullmatch(r"[öő]+|hm+|m{2,}", last)
            or last in QUESTION_WORDS and (len(words) == 1 or words[-2] in names)
            or last == "meg" and (len(words) == 1 or words[-2] not in _IMPERATIVES)):
        return 1800
    return 800


class TurnEnd:
    """Port of azure_stream.py:_watch, on the PCM timeline including buffered wake audio."""

    def __init__(self):
        self.elapsed = self.last_voice = self.covered = self.last_event = 0
        self.wait = pause_ms("")

    def update(self, text, covered_ms):
        self.last_event = self.elapsed
        self.covered = covered_ms
        self.wait = pause_ms(text)
        if text:
            # Azure may hear a quiet voice missed by Silero.
            self.last_voice = max(self.last_voice, min(self.elapsed, covered_ms) or self.elapsed)

    def advance(self, duration_ms, voice):
        self.elapsed += duration_ms
        if voice:
            self.last_voice = self.elapsed
        if not self.last_voice:
            return False
        silence = self.elapsed - self.last_voice
        fresh = self.covered >= self.last_voice - 150 or self.elapsed - self.last_event >= 450
        return silence >= self.wait and (fresh or silence >= 2500)
