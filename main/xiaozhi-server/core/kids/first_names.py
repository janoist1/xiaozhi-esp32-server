"""Which person of the household a heard first name means. A wrong merge of two people is worse than one question."""
import json
from functools import lru_cache

from core import kids
from core.utils.stop_phrases import fold


@lru_cache(maxsize=1)
def _table():
    """({pet name: the full names it stands for}, family names), all folded."""
    try:
        data = json.loads((kids.ASSETS / "names_hu.json").read_text(encoding="utf-8"))
        return {fold(pet): {fold(name) for name in full} for pet, full in data["pet_names"].items()}, {fold(name) for name in data["family_names"]}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}, set()  # kids.names() has logged it.


def is_name(word):
    return fold(word) in kids.names() or fold(word) in _table()[0]


def is_family_name(word):
    return fold(word) in _table()[1]


def _distance(a, b):
    """Letters to change, add or drop."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (x != y))
    return row[-1]


def same(name, other):
    """Whether they are surely forms of one name: "Zsombi" and "Zsombor", "Marci" and "Marcika", but not Panni, who may be Anna or Panna. Only for a
    name that was mentioned: a child who says another name is another child."""
    a, b = sorted((fold(name), fold(other)), key=len)
    pets = _table()[0]
    return a == b or pets.get(a) == {b} or pets.get(b) == {a} or len(a) > 2 and b[len(a):] in ("ka", "ke") and b.startswith(a)


def match(name, known):
    """(the known person the name means, or else the one to ask about). Both are "" for somebody new."""
    key, others, pets = fold(name), {fold(other): other for other in known}, _table()[0]
    if key in others:
        return others[key], ""
    paired = [other for other in others if other in pets.get(key, ()) or key in pets.get(other, ())]
    if len(paired) == 1:
        return others[paired[0]], ""
    if key in pets and not paired:
        return "", ""  # Boti is not Bori, and Andi is not András.
    near = paired or [other for other in others if key in other.split() or _distance(key, other) <= (2 if len(key) >= 6 else 1)]
    return "", others[min(near, key=lambda other: _distance(key, other))] if near else ""
