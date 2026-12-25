"""Clear requests that need no model: louder, the time, the battery, the last answer again, one lamp, "mit látsz", "varázsolj".

chat() asks responses() before the model. What comes back looks like the model's stream: the same tool call, or the same text. So the
history, the records and the permissions are those of any other turn, and the model knows about it afterwards. A request is a generator: it
yields a call and gets the result, or yields a text to say. When it ends without a text, the model goes on with the results in front of it.

Only whole sentences count, never a part of one, and never in an open game, a lesson or before an answer that the robot waits for.
"""

import json
import re
import uuid
from datetime import datetime
from types import SimpleNamespace

from config.logger import setup_logging
from core import kids
from core.agent_policy import isolated
from core.board import bag_show
from core.kids import state
from core.log_privacy import error_place
from core.providers.asr import turn_end
from core.utils import humor, private_speech, spoken_history, turn_record
from core.utils.hu_normalize import _MONTHS, day_words, number_words
from core.utils.stop_phrases import fold

log = setup_logging()
STATUS, VOLUME, CAMERA, MAGIC, HOME = ("self_get_device_status", "self_audio_speaker_set_volume", "self_camera_take_photo", "self_bag_magic",
                                       "home_control")
SOFTEST, LOUDEST = 10, 100
STEP, SMALL, LARGE = 20, 10, 40
LONGEST = 60  # Words. A longer answer is not said again as it was: the model makes it shorter.
FAILED = "error: the tool failed. Say so in one short sentence."

_POLITE = re.compile(r"\b(?:robi|mikrobi|kerlek|legyszi(?:ves)?|legy ?szives|szepen|na|hat|akkor|most|figyelj|hallod|szia|jo)\b")
_SMALL, _LARGE = r"(?:egy )?(?:kicsit|picit|kicsivel)", r"(?:sokkal|joval)"
_DEGREE = rf"(?:meg )?(?:(?P<small>{_SMALL}) |(?P<large>{_LARGE}) )?"
_AFTER = re.compile(rf"(?P<rest>.+?) (?:(?P<small>{_SMALL})|(?P<large>{_LARGE}))")  # "Beszélj hangosabban kicsit!"
_CAN = r"(?:tudnal|tudsz|lehetnel|lehetne|legyel|legy|legyen)"
_VOLUME = tuple(re.compile(p) for p in (
    rf"(?:nem hallom |nem hallak )?(?:beszelj |{_CAN} )?{_DEGREE}(?:(?P<up>hangosabban)|(?P<down>halkabban))(?: beszelj| beszelni| lenni)?",
    rf"{_CAN} {_DEGREE}(?:(?P<up>hangosabb)|(?P<down>halkabb))(?: a hang(?:od|ero))?",
    rf"{_DEGREE}(?:(?P<up>hangosabb)|(?P<down>halkabb)) (?:legyel|legy|lennel)",
    rf"{_DEGREE}(?:(?P<up>hangositsd?)|(?P<down>halkitsd?))(?: (?:fel|le))?(?: (?:a )?(?:hangerot?|hangod(?:at)?|magad(?:at)?))?",
    rf"(?:vedd|vegyed) {_DEGREE}(?:(?P<up>feljebb|fel)|(?P<down>lejjebb|le)) a hangerot",
    rf"a hangerot (?:vedd|vegyed) {_DEGREE}(?:(?P<up>feljebb|fel)|(?P<down>lejjebb|le))",
    r"(?:(?P<down>tul hangos)|(?P<up>tul halk)) vagy",
))
_BATTERY = re.compile(
    r"(?:mennyi|hany szazalekos?|hogy all)(?: (?:van|meg|az))* (?:az )?(?:akkud|akkumulatorod|akku|toltottseged|toltes)(?: van)?(?: (?:benned|meg|nalad))?"
    r"|(?:hany szazalekon (?:vagy|allsz)|fel vagy toltve|mennyire vagy (?:feltoltve|lemerulve|toltve)|le vagy merulve|lemerultel|merulsz|toltodsz)")
