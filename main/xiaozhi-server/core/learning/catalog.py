"""Subject and topic hints for the learning mode.

Own short wording, loosely following the subject structure of the Hungarian core curriculum (NAT 2020) by
two-year bands. Placement is approximate and was not checked by a teacher: the topics only steer the model,
they are never presented as an official curriculum. Do not paste textbook or NKP text here.
"""
import re

from core.utils.exit_phrases import _words

BANDS = ((1, 2), (3, 4), (5, 6), (7, 8))
GRADES = range(1, 9)

SUBJECTS = {
    "matematika": {
        "name": "Matematika",
        "topics": {
            (1, 2): ("számolás tárgyakkal", "összeadás és kivonás húszig", "számok százig", "szorzás mint ismételt összeadás",
                     "páros és páratlan számok", "síkidomok", "óra és idő", "mérés és összehasonlítás"),
            (3, 4): ("szorzótábla és osztás", "számok tízezerig", "írásbeli összeadás és kivonás", "törtek: fél, negyed, harmad",
                     "kerület és terület rácson", "mértékegységek", "szöveges feladatok", "tükrözés és szimmetria"),
            (5, 6): ("törtek összeadása", "tizedes törtek", "negatív számok", "oszthatóság", "százalék", "arányok",
                     "szögek és háromszögek", "téglatest térfogata"),
            (7, 8): ("hatványozás", "egyenletek", "Pitagorasz-tétel", "függvények és grafikonok", "kör kerülete és területe",
                     "valószínűség", "átlag és adatok", "algebrai kifejezések"),
        },
    },
    "magyar": {
        "name": "Magyar nyelv és irodalom",
        "topics": {
            (1, 2): ("hangok és betűk", "szótagolás", "rövid és hosszú hangok", "rímek és mondókák", "mesék szereplői",
                     "mondatfajták"),
            (3, 4): ("szófajok: ige, főnév, melléknév", "j vagy ly", "toldalékok", "szólások és közmondások",
                     "mese, monda, legenda", "fogalmazás felépítése"),
            (5, 6): ("szóalkotás", "hangtörvények", "hasonlat, megszemélyesítés, metafora", "János vitéz", "népballadák",
                     "helyesírás: egybe vagy külön"),
            (7, 8): ("mondatrészek", "összetett mondatok", "műnemek és műfajok", "Petőfi és Arany", "a novella felépítése",
                     "érvelés"),
        },
    },
    "kornyezet": {
        "name": "Környezet és természet",
        "topics": {
            (1, 2): ("évszakok", "az emberi test részei", "háziállatok", "egészséges étkezés", "az időjárás", "növények részei"),
            (3, 4): ("a víz halmazállapotai", "élőhelyek és táplálékláncok", "égtájak és térkép", "Magyarország tájai",
                     "az érzékszervek", "energia a mindennapokban"),
            (5, 6): ("a Föld mozgásai", "éghajlati övek", "erdők és mezők élővilága", "a talaj", "elektromos áramkör",
                     "az emberi szervezet"),
            (7, 8): ("sejtek", "erő és mozgás", "atomok és elemek", "a kontinensek", "öröklődés", "fény és hang"),
        },
    },
    "tortenelem": {
        "name": "Történelem",
        "topics": {
            (1, 2): ("régen és most", "ünnepeink", "a család története"),
            (3, 4): ("magyar mondák", "várak és lovagok", "március tizenötödike", "az idő mérése, évszázadok"),
            (5, 6): ("ősemberek", "az ókori Egyiptom", "görögök és rómaiak", "a honfoglalás", "Szent István", "Hunyadi Mátyás",
                     "nagy felfedezések"),
            (7, 8): ("a reformkor", "az ipari forradalom", "a forradalom és szabadságharc", "az első világháború",
                     "a második világháború", "a rendszerváltás"),
        },
    },
    "angol": {
        "name": "Angol",
        "topics": {
            (1, 2): ("színek", "számok tízig", "állatok", "köszönések", "családtagok"),
            (3, 4): ("ételek", "ruhák", "napok és hónapok", "to be: I am, you are", "az iskola szavai", "szeretem, nem szeretem"),
            (5, 6): ("egyszerű jelen idő", "folyamatos jelen", "kérdések feltevése", "napi rutin", "útbaigazítás"),
            (7, 8): ("egyszerű múlt", "jövő idő", "összehasonlítás", "utazás", "present perfect alapok"),
        },
    },
    "digitalis": {
        "name": "Digitális világ",
        "topics": {
            (1, 2): ("mi a számítógép", "lépések és utasítások sorban"),
            (3, 4): ("algoritmusok a mindennapokban", "biztonság az interneten", "bemenet és kimenet"),
            (5, 6): ("ismétlés és elágazás", "kettes számrendszer", "jó jelszavak", "robotok érzékelői"),
            (7, 8): ("változók", "hogyan tanul a mesterséges intelligencia", "adatok és táblázatok", "álhírek felismerése"),
        },
    },
}

# Folded word stems. Longer names first where one contains the other.
_SUBJECT_STEMS = (
    ("kornyezet", r"kornyezet\w*|termeszet(?!es)\w*|biologi\w*|fizika\w*|kemia\w*|foldrajz\w*"),
    ("matematika", r"matek\w*|matematika\w*|szamolas\w*|szamolni"),
    ("tortenelem", r"tori(?:t|bol|ora\w*)?|tortenelem\w*|tortenelmet"),
    ("angol", r"angol\w*"),
    ("digitalis", r"digitalis\w*|informatika\w*|programoz\w*"),
    ("magyar", r"nyelvtan\w*|irodalom\w*|irodalmat|helyesiras\w*|magyar(?:t|bol|ora|orat|nyelv\w*)?(?! tort)"),
)
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8}
_NTH = "masodik|harmadik|negyedik|otodik|hatodik|hetedik|nyolcadik"
_GRADE = re.compile(  # "elsősegély", "elsősorban" and "a 7-es busz" are no grades
    rf"\b(?:(elso)s(?:ok|nek|oknek|kent)?|({_NTH})(?:os|as|es)(?:ek|ok|nek|eknek|oknek|kent)?"
    rf"|(elso|{_NTH}) osztaly\w*|(elso|{_NTH})(?:ba|be)(?= (?:\w+ )?(?:jar|megy))"
    r"|([1-8]) (?:osztaly\w*|(?:os|as|es|be|ba)(?= (?:vagyok|jarok))))\b"
)
_OWN_AFTER = re.compile(r"^ (?:osztalyba )?(?:vagyok|jarok|vagyunk|jarunk)\b")
_RELATIVE = re.compile(r"\b(?:teso|testver|baty|ocs|hug|nover|barat|unokate|osztalytars|anya|apa|kisteso)\w*(?: (?:mar|meg|is|most))?$")
_BARE = re.compile(rf"(?:a |az )?(elso|{_NTH})(?:ba|be)?|([1-8])")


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
    """Rough school grade for an age in whole years. None below school age."""
    return min(age - 6, 8) if isinstance(age, int) and age >= 7 else 1 if age == 6 else None
