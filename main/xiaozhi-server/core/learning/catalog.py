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
    ("magyar", r"nyelvtan\w*|irodalom\w*|irodalmat|helyesiras\w*|magyar(?:t|bol|ora|orat|nyelv\w*)?"),
)
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8}
_GRADE = re.compile(
    r"\b(?:(elso)s\w*|(masodik|harmadik|negyedik|otodik|hatodik|hetedik|nyolcadik)(?:os|as|es)\w*"
    r"|(elso|masodik|harmadik|negyedik|otodik|hatodik|hetedik|nyolcadik) osztaly\w*"
    r"|([1-8]) (?:osztaly\w*|(?:os|as|es) vagyok)\b)"  # "a 7-es busz" is no grade
)


def band(grade):
    return next(b for b in BANDS if b[0] <= grade <= b[1])


def topics(subject, grade):
    return SUBJECTS[subject]["topics"][band(grade)]


def find_subject(text):
    words = _words(text)
    for key, stems in _SUBJECT_STEMS:
        if re.search(rf"\b(?:{stems})\b", words):
            return key
    return None


def find_grade(text):
    match = _GRADE.search(_words(text))
    if not match:
        return None
    ordinal = match.group(1) or match.group(2) or match.group(3)
    return _ORDINALS[ordinal] if ordinal else int(match.group(4))


def grade_for_age(age):
    """Rough school grade for an age in whole years. None below school age."""
    return min(age - 6, 8) if isinstance(age, int) and age >= 7 else 1 if age == 6 else None