_CLOCK = re.compile(r"(?:(?:meg )?(?:tudod|tudnad) mondani (?:hogy )?|(?:mondd meg|megmondanad|tudod) (?:hogy )?)?(?:mennyi az (?:pontos )?ido|hany ora(?: van)?)")
_WEEKDAY = re.compile(r"(?:(?:ma )?milyen nap van(?: ma)?|ma milyen nap van)")
_DATE = re.compile(r"(?:ma )?(?:hanyadika(?: van)?|hanyadik[ae]? van|milyen datum van)(?: ma)?|mi a mai datum")
_AGAIN = re.compile(
    r"(?:(?:nem ertettem|nem hallottam|nem hallottam jol|bocsanat|bocs|mi|tessek) )?"
    r"(?:mond(?:d|jad|anad) (?:el )?(?:ujra|megint|meg ?egyszer)|ismeteld(?: meg)?(?: meg ?egyszer)?|megismetelned|"
    r"mit mondtal(?: az elobb)?|az elobb mit mondtal|(?:g|m)ond ujra)")  # "Gond újra" is how this microphone often hears it.
_SEES = re.compile(r"mit latsz(?: magad elott)?|mi van elotted")
_MAGIC_WHAT = re.compile(r"varazso(?:lj|ljunk|ljal|lnal)(?: (?:nekem|nekunk))?(?: valamit)?(?: a taska(?:ra|mra|nkra))?(?: valamit)?")

_PICTURES = {fold(form): word for word, form in (pair.split(":") for pair in """
pillangó:pillangót lepke:lepkét katica:katicát méhecske:méhecskét csiga:csigát hal:halat cápa:cápát delfin:delfint bálna:bálnát polip:polipot
béka:békát teknős:teknőst krokodil:krokodilt kígyó:kígyót dinó:dinót dinoszaurusz:dinoszauruszt sárkány:sárkányt unikornis:unikornist
egyszarvú:egyszarvút ló:lovat póni:pónit kutya:kutyát kiskutya:kiskutyát cica:cicát macska:macskát nyuszi:nyuszit nyúl:nyulat maci:macit
medve:medvét róka:rókát mókus:mókust süni:sünit bagoly:baglyot madár:madarat kacsa:kacsát pingvin:pingvint elefánt:elefántot zsiráf:zsiráfot
oroszlán:oroszlánt tigris:tigrist majom:majmot panda:pandát tehén:tehenet malac:malacot
szív:szívet csillag:csillagot hold:holdat nap:napot szivárvány:szivárványt felhő:felhőt virág:virágot rózsa:rózsát fa:fát karácsonyfa:karácsonyfát
hóember:hóembert hópehely:hópelyhet mikulás:mikulást ajándék:ajándékot torta:tortát fagyi:fagyit alma:almát eper:epret lufi:lufit labda:labdát
autó:autót versenyautó:versenyautót tűzoltóautó:tűzoltóautót vonat:vonatot repülő:repülőt rakéta:rakétát hajó:hajót űrhajó:űrhajót traktor:traktort
robot:robotot kastély:kastélyt vár:várat korona:koronát tündér:tündért hercegnő:hercegnőt királylány:királylányt
""".split())}
_COLOURS = {fold(word) for word in "piros kék zöld sárga lila rózsaszín narancssárga fekete fehér barna szivárványos csillogó kis kicsi nagy cuki".split()}


def _words(text):
    return " ".join(_POLITE.sub(" ", fold(text)).split())


# --- The requests --------------------------------------------------------------------------------------------------------

def _call(name, **arguments):
    return name, arguments


def _status(result):
    try:
        found = json.loads(result)
        return found if isinstance(found, dict) else {}
    except (TypeError, ValueError):
        return {}


