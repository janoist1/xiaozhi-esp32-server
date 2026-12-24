"""Whether a move that the model passes on (start_mode kind "move") is in the child's own sentence. Without this the model could solve a riddle
for a child who only said "Unom ezt."."""
import re
from difflib import SequenceMatcher

from core.kids import first_names, games, languages, listener as who, quiz, remarks
from core.utils import humor
from core.utils.stop_phrases import fold

_IGNORED = (humor._GUESS_FILLERS | quiz._FILLERS | humor._QUESTION | {"ezt"}) - {"hat"}
# Everyday words that only resemble an answer: "csinálni" is no "csiga", "hallod" no "hal".
_COMMON = re.compile(r"(?:csinal|kell|tud|hall|mond|ert|un[ok]|unal|akar|szeret|jatsz|jatek|kerdes|valasz|nehez|konnyu|gondol|lehet|kerek|kerem|segit|varj|"
                     r"nezd|latt|lattam|voltam|megy|menj|jon|gyere|legy|nincs|vannak|nekem|neked|ilyen|olyan|minden|valami|nagyon|megint|mar|meg|csak|de|mert|sem|is)\w*")
# "kutyám is van" and "a kutyámat Bodrinak hívják" talk about the child's own dog.
_OWN = re.compile(rf"(?:[aeo]?m|[ae]?im|[ui]?nk)(?:{'|'.join(quiz._ENDINGS)}|[mk][ae]l)?")
_GIVES_UP = re.compile(r"\b(?:felad(?:om|juk|nam|ni)|fel \w+ adni|ad(?:om|juk) fel|passz|mondd (?:mar |csak )?meg|aruld (?:mar )?el|mi (?:volt )?a (?:helyes )?(?:megoldas|megfejtes|valasz))\b")
_HOLDS_ON = re.compile(r"\b(?:nem|ne|se|sem|sosem?|soha|dehogy(?:is)?|sincs) (?:(?:akar\w*|szeretn\w*|fogom|is|meg) )*(?:fel|ad|arul|mondd)")
# "Ne a B2-re!", "Nem az öt, inkább a hat", "Nem lehet kutya!"; not the guesses "Nem lehet, hogy a csiga?" and "Nem lehet a csiga?"
_DENIED = re.compile(r"\b(?!nem lehet(?:\W+hogy [^.!?;:…]*| [^.,!?;:…]*)\?)(?:(?:kizárt|lehetetlen)\W+hogy |(?:nem|ne|se|sem|mégsem?|dehogy(?:is)?) (?:(?:lehet|hiszem|gondolom)\W+hogy |lehet )?)"
                     r"(?:(?:is|ez) )?(?:az? )?\w+")
# "A kutya nem lehet.", "A kutya biztos nem az, ...": the word before it is denied. Not "A kutya nem?", nor "a kutya nem" without any mark, nor "Az nem lehet, hogy".
_DENIED_BEFORE = re.compile(r"\w+ (?:(?:biztos(?:an)?|az|ez|már) )?(?<!vagy )(?:nem|sem?)(?:(?: (?:lehet|az|ez|jó|hiszem|gondolom))(?=\s*(?:[.,!;:…]|$))|(?=\s*[.,!;:…]))(?!\W+hogy\b)")
_BARE_NO = re.compile(r"\b(?:nem|ne|soha|dehogy(?:is)?)\s*[.,!?;:…]")  # "Nem, feladom!" gives up, "Nem adom fel" does not.
# "A kék bálna! Dehogy, vicceltem!": what was said before such a part no longer counts.
_TAKES_BACK = re.compile(r"(?:nem|dehogy(?:is)?|viccel\w*|kizart|teved\w*|rossz|megsem?|hagyjuk|allj|eleg|stop)")
_BESIDE_IT = frozenset("a az ez csak biztos hat jaj ja na de bocs bocsi bocsanat dolog valasz volt abba igazabol unom mar".split())
_NUMBER = "|".join(sorted(who._NUMBERS, key=len, reverse=True))
_ASIDE = re.compile(rf"(?<!\bmás )(?<!\bmás, )\bmint (?:az? )?\w+|\b(?:\d+|{_NUMBER}|két|három|négy|öt|hét) (?:éves|perc|óra)\w*")  # "Gyorsabb, mint a nyúl", "Öt éves vagyok"; not "Nem lehet más, mint a nyúl!"
_COMPARED = re.compile(r"(?<!\bmás )(?<!\bmás, )\bmint (?:az? )?\w+")
_SAYS_A = re.compile(r"\bá\b|\ba[- ]+(?:betű|van|benne)|\b(?:benne|van) (?:egy )?a\b")  # the letter, not the article
_LETTER_NAMES = {fold(name): letter for name, letter in games._LETTER_NAMES.items()}
_PLACES = {"elso": "első", "1": "első", "masodik": "második", "2": "második", "harmadik": "harmadik", "3": "harmadik"}


