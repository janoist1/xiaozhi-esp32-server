"""Subject and topic hints for the learning mode.

Own short wording, loosely following the subject structure of the Hungarian core curriculum (NAT 2020) by
two-year bands. Placement is approximate and was not checked by a teacher: the topics only steer the model,
they are never presented as an official curriculum. Do not paste textbook or NKP text here.
"""
import re

from core.utils.exit_phrases import _words

BANDS = ((0, 0), (1, 2), (3, 4), (5, 6), (7, 8), (9, 10))  # 0: pre-school, only from the age
GRADES = range(1, 11)

SUBJECTS = {
    "matematika": {
        "name": "Matematika",
        "topics": {
            (0, 0): ("számolás tízig tárgyakkal", "több, kevesebb, ugyanannyi", "formák keresése a szobában",
                     "mi folytatja a sort"),
            (1, 2): ("számolás tárgyakkal", "összeadás és kivonás húszig", "számok százig", "szorzás mint ismételt összeadás",
                     "páros és páratlan számok", "síkidomok", "óra és idő", "mérés és összehasonlítás"),
            (3, 4): ("szorzótábla és osztás", "számok tízezerig", "írásbeli összeadás és kivonás", "törtek: fél, negyed, harmad",
                     "kerület és terület rácson", "mértékegységek", "szöveges feladatok", "tükrözés és szimmetria"),
            (5, 6): ("törtek összeadása", "tizedes törtek", "negatív számok", "oszthatóság", "százalék", "arányok",
                     "szögek és háromszögek", "téglatest térfogata"),
            (7, 8): ("hatványozás", "egyenletek", "Pitagorasz-tétel", "függvények és grafikonok", "kör kerülete és területe",
                     "valószínűség", "átlag és adatok", "algebrai kifejezések"),
            (9, 10): ("egyenletrendszerek", "másodfokú egyenlet", "hasonlóság és arányok", "szögfüggvények",
                     "halmazok és logika", "kombinatorika és valószínűség", "kamatos kamat"),
        },
    },
    "magyar": {
        "name": "Magyar nyelv és irodalom",
        "topics": {
            (0, 0): ("rímelő szavak", "szótagolás tapssal", "mivel kezdődik a szó", "ellentétek"),
            (1, 2): ("hangok és betűk", "szótagolás", "rövid és hosszú hangok", "rímek és mondókák", "mesék szereplői",
                     "mondatfajták"),
            (3, 4): ("szófajok: ige, főnév, melléknév", "j vagy ly", "toldalékok", "szólások és közmondások",
                     "mese, monda, legenda", "fogalmazás felépítése"),
            (5, 6): ("szóalkotás", "hangtörvények", "hasonlat, megszemélyesítés, metafora", "János vitéz", "népballadák",
                     "helyesírás: egybe vagy külön"),
            (7, 8): ("mondatrészek", "összetett mondatok", "műnemek és műfajok", "Petőfi és Arany", "a novella felépítése",
                     "érvelés"),
            (9, 10): ("Homérosz és az eposz", "Shakespeare: Rómeó és Júlia", "Balassi Bálint",
                     "Csokonai és a felvilágosodás", "stílus és szóképek", "érvelő esszé felépítése"),
        },
    },
    "kornyezet": {
        "name": "Környezet és természet",
        "topics": {
            (0, 0): ("állatok és kicsinyeik", "színek a természetben", "az öt érzék", "mi úszik, mi süllyed"),
            (1, 2): ("évszakok", "az emberi test részei", "háziállatok", "egészséges étkezés", "az időjárás", "növények részei"),
            (3, 4): ("a víz halmazállapotai", "élőhelyek és táplálékláncok", "égtájak és térkép", "Magyarország tájai",
                     "az érzékszervek", "energia a mindennapokban"),
            (5, 6): ("a Föld mozgásai", "éghajlati övek", "erdők és mezők élővilága", "a talaj", "elektromos áramkör",
                     "az emberi szervezet"),
            (7, 8): ("sejtek", "erő és mozgás", "atomok és elemek", "a kontinensek", "öröklődés", "fény és hang"),
            (9, 10): ("Newton törvényei", "energia és munka", "kémiai kötések", "savak és lúgok", "a sejt működése",
                     "ökológia és klímaváltozás", "térképek és időzónák"),
        },
    },
    "tortenelem": {
        "name": "Történelem",
        "topics": {
            (0, 0): ("régi tárgyak", "ünnepek a családban"),
            (1, 2): ("régen és most", "ünnepeink", "a család története"),
            (3, 4): ("magyar mondák", "várak és lovagok", "március tizenötödike", "az idő mérése, évszázadok"),
            (5, 6): ("ősemberek", "az ókori Egyiptom", "görögök és rómaiak", "a honfoglalás", "Szent István", "Hunyadi Mátyás",
                     "nagy felfedezések"),
            (7, 8): ("a reformkor", "az ipari forradalom", "a forradalom és szabadságharc", "az első világháború",
                     "a második világháború", "a rendszerváltás"),
            (9, 10): ("az athéni demokrácia", "a Római Birodalom", "a középkori város", "a tatárjárás",
                     "Mátyás király reformjai", "a mohácsi csata", "reformáció"),
        },
    },
    "angol": {
        "name": "Angol",
        "topics": {
            (0, 0): ("színek", "állathangok", "számok ötig"),
            (1, 2): ("színek", "számok tízig", "állatok", "köszönések", "családtagok"),
            (3, 4): ("ételek", "ruhák", "napok és hónapok", "to be: I am, you are", "az iskola szavai", "szeretem, nem szeretem"),
            (5, 6): ("egyszerű jelen idő", "folyamatos jelen", "kérdések feltevése", "napi rutin", "útbaigazítás"),
            (7, 8): ("egyszerű múlt", "jövő idő", "összehasonlítás", "utazás", "present perfect alapok"),
            (9, 10): ("present perfect és past simple", "feltételes mondatok", "szenvedő szerkezet",
                     "véleménykifejtés", "érettségi szóbeli témák"),
        },
    },
    "digitalis": {
        "name": "Digitális világ",
        "topics": {
            (0, 0): ("lépések sorban: robotos játék", "mire jó egy robot"),
            (1, 2): ("mi a számítógép", "lépések és utasítások sorban"),
            (3, 4): ("algoritmusok a mindennapokban", "biztonság az interneten", "bemenet és kimenet"),
            (5, 6): ("ismétlés és elágazás", "kettes számrendszer", "jó jelszavak", "robotok érzékelői"),
            (7, 8): ("változók", "hogyan tanul a mesterséges intelligencia", "adatok és táblázatok", "álhírek felismerése"),
            (9, 10): ("függvények és ciklusok", "adattípusok és listák", "forráskritika", "titkosítás alapjai",
                     "a mesterséges intelligencia korlátai"),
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
