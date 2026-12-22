"""Subject and topic hints for the learning mode.

Own short wording in config/assets/kids/topics_hu.json, by two-year bands. The Hungarian core curriculum (NAT 2020) is a
guide, not a limit: each topic says which part it belongs to, or that it is an extra. Placement was not checked by a
teacher and is never presented as an official curriculum. Do not paste textbook or NKP text there.
"""
import re

from core.kids import library
from core.utils.exit_phrases import _words

BANDS = ((0, 0), (1, 2), (3, 4), (5, 6), (7, 8), (9, 10))  # 0: pre-school, only from the age
GRADES = range(1, 11)


def _subjects():
    """Subject -> name and topics by grades. The topics are data (topics_hu.json); only checked ones are used."""
    names = {"matematika": "Matematika", "magyar": "Magyar nyelv és irodalom", "kornyezet": "Környezet és természet",
             "tortenelem": "Történelem", "angol": "Angol", "digitalis": "Digitális világ"}
    checked = library.active("topic")
    return {key: {"name": name, "topics": {b: tuple(t["text"] for t in checked if t["subject"] == key and t["grades"][0] == b[0])
                                           for b in BANDS}} for key, name in names.items()}


SUBJECTS = _subjects()
# Topics added together with the children's modes; without those modes the first list stays in use.
_ADDED = frozenset(("mondókák és kiszámolók", "népmesék a magyar tájakról", "nemzeti parkok: Hortobágy, Aggtelek, Balaton-felvidék",
                    "népszokások: busójárás, locsolkodás, betlehemezés", "gyerekek élete régen és más országokban",
                    "híres várak: Eger, Munkács, Déva", "magyar feltalálók és tudósok", "magyarok a szomszédos országokban",
                    "Neumann János és az első számítógépek"))
FIRST_TOPICS = {key: {b: tuple(t for t in topics if t not in _ADDED) for b, topics in item["topics"].items()} for key, item in SUBJECTS.items()}

# Folded word stems. Longer names first where one contains the other.
_SUBJECT_STEMS = (
    ("kornyezet", r"kornyezet\w*|termeszet(?!es)\w*|biologi\w*|fizika\w*|kemia\w*|foldrajz\w*"),
    ("matematika", r"matek\w*|matematika\w*|szamolas\w*|szamolni"),
    ("tortenelem", r"tori(?:t|bol|ora\w*)?|tortenelem\w*|tortenelmet"),
    ("angol", r"angol\w*"),
    ("digitalis", r"digitalis\w*|informatika\w*|programoz\w*"),
    ("magyar", r"nyelvtan\w*|irodalom\w*|irodalmat|helyesiras\w*|magyar(?:t|bol|ora|orat|nyelv\w*)?(?! tort)"),
)
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8,
             "kilencedik": 9, "tizedik": 10}
_NTH = "masodik|harmadik|negyedik|otodik|hatodik|hetedik|nyolcadik|kilencedik|tizedik"
_GRADE = re.compile(  # "elsősegély", "elsősorban" and "a 7-es busz" are no grades
    rf"\b(?:(elso)s(?:ok|nek|oknek|kent)?|({_NTH})(?:os|as|es)(?:ek|ok|nek|eknek|oknek|kent)?"
    rf"|(elso|{_NTH}) osztaly\w*|(elso|{_NTH})(?:ba|be)(?= (?:\w+ )?(?:jar|megy))"
    r"|([1-9]|10) (?:osztaly\w*|(?:os|as|es|be|ba)(?= (?:vagyok|jarok))))\b"
)
_OWN_AFTER = re.compile(r"^ (?:osztalyba )?(?:vagyok|jarok|vagyunk|jarunk)\b")
_RELATIVE = re.compile(r"\b(?:teso|testver|baty|ocs|hug|nover|barat|unokate|osztalytars|anya|apa|kisteso)\w*(?: (?:mar|meg|is|most))?$")
_BARE = re.compile(rf"(?:a |az )?(elso|{_NTH})(?:ba|be)?|([1-9]|10)")


def band(grade):
    return next(b for b in BANDS if b[0] <= grade <= b[1])


def topics(subject, grade):
    return SUBJECTS[subject]["topics"][band(grade)]


def find_subject(text):
    """The first subject the sentence does not reject ("matek helyett", "ne matek")."""
    words, found = _words(text), []
    for order, (key, stems) in enumerate(_SUBJECT_STEMS):
        for m in re.finditer(rf"\b(?:{stems})\b", words):
            if not re.match(r" helyett\b", words[m.end():]) and not re.search(r"\b(?:ne|nem|se|sem)(?: a| az)?$", words[:m.start()].rstrip()):
                found.append((m.start(), order, key))
    return min(found)[2] if found else None


def find_grade(text):
    """The child's own grade. "A tesóm elsős, én hatodikos vagyok" is six."""
    words, first = _words(text), None
    for m in _GRADE.finditer(words):
        ordinal = m.group(1) or m.group(2) or m.group(3) or m.group(4)
        grade = _ORDINALS[ordinal] if ordinal else int(m.group(5))
        before = words[:m.start()].rstrip()
        if _OWN_AFTER.match(words[m.end():]) or re.search(r"\ben$", before):
            return grade
        if first is None and not _RELATIVE.search(before):
            first = grade
    return first


def bare_grade(text):
    """The answer to "Hányadikos vagy?": "Harmadik." """
    m = _BARE.fullmatch(_words(text))
    return (_ORDINALS[m.group(1)] if m.group(1) else int(m.group(2))) if m else None


def grade_for_age(age):
    """Rough school grade for an age in whole years, 0 for a pre-school child."""
    if not isinstance(age, int):
        return None
    return min(age - 6, GRADES[-1]) if age >= 7 else 1 if age == 6 else 0