def supported(game, move, sentence):
    spoken = sentence
    move, sentence = (re.sub(r"\bhát\b", " ", said.lower()) for said in (move, sentence))  # Folded, "hát" (well) and "hat" (six) are the same.
    if _GIVES_UP.fullmatch(fold(move)):
        said = fold(_BARE_NO.sub(" ", sentence))
        return bool(_GIVES_UP.search(said)) and not _HOLDS_ON.search(said)
    taken_back = remarks.replaces(sentence)
    sentence = _left(quiz.left_of(sentence))
    asked = game if isinstance(game, quiz.Quiz) else game.asked if isinstance(game, languages.Round) else None
    if not asked or not any("mint" in option for option in asked.options):
        sentence = _without(_ASIDE if not asked else _COMPARED, sentence, move)
    if asked:
        sentence = quiz.together(asked, sentence)
        for option in asked.options:
            if "," in option:  # "Nem fényre, vízre és levegőre!" denies every part.
                parts = "|".join(map(re.escape, re.findall(r"\w+", option.lower())))
                sentence = re.sub(rf"\b(?:nem|ne|se|sem|mégsem?) (?:is )?(?:az? )?(?:(?:{parts})\b\s*)+", " nem ", sentence)
    whole, sentence = sentence, _without(_DENIED, _without_denied_before(sentence, move), move)
    words = fold(sentence).split()
    if isinstance(game, games.TicTacToe) and (cell := games.place_in(game, move)) is not None:
        # "Fent, ahol a kutyám alszik!" "Melyik oldalra?" "Ablak felé... jobb!", passed on as C1.
        held = game.offered or next(iter(game.heard), None) if not taken_back else None
        letter_a = "á" in re.findall(r"\w+", sentence)
        return _cell_said(cell, words, letter_a) or bool(held) and _cell_said(cell, words, letter_a, held)
    if isinstance(game, games.Memory) and (numbers := games.cards_said(move, len(game.cards))):
        if len(set(numbers)) > 2 and (taken_back or {"vagy", "vagyis"}.intersection(words)):
            return False  # One pair or the other: they have to say which.
        return set(numbers) <= {n for word in words for n in games.card_numbers(word, len(game.cards))}
    secret = game.riddle.item if isinstance(game, games.WordGame) else game.item if isinstance(game, humor.Riddle) else None
    if secret and humor._HINT.fullmatch(humor.request_words(move)):  # "Ez nehéz" asks for one, too, but an answer must be judged.
        return not humor.names_answer(secret, sentence)
    if isinstance(game, games.WordGame) and (letter := games.letter_asked(move)):
        if letter == "a":
            return bool(_SAYS_A.search(sentence))
        return any(letter in (said, _LETTER_NAMES.get(fold(said))) for said in re.findall(r"[^\W\d_]+", sentence))
    wanted, common = fold(move).split(), frozenset()
    if asked and (picked := quiz.choice(asked, move)) is not None:
        if (last := quiz.decided(asked, whole, loose=True)) is not None:
            return picked == last
        places = {quiz.choice(asked, f"a {place}") for word in words for start, place in _PLACES.items() if word in (start, start + "at", start + "ra")}
        options, own = [set(fold(option).split()) for option in asked.options], quiz.telling(asked)
        others = {word for i, names in enumerate(own) if i not in (picked, asked.gone) for word in names}
        if places - {picked, asked.gone} or _named(others - _IGNORED, words):
            return False  # More than one is named: the child has to say which.
        if picked in places:
            return True
        common = options[picked] - own[picked] if own[picked] else set.intersection(*options)  # "Király" alone is not "Mátyás király".
        wanted += options[picked]  # "Kínában", passed on as "a harmadik".
    content = [word for word in wanted if word not in _IGNORED and word not in common]
    if content and secret and (wanted in (forms := _forms(secret)) or content in forms) and _said_one(forms, words):
        return True
    if secret and humor._is_noun(secret) and humor._answers(secret, move) and (humor._answers(secret, spoken) or humor._answer_first(secret, spoken)):
        return True  # "A kutyám! Bodri!", passed on as "kutya".
    if not content and secret and fold(move) in humor._QUESTION:  # The note "mi" is also the question "what".
        return bool(re.search(rf"(?:^|[.!?,]\s*|\ba |\bmondtam(?: már)?,? hogy ){fold(move)}\s*(?:[.!,]|$)", sentence)) and not re.search(
            r"\bnem tudom|\bfogalmam|\bmondd", whole)
    if not content:
        return set(fold(move).split()) <= set(words) - humor._QUESTION
    return _named(content if asked else content[-1:], words) or len(content) > 1 and _joined("".join(content), words)  # "Piros biciklim" is not "piros alma".