def _number(value):
    return round(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100 else None


def _volume(conn, by):
    level = _number((_status((yield _call(STATUS))).get("audio_speaker") or {}).get("volume"))
    if level is None:
        return
    wanted = max(SOFTEST, min(LOUDEST, level + by))
    tale = getattr(conn, "story_resumes", False)  # Without a text from here the model says the rest: the tale.
    if wanted == level or (wanted > level) != (by > 0):
        if tale:
            return
        yield "Ennél hangosabb már nem tudok lenni." if by > 0 else "Ennél halkabb már nem tudok lenni."
        return
    if str((yield _call(VOLUME, volume=wanted))).strip().lower() == "true" and not tale:
        yield f"Rendben, {'hangosabb' if by > 0 else 'halkabb'} lettem."


def _battery():
    battery = _status((yield _call(STATUS))).get("battery") or {}
    level = _number(battery.get("level"))
    if level is None:
        return
    text = f"Az akkum {number_words(level, attributive=True)} százalékon áll"
    if level == 100:
        yield "Az akkum tele van."
    elif battery.get("charging") is True:
        yield f"{text}, és éppen töltődöm."
    else:
        yield f"{text}." + (" Jó lenne feltölteni." if level <= 20 else "")


def _clock(now):
    if now.minute == 0 and now.hour in (0, 12):
        yield "Éjfél van." if now.hour == 0 else "Pont dél van."
        return
    part = next(name for until, name in ((2, "Éjjel "), (5, "Hajnali "), (9, "Reggel "), (12, "Délelőtt "), (13, ""), (18, "Délután "), (24, "Este "))
                if now.hour < until)
    hour, minute = number_words(now.hour % 12 or 12, attributive=True), number_words(now.minute, attributive=True)
    text = f"{part}{hour} óra" + (f" {minute} perc" if now.minute else "") + " van."
    yield text[0].upper() + text[1:]


def _weekday(now):
    from core.utils.current_time import get_current_weekday

    yield f"Ma {get_current_weekday()} van."


def _date(now):
    yield f"Ma {_MONTHS[now.month - 1]} {day_words(now.day)} van."


def _say(text):
    yield text


def _look(question):
    yield _call(CAMERA, question=question)


def _magic(what, bag):
    yield _call(MAGIC, description=what, bag=bag)


def _switch(device, action):
    yield _call(HOME, device=device, action=action)


def _last_answer(conn):
    """What the robot said last, without a filler before it, or "": nothing yet, cut off, a tale, or too long."""
    if private_speech.private((getattr(conn, "_spoken_turn", None) or {}).get("sid")):
        return ""  # The sign-in number: here its digits are gone, and it may have expired.
    said = "" if getattr(conn, "story_active", False) else spoken_history.last_reply(conn) or ""
    kept = next((m.content for m in reversed(conn.dialogue.dialogue) if m.role == "assistant" and not getattr(m, "is_temporary", False)
                 and isinstance(m.content, str)), "")
    if kept and fold(kept) and fold(said).endswith(fold(kept)):
        said = kept
    return said if fold(said) and len(said.split()) <= LONGEST else ""


_ON, _OFF = r"(?:kapcsold|kapcsolj|gyujtsd) (?:fel|be|meg)", r"(?:kapcsold|kapcsolj|oltsd) (?:le|ki|el)"
_LAMP = tuple(re.compile(p) for p in (rf"(?:(?P<on>{_ON})|(?P<off>{_OFF})) (?:a |az )?(?P<what>.+)", rf"(?:a |az )?(?P<what>.+?) (?:(?P<on>{_ON})|(?P<off>{_OFF}))"))


def _lamp(conn, words):
    """The one lamp of the home that "kapcsold fel a nappali lámpát" can mean, and the action, or None."""
    found = next((m for p in _LAMP if (m := p.fullmatch(words))), None)
    if not found:
        return None
    from plugins_func.functions import home_control, home_control_core

    setup = home_control.household_setup(home_control._config(conn), (conn.headers or {}).get("device-id"))
    lights = [device for device in setup[1].devices if device.domain == "light"] if setup else []
    fits = [device for device in lights if found["what"] in {fold(home_control_core.accusative(name)) for name in (device.name, *device.aliases)}]
    if not fits and found["what"] in ("lampat", "villanyt"):
        fits = lights
    return _switch(fits[0].name, "turn_on" if found["on"] else "turn_off") if len(fits) == 1 else None


def _wanted_magic(text):
    """(what to draw, whose bag) of "Varázsolj egy piros pillangót Panni táskájára!", or None."""
    said = [word for word in re.findall(r"\w+", text) if word.lower() == "hat" or not _POLITE.fullmatch(fold(word))]  # "hat" is six, "hát" is nothing.
    words = [fold(word) for word in said]
    if not words or not _MAGIC_WHAT.fullmatch(words[0]):
        return None
    said, words, bag = said[1:], words[1:], ""
    if words[:1] in (["nekem"], ["nekunk"]):
        said, words = said[1:], words[1:]
    if words[-2:] in (["a", "taskara"], ["a", "taskamra"], ["a", "taskankra"]):
        said, words = said[:-2], words[:-2]
    elif words[-1:] == ["taskajara"] and len(words) >= 3 and said[-2][:1].isupper():
        bag, said, words = f"{said[-2]} táskája", said[:-2], words[:-2]
    if words[:1] == ["egy"]:
        said, words = said[1:], words[1:]
    if not words or len(words) > 2 or words[-1] not in _PICTURES or any(word not in _COLOURS for word in words[:-1]):
        return None
    return " ".join(["egy", *(word.lower() for word in said[:-1]), _PICTURES[words[-1]]]), bag


_TRAILS = re.compile(r"(?:[,…–—-]|\.\.)\s*$")  # The recogniser ends so where the voice broke off.


def _other_volume(words):
    """What these words say about the volume, up or down and how much, or None when they say anything else."""
    after = _AFTER.fullmatch(words)
    found = next((m for p in _VOLUME if (m := p.fullmatch(after["rest"] if after else words))), None)
    return {**found.groupdict(), **(after.groupdict() if after else {})} if found else None


def louder_or_softer(text):
    """Whether these words only ask for another volume."""
    text = humor.without_hesitation(humor._transcript(text)) or ""
    return not _TRAILS.search(text) and _other_volume(_words(text)) is not None


def whole(text):
    """An order that needs nothing more: the volume, or a picture together with its bag. For the end of the turn (turn_end.py)."""
    words = _words(text or "")
    return _other_volume(words) is not None or " taska" in words and bool((_wanted_magic(text) or ("",))[0])


def find(conn, query, tools):
    """The request in these words, or None. tools: the names that the model could call in this turn."""
    text = humor.without_hesitation(humor._transcript(query)) or ""
    words = _words(text)
    if not words or len(words.split()) > 9 or _TRAILS.search(text):
        return None
    if HOME in tools and (lamp := _lamp(conn, words)):
        return lamp
    if turn_end.classify(text) == "incomplete":  # "Varázsolj egy": the rest may still come.
        return None
    if {STATUS, VOLUME} <= tools and (wish := _other_volume(words)):
        size = SMALL if wish.get("small") else LARGE if wish.get("large") else STEP
        return _volume(conn, size if wish["up"] else -size)
    if STATUS in tools and _BATTERY.fullmatch(words):
        return _battery()
    for pattern, reply in ((_CLOCK, _clock), (_WEEKDAY, _weekday), (_DATE, _date)):
        if pattern.fullmatch(words):
            return reply(datetime.now())
    if _AGAIN.fullmatch(words):
        said = _last_answer(conn)
        return _say(said) if said else None
    if CAMERA in tools and _SEES.fullmatch(words):
        return _look(text.strip())
    if MAGIC in tools:
        if _MAGIC_WHAT.fullmatch(words):
            return _say("Varázsoljunk! Mit rajzoljak, és melyik táskára?")
        if wanted := _wanted_magic(text):
            return _magic(*wanted)
    return None


# --- In the turn ---------------------------------------------------------------------------------------------------------

def _free(conn):
    """Whether the sentence can only be a request: nobody waits for an answer, a move or a yes."""
    return (kids.enabled(conn) and not isolated(conn) and state.open_game(conn) is None and not getattr(conn, "lesson", None)
            and not getattr(conn, "kids_question", None) and not getattr(conn, "drawing_to_delete", None) and not bag_show.asked_back(conn)
            and not getattr(conn, "voice_enrollment", None) and not getattr(conn, "voice_saved", None))  # The model has to tell how the learning went.


def wanted(conn, query, tools):
    """Whether the server answers this by itself. Only reads: for a guess at the turn before it has begun."""
    try:
        return isinstance(query, str) and _free(conn) and find(conn, query, tools) is not None
    except Exception:
        return False


def running(conn, sid):
    return (getattr(conn, "_direct", None) or (None,))[0] == sid


def _result(conn):
    last = conn.dialogue.dialogue[-1] if conn.dialogue.dialogue else None
    return last.content if last is not None and last.role == "tool" else None


def responses(conn, query, depth, sid, functions):
    """The stream of this turn in the place of the model's, or None: then the model answers. Never raises."""
    try:
        if depth == 0:
            conn._direct = None
            tools = frozenset(f.get("function", {}).get("name") for f in functions)
            if not isinstance(query, str) or not _free(conn) or (steps := find(conn, query, tools)) is None:
                return None
            conn._direct = (sid, steps)
            turn_record.flag(conn, sid, "direct")
            step = next(steps, None)
        elif running(conn, sid):
            steps, result = conn._direct[1], _result(conn)
            try:
                step = None if result is None or str(result).startswith(FAILED) else steps.send(result)
            except StopIteration:
                step = None
        else:
            return None
        if step is None:
            conn._direct = None
            return None
        if isinstance(step, str):
            conn._direct = None
            return iter([(step, None)])
        name, arguments = step
        return iter([(None, [SimpleNamespace(index=0, id=f"direct_{uuid.uuid4().hex[:12]}", type="function",
                                             function=SimpleNamespace(name=name, arguments=json.dumps(arguments, ensure_ascii=False)))])])
    except Exception as exc:
        conn._direct = None
        log.bind(tag=__name__).warning(f"Direct request skipped ({error_place(exc)})")
        return None
