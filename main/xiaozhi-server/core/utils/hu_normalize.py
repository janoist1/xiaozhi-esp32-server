"""ai-robot: Hungarian text normalizer for TTS engines that read digits badly (Piper, ZONOS3, ...).

Turns what the LLM writes into words a TTS model can say:
  "A 12-es busz 14:25-kor indul."      -> "A tizenkettes busz tizennégy óra huszonötkor indul."
  "2026. december 21-én"               -> "kétezer-huszonhat december huszonegyedikén"
  "mínusz 3,5 °C", "-3,5 °C"           -> "mínusz három és fél fok"
  "1 500 Ft", "50%", "3. emelet", "M2" -> "ezerötszáz forint", "ötven százalék", "harmadik emelet", "em kettő"

Azure and Google read Hungarian numbers well themselves, so the router applies this only to engines with
normalize: true. Pure functions, no I/O: normalize(text) -> text.
"""
import re

_ONES = ["", "egy", "kettő", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc"]
_TENS = ["", "tíz", "húsz", "harminc", "negyven", "ötven", "hatvan", "hetven", "nyolcvan", "kilencven"]
_TENS_PREFIX = ["", "tizen", "huszon", "harminc", "negyven", "ötven", "hatvan", "hetven", "nyolcvan", "kilencven"]
_GROUPS = ["", "ezer", "millió", "milliárd", "billió"]


def _below_1000(n, final):
    """0 < n < 1000. final: this is the end of the whole number (kettő, not két)."""
    hundreds, rest = divmod(n, 100)
    tens, ones = divmod(rest, 10)
    words = ""
    if hundreds:
        words += ("két" if hundreds == 2 else _ONES[hundreds]) * (hundreds > 1) + "száz"
    if ones:
        words += _TENS_PREFIX[tens] + ("kettő" if ones == 2 and final else "két" if ones == 2 else _ONES[ones])
    elif tens:
        words += _TENS[tens]
    return words


def number_words(n, attributive=False):
    """Cardinal in words. attributive=True gives "két" before a noun ("két perc", "tizenkét óra")."""
    n = int(n)
    if n == 0:
        return "nulla"
    if n < 0:
        return "mínusz " + number_words(-n, attributive)
    if n >= 1000 ** len(_GROUPS):
        return " ".join(_ONES[int(d)] or "nulla" for d in str(n))
    total = n
    groups = []
    while n:
        n, part = divmod(n, 1000)
        groups.append(part)
    parts = []
    for index in range(len(groups) - 1, -1, -1):
        part = groups[index]
        if not part:
            continue
        final = index == 0
        if index == 1 and part == 1:
            word = "ezer"  # 1000 = ezer, not egyezer
        else:
            word = _below_1000(part, final and not attributive) + _GROUPS[index]
        parts.append(word)
    # Spelling rule: above 2000 the three-digit groups are hyphenated (kétezer-huszonhat); harmless for TTS.
    return ("-" if total > 2000 and len(parts) > 1 else "").join(parts)


_ORDINAL_TAILS = [  # longest first; the end of the cardinal -> the end of the ordinal
    ("kettő", "kettedik"), ("egy", "egyedik"), ("három", "harmadik"), ("négy", "negyedik"), ("öt", "ötödik"),
    ("hat", "hatodik"), ("hét", "hetedik"), ("nyolc", "nyolcadik"), ("kilenc", "kilencedik"), ("tíz", "tizedik"),
    ("húsz", "huszadik"), ("harminc", "harmincadik"), ("negyven", "negyvenedik"), ("ötven", "ötvenedik"),
    ("hatvan", "hatvanadik"), ("hetven", "hetvenedik"), ("nyolcvan", "nyolcvanadik"),
    ("kilencven", "kilencvenedik"), ("száz", "századik"), ("ezer", "ezredik"), ("millió", "milliomodik"),
    ("milliárd", "milliárdodik"), ("nulla", "nulladik"),
]


def ordinal_words(n):
    """1 -> első, 2 -> második, 21 -> huszonegyedik, 1000 -> ezredik."""
    n = int(n)
    if n == 1:
        return "első"
    if n == 2:
        return "második"
    words = number_words(n)
    for tail, ordinal in _ORDINAL_TAILS:
        if words.endswith(tail):
            return words[: -len(tail)] + ordinal
    return words + "-adik"


def day_words(n):
    """Day of month: 1 -> elseje, 2 -> másodika, 21 -> huszonegyedike."""
    if int(n) == 1:
        return "elseje"
    ordinal = ordinal_words(n)
    return ordinal + ("a" if ordinal.endswith("adik") or ordinal.endswith("odik") else "e")


_LENGTHEN = {"a": "á", "e": "é"}
# Stem change before a suffix starting with a vowel ("3-as" -> hármas, "7-es" -> hetes, "1000-es" -> ezres).
_VOWEL_STEMS = [("kettő", "kett"), ("három", "hárm"), ("hét", "het"), ("ezer", "ezr")]
_VOWELS = "aáeéiíoóöőuúüű"


def attach(word, suffix):
    """Glue a written suffix onto a spoken word ("óra" + "tól" -> "órától", "három" + "as" -> "hármas")."""
    if not suffix:
        return word
    if word[-1:] in _LENGTHEN:  # óra + tól -> órától, nulla + as -> nullás, elseje + ig -> elsejéig
        if suffix[0] in "aeoö" and len(suffix) > 1:
            suffix = suffix[1:]  # drop the linking vowel
        return word[:-1] + _LENGTHEN[word[-1]] + suffix
    if suffix[0] in _VOWELS:
        for full, stem in _VOWEL_STEMS:
            if word.endswith(full):
                return word[: -len(full)] + stem + suffix
    return word + suffix


_MONTHS = ["január", "február", "március", "április", "május", "június", "július", "augusztus", "szeptember",
           "október", "november", "december"]
_MONTH_ABBR = {"jan": 0, "febr": 1, "feb": 1, "márc": 2, "ápr": 3, "máj": 4, "jún": 5, "júl": 6, "aug": 7,
               "szept": 8, "szep": 8, "okt": 9, "nov": 10, "dec": 11}
_MONTH_RE = "|".join(sorted(_MONTHS + [a + r"\." for a in _MONTH_ABBR], key=len, reverse=True))

_LETTERS = {"A": "á", "B": "bé", "C": "cé", "D": "dé", "E": "é", "F": "ef", "G": "gé", "H": "há", "I": "i",
            "J": "jé", "K": "ká", "L": "el", "M": "em", "N": "en", "O": "ó", "P": "pé", "Q": "kú", "R": "er",
            "S": "es", "T": "té", "U": "ú", "V": "vé", "W": "duplavé", "X": "iksz", "Y": "ipszilon", "Z": "zé"}

_ABBREVIATIONS = [
    (r"\bpl\.", "például"), (r"\bkb\.", "körülbelül"), (r"\bstb\.?", "és a többi"), (r"\bill\.", "illetve"),
    (r"\bdb\b\.?", "darab"), (r"\bu\.", "utca"), (r"\bkrt\.", "körút"), (r"\bvm\.", "villamos"),
    (r"\bkm/h\b", "kilométer per óra"), (r"\bdr\.", "doktor"), (r"\bmin\.", "minimum"),
    (r"\bmax\.", "maximum"), (r"\bért\.", "értsd"),
]
_UNITS = {"km": "kilométer", "m": "méter", "cm": "centiméter", "mm": "milliméter", "kg": "kilogramm",
          "dkg": "deka", "g": "gramm", "l": "liter", "dl": "deci", "ml": "milliliter", "Ft": "forint",
          "HUF": "forint", "EUR": "euró", "€": "euró", "$": "dollár", "%": "százalék", "°C": "fok", "°": "fok",
          "perc": "perc", "óra": "óra", "mp": "másodperc", "kW": "kilowatt", "W": "watt", "GB": "gigabájt",
          "MB": "megabájt"}

_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def _roman(text):
    total, previous = 0, 0
    for ch in reversed(text):
        value = _ROMAN[ch]
        total = total - value if value < previous else total + value
        previous = max(previous, value)
    return total


def _same_case(original, word):
    return word[:1].upper() + word[1:] if original[:1].isupper() else word


def _int(digits):
    return int(re.sub(r"[ .\u00a0\u202f]", "", digits))


# A number: thousands groups by space, nbsp, narrow nbsp or dot (1 500, 1.500), or plain digits.
_NUM = r"\d{1,3}(?:[ \u00a0\u202f.]\d{3})+(?!\d)|\d+"
_SUFFIX = r"(?:-(?P<suf>[a-zA-ZáéíóöőúüűÁÉÍÓÖŐÚÜŰ]+))?"


_NOT_NOUN = {"és", "vagy", "meg", "is", "plusz", "mínusz", "szorozva", "osztva", "egyenlő", "a", "az", "egy",
             "de", "vagyis", "illetve", "helyett", "után", "előtt", "között", "közül"}


def _say_number(value, suffix, following):
    """Cardinal plus suffix; "két" before a noun ("két perc"), "kettő" otherwise ("kettő és három")."""
    word = re.match(r"[a-záéíóöőúüűA-ZÁÉÍÓÖŐÚÜŰ]+", following or "")
    attributive = not suffix and bool(word) and word.group(0).lower() not in _NOT_NOUN
    return attach(number_words(value, attributive), suffix or "")


def _date(match):
    year = match.group("year")
    month = match.group("month")
    month_word = _MONTHS[_MONTH_ABBR[month.rstrip(".").lower()]] if month.endswith(".") else month.lower()
    out = (number_words(int(year)) + " " if year else "") + _same_case(month, month_word)
    day = match.group("day")
    if day:
        out += " " + _say_day(int(day), match.group("dsuf"))
    return out


def _say_day(day, suffix):
    if not 1 <= day <= 31:
        return number_words(day)
    if not suffix:
        return day_words(day)
    suffix = suffix.lower()
    if day == 1:
        suffix = suffix[1:] if suffix.startswith("j") else suffix
        return "elsej" + suffix if suffix[:1] in "éeÉ" else attach("elseje", suffix)
    if suffix[0] in "áéae" and suffix not in ("e", "a"):
        return ordinal_words(day) + suffix  # 21-én -> huszonegyedikén, 2-án -> másodikán
    return attach(day_words(day), suffix)  # 21-ig -> huszonegyedikéig, 21-től -> huszonegyedikétől


def _numeric_date(match):
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return match.group(0)
    return f"{number_words(year)} {_MONTHS[month - 1]} {_say_day(day, match.group('dsuf'))}"


def _time(match):
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 24 or minute > 59:
        return match.group(0)
    suffix = match.group("suf") or ""
    if minute == 0:
        return attach(number_words(hour, attributive=True) + " óra", suffix)
    return number_words(hour, attributive=True) + " óra " + attach(number_words(minute), suffix)


def _decimal(match):
    sign = "mínusz " if match.group("neg") else ""
    whole, frac = match.group("int"), match.group("frac")
    suffix = match.group("suf") or ""
    if frac == "5":
        return sign + attach(f"{number_words(_int(whole))} és fél", suffix)
    head = number_words(_int(whole), attributive=True)  # két egész hetvenöt század
    places = {1: "tized", 2: "század", 3: "ezred"}.get(len(frac))
    if not places:
        return sign + head + " egész " + " ".join(_ONES[int(d)] or "nulla" for d in frac)
    return sign + head + " egész " + attach(f"{number_words(int(frac))} {places}", suffix)


def _ordinal(match):
    return ordinal_words(_int(match.group(1)))


def _line(match):
    """Line/metro names: M2 -> em kettő, 7E -> hét é, 100E -> száz é, M3-as -> em hármas."""
    prefix, number, letter, suffix = match.group("pre"), match.group("n"), match.group("let"), match.group("suf")
    words = number_words(int(number))
    if letter:
        words += " " + _LETTERS[letter.upper()]
    words = attach(words, suffix or "")
    return (_LETTERS[prefix.upper()] + " " if prefix else "") + words


def squares(text):
    """A square of a chess board as it is spoken: "a6-ra" -> "á hatra". Only small letters. Every voice needs it: "a hatra" would be "to the six"."""
    return re.sub(r"\b([a-h])([1-8])" + _SUFFIX + r"(?![\w-])",
                  lambda m: f"{_LETTERS[m.group(1).upper()]} {attach(number_words(int(m.group(2))), m.group('suf') or '')}", text)


def normalize(text):
    if not text:
        return text
    s = text
    for pattern, word in _ABBREVIATIONS:
        s = re.sub(pattern + r"(?:-(?P<suf>[a-záéíóöőúüű]+))?",
                   lambda m, w=word: _same_case(m.group(0), attach(w, m.group("suf") or "")), s, flags=re.IGNORECASE)
    s = s.replace("−", "-")
    # Roman numeral before "kerület": XIII. kerület -> tizenharmadik kerület
    s = re.sub(r"\b([IVXLC]{1,6})\.\s+(?=kerület)", lambda m: ordinal_words(_roman(m.group(1))) + " ", s)
    # ISO / dotted numeric dates: 2026-12-21, 2026.12.21., 2026. 12. 21.
    s = re.sub(r"\b(\d{4})(?:-|\.\s?)(\d{1,2})(?:-|\.\s?)(\d{1,2})\.?" + _SUFFIX.replace("suf", "dsuf") + r"(?!\d)",
               _numeric_date, s)
    # "2026. december 21-én", "december 21.", "dec. 3-ig", "2026. december"
    s = re.sub(r"(?:\b(?P<year>\d{4})\.\s+)?\b(?P<month>" + _MONTH_RE + r")(?:\s+(?P<day>\d{1,2})(?:\.|"
               + _SUFFIX.replace("suf", "dsuf") + r"))?(?!\w)", _date, s, flags=re.IGNORECASE)
    # Clock times: 14:25, 8:00-tól, 22.47-kor (dot form only with a suffix or "óra"-like context is risky: colon only)
    s = re.sub(r"\b(\d{1,2}):(\d{2})\b" + _SUFFIX, _time, s)
    # Lines: M2, M3-as, 7E, 100E, 9A (one capital letter glued to the number)
    s = re.sub(r"\b(?P<pre>M)?(?P<n>\d{1,3})(?P<let>[A-Z])?" + _SUFFIX + r"\b",
               lambda m: _line(m) if (m.group("pre") or m.group("let")) else m.group(0), s)
    s = squares(s)
    # Units glued to or right after a number: 5km, 50 %, 3 °C, 1 500 Ft
    s = re.sub(r"(?<=\d)\s?(°C|°|%|€|Ft|HUF|EUR|km|cm|mm|dkg|kg|ml|dl|mp|kW|GB|MB)(-[a-záéíóöőúüű]+)?(?![\w])",
               lambda m: " " + attach(_UNITS[m.group(1)], (m.group(2) or "-")[1:]), s)
    # Currency before a number: €5, $10
    s = re.sub(r"([€$])\s?(" + _NUM + r")", lambda m: m.group(2) + " " + _UNITS[m.group(1)], s)
    # Days without a month: 2-án, 21-én, 1-jén
    s = re.sub(r"\b(\d{1,2})-(j?[áé]n)\b", lambda m: _say_day(int(m.group(1)), m.group(2)), s)
    # Decimals with a comma: 3,5 / -3,5 / 2,75-tel
    s = re.sub(r"(?P<neg>(?<![\w,])[-−])?\b(?P<int>" + _NUM + r"),(?P<frac>\d+)\b" + _SUFFIX, _decimal, s)
    # Written ordinals with a suffix: 3-adik, 21-edik
    s = re.sub(r"\b(\d+)-(?:a|e|o|ö)?dik\b", lambda m: ordinal_words(int(m.group(1))), s)
    # Ordinal: "3. emelet", "21. század" (number + dot + lowercase word); not a sentence end
    s = re.sub(r"\b(" + _NUM + r")\.(?=\s+[a-záéíóöőúüű])", _ordinal, s)
    # Negative numbers: "-3 fok" (minus sign at the start of a word, not a range 8-10)
    s = re.sub(r"(?<![\w-])-(?=\d)", "mínusz ", s)
    # Ranges: 8-10, 8–10 -> nyolc-tíz (read as two numbers)
    s = re.sub(r"\b(" + _NUM + r")\s?[-–]\s?(?=\d)", lambda m: number_words(_int(m.group(1))) + " ", s)
    # Plain cardinals (with an optional suffix): 12-es, 3-kor, 1 500, 350-et
    s = re.sub(r"\b(" + _NUM + r")" + _SUFFIX + r"(?!\d)",
               lambda m: _say_number(_int(m.group(1)), m.group("suf"), m.string[m.end():].lstrip()[:20]), s)
    s = s.replace("&", " és ").replace("+", " plusz ")
    return re.sub(r"[ \t]{2,}", " ", s).strip() if s != text else s