def half_said(sentence):
    """("row" or "col", index) when the sentence names one direction and no other, else None: "Nem, fent, ahol a kutyám alszik!"."""
    left = _left(quiz.left_of(sentence.lower()))
    words = fold(left).split()
    if not any(re.match(r"oldal|resz|sar[ok]|sor|szel", word) for word in words):
        words = [word for word in words if word not in ("jobb", "fel", "le")]  # "Ma jobb napom van!"
    sides = {side for word in words if (side := games._SIDE.get(word) or games._SIDE.get(re.sub(r"(?:ra|re|ba|be|t)$", "", word)))}
    return sides.pop() if len(sides) == 1 and not remarks.replaces(left) and not any(map(games._MIDDLE.fullmatch, words)) else None


def _forms(item):
    return [fold(form).split() for form in (item["answer"], *item["accept"])]


def _said_one(forms, words):
    """The child said one accepted form of the answer, and the model wrote another: "lámpalázam", passed on as "lámpaláz"."""
    return any(form == words[i:i + len(form)] for form in forms if not _IGNORED.issuperset(form) for i in range(len(words)))


def _left(sentence):
    """What still counts after the last part that only takes back or stops."""
    said = re.findall(r"[^.!?…,;:]+[.!?…,;:]*", sentence)
    for i in range(len(said) - 1, -1, -1):
        words = fold(said[i]).split()
        rest = [word for word in words if not _TAKES_BACK.fullmatch(word)]
        if len(rest) < len(words) and "?" not in said[i] and _BESIDE_IT.issuperset(rest) and any(fold(one) for one in said[:i]):
            return "".join(said[i + 1:])
    return sentence


def _without(pattern, sentence, move):
    """The sentence without such words, unless they are the answer itself: "ne felejts", "kakukkos óra"."""
    answer = fold(move).split()

    def one(found):
        words = fold(found[0]).split()
        own = set(words) <= set(answer) or abs(len("".join(words)) - len("".join(answer))) < 2 and _joined("".join(answer), words)
        return found[0] if own else " "
    return pattern.sub(one, sentence)


def _without_denied_before(sentence, move):
    """The sentence without "kutya nem lehet", and without "kürtős kalács nem lehet" when that is the move."""
    answer = "".join(fold(move).split())
    for found in reversed(list(_DENIED_BEFORE.finditer(sentence))):
        start = found.start()
        while (last := re.search(r"\w{2,}\s+$", sentence[:start])) and fold(last[0]) in answer:
            start = last.start()
        sentence = f"{sentence[:start]} {sentence[found.end():]}"
    return sentence


def name(said, sentence):
    """The word of the sentence that the name means (Hanna, though the model wrote Anna), without its ending, else "". A denied one is refused."""
    from core.kids import listener as who

    wanted = str(said or "").split()[-1:]
    key = fold(wanted[0]) if wanted else ""
    spoken = [(word, clause) for clause in re.split(r"[.,!?;:]+", sentence) for word in re.findall(r"[^\W\d_]+", clause)]
    same = re.compile(rf"{re.escape(key)}(?:[aeo]?t|n[ae]k|(?:v|(\w))[ae]l)?")
    first = next(iter(re.findall(r"[^\W\d_]+", sentence)), "")
    spoken = [pair for pair in spoken if fold(pair[0]) not in who.ORDINARY]

    def like_a_name(word):  # "Már" is a little like Marci, and only the start of the sentence.
        return first_names.is_name(word) or who.inflected(word) and first_names.is_name(who.nominative(word)) or word[0].isupper() and word != first
    found = next((pair for pair in spoken if key and same.fullmatch(fold(pair[0]))), None) \
        or next((pair for pair in spoken if key and like_a_name(pair[0]) and any(_alike(key, fold(form)) for form in (pair[0], who.nominative(pair[0]) if who.inflected(pair[0]) else pair[0]))), None)
    if not found or re.search(rf"\b(?:nem|sem|dehogy)(?: (?:vagyok|en|az?))* {fold(found[0])}\b|\b{fold(found[0])} (?:nem|sem)\b", fold(found[1])):
        return ""
    name = wanted[0][:20] if same.fullmatch(fold(found[0])) else who.nominative(found[0]) if who.inflected(found[0]) else found[0]
    return name[:1].upper() + name[1:]


