"""Being told to go to sleep: alone, and by name in the middle of other talk."""
import pytest

from core.utils.exit_phrases import is_exit_phrase, is_sleep_order


@pytest.mark.parametrize("text", [
    "Csinált valamit, mert akar csinálni ilyen sakkot, de valóban egy Mikrobi aludjál és ha neked jön a futár, két nap alatt itt van.",
    "Szia, indulsz? Szia, rég láttalak. Menj aludni Robi.", "Jó volt. Mikrobi, menjél aludni! Hol a kabátom?", "Meghallod? Menj aludni, Mikrobi.",
    "Robi, most már menj szépen aludni, jó?", "Na jó, Robi, akkor most aludj, holnap folytatjuk.", "Mik Robi, pihenj le, mert késő van."])
def test_by_name_anywhere(text):
    assert is_sleep_order(text) and not is_exit_phrase(text)


@pytest.mark.parametrize("text", [
    "Robi, ne aludj!", "Ne aludj, Robi!", "Alszol, Robi?", "Mikrobi, aludj?", "Mikrobinak mondtam, hogy aludjon.", "Robi, a baba menjen aludni!", "Menj aludni, Peti! Hol a kabátom?",
    "Robi, mesélj, és utána menj aludni!", "Mondtam a Petinek, hogy aludjon.", "Robi, tudsz aludni?", "Mikrobi, a maci aludjon a táskán!", ""])
def test_not_for_him_or_not_now(text):
    assert not is_sleep_order(text)
