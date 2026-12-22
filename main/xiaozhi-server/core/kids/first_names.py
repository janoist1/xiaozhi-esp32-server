"""Which person of the household a heard first name means. A wrong merge of two people is worse than one question."""
from core import kids
from core.utils.stop_phrases import fold

_PET_ENDINGS = ("cska", "cske", "csi", "ka", "ke", "ko", "ci", "us", "i")  # Zsófika, Zsombi


def _stems(key, shortest):
    return [key[:-len(end)] for end in _PET_ENDINGS if key.endswith(end) and len(key) - len(end) >= shortest]


def _distance(a, b):
    """Letters to change, add or drop."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (x != y))
    return row[-1]


def is_name(word):
    """A common first name or a pet form of one: "Zsombor", "Zsombi"."""
    key, common = fold(word), kids.names()
    return key in common or any(name.startswith(stem) for stem in _stems(key, 3) for name in common)


def _same(key, other):
    """The same name, slightly misheard, cut or as a pet name."""
    short, long = sorted((key, other), key=len)
    return (len(short) >= 3 and long.startswith(short) and len(long) - len(short) <= 2 or len(long) >= 4 and _distance(key, other) == 1
            or any(other.startswith(stem) for stem in _stems(key, 4)))


def _perhaps(key, other):
    """Near enough to ask."""
    short, long = sorted((key, other), key=len)
    return (key in other.split() or len(short) >= 3 and long.startswith(short) or _distance(key, other) <= (2 if len(long) >= 5 else 1)
            or any(b.startswith(stem) for a, b in ((key, other), (other, key)) for stem in _stems(a, 3)))


def match(name, known):
    """(the known person the name means, or else the one to ask about). Both are "" for somebody new."""
    key, others = fold(name), {fold(other): other for other in known}
    if key in others:
        return others[key], ""
    same = [other for other in others if _same(key, other)]
    near = same + [other for other in others if other not in same and _perhaps(key, other)]
    if len(near) == 1 and same and key not in kids.names():
        return others[same[0]], ""
    return "", others[min(near, key=lambda other: (other not in same, _distance(key, other)))] if near else ""