def renames(name, sentence, before):
    """Whether the sentence clearly gives or corrects the name of a child who has one already: "nem Marci, hanem Mati", "mondtam, hogy Mati",
    "most én, Mati jövök"."""
    words, name, before = fold(sentence), re.escape(fold(name)), re.escape(fold(before))
    return bool(re.search(rf"\b(?:hanem|nevem|hogy|en)(?: az?)? {name}\b|\b{name} (?:jovok|jon(?! (?:haza|ide|el|at|be|fel|vissza|ert)\b))\b|\b{name}(?: vagyok| a nevem|n[ae]k hivnak)\b|\b(?:nem|sem) {before}\b.*\b{name}\b", words)
                or re.fullmatch(rf"(?:nem )?{name}", words))


def age(value, sentence):
    """The age when it is in the sentence as a number and not denied ("nem hat, hanem hét"), else None."""
    from core.kids.listener import numeral

    words = fold(re.sub(r"\bhát\b", " ", sentence.lower())).split()
    words = re.sub(r"\b(?:nem|sem)(?: (?:vagyok|meg|mar|en|is))* \w+", " ", " ".join(words)).split()
    said = {numeral(re.sub(r"eves\w*$", "", word)) for word in words}
    return value if isinstance(value, int) and not isinstance(value, bool) and 2 <= value <= 99 and value in said else None


def _named(wanted, words):
    """Whether one of the wanted words was said, perhaps in two parts."""
    said = [word for word in words if word not in _IGNORED]
    telling = [word for word in said if not _COMMON.fullmatch(word)]
    # Two words may be one that was torn apart, but "kutyám ugat" already begins with a whole one.
    return any(a in said or any(_alike(a, b) for b in (*telling, *(b + c for b, c in zip(telling, telling[1:]) if not b.startswith(a)))) for a in wanted)


def _joined(wanted, words):
    """Whether an answer of several words was written as one."""
    return any(SequenceMatcher(None, wanted, said).ratio() >= 0.8 for said in (*words, *map("".join, zip(words, words[1:]))))


def _cell_said(cell, words, letter_a, held=None):
    """The column and the row in any form: "bé... kettő", "A1-re", "a jobb felsőbe", "középre". held: the half said a turn before (TicTacToe.offered)."""
    words = games.by_the_middle(" ".join(words)).split()
    if {"fole", "folott", "ala", "alatt", "melle", "mellett"}.intersection(words):
        return False  # "B2 fölé", "az X alá": the model has to ask which one is meant.
    if any(games._COLUMN[m[1]] + 3 * games._ROW[m[2]] == cell for m in games._CELL.finditer(" ".join(words))):
        return True
    columns, rows = set(), set()
    for word in words:
        if not held and word in games._COLUMN and (word != "a" or letter_a):  # else the article
            columns.add(games._COLUMN[word])
        stem = re.sub(r"(?:ra|re|ba|be|t)$", "", word)
        if not held:  # "Balra!" "Két kutyám van!": only a direction completes the other half.
            rows |= {games._ROW[form] for form in (word, stem) if form in games._ROW}
        if side := games._SIDE.get(word) or games._SIDE.get(stem):
            (columns if side[0] == "col" else rows).add(side[1])
    if held and not (lines := rows if held[0] == "row" else columns):
        lines.add(held[1])
    if any(map(games._MIDDLE.fullmatch, words)):  # "Fent középen": the middle is what the other word leaves open.
        both = bool(columns) == bool(rows)
        columns, rows = columns | {1} if both or not columns else columns, rows | {1} if both or not rows else rows
    return cell % 3 in columns and cell // 3 in rows


def _alike(a, b):
    """Loosely the same word, so that a slightly misheard answer still counts."""
    from core.kids.listener import numeral

    if a == b:
        return True
    if numeral(a) is not None or numeral(b) is not None:
        return numeral(a) == numeral(b)
    a, b = sorted((humor._sound([a]), humor._sound([b])), key=len)
    if b.startswith(a):
        return b[len(a):] in quiz._ENDINGS or not _OWN.fullmatch(b[len(a):]) and len(b) - len(a) <= (2 if len(a) == 3 else 5) and len(a) >= 3
    return len(a) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8
