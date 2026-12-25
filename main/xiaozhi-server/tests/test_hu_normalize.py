"""Hungarian TTS text normalizer (core/utils/hu_normalize.py): numbers, dates, times, lines, units."""
import pytest

from core.utils.hu_normalize import attach, day_words, normalize, number_words, ordinal_words


@pytest.mark.parametrize("n, words", [
    (0, "nulla"), (1, "egy"), (2, "kettő"), (10, "tíz"), (11, "tizenegy"), (12, "tizenkettő"), (20, "húsz"),
    (25, "huszonöt"), (99, "kilencvenkilenc"), (100, "száz"), (200, "kétszáz"), (350, "háromszázötven"),
    (1000, "ezer"), (1500, "ezerötszáz"), (2000, "kétezer"), (2026, "kétezer-huszonhat"),
    (1_500_000, "egymillió-ötszázezer"), (-3, "mínusz három"),
])
def test_cardinals(n, words):
    assert number_words(n) == words


def test_attributive_two():
    assert number_words(2, attributive=True) == "két"
    assert number_words(12, attributive=True) == "tizenkét"
    assert number_words(222) == "kétszázhuszonkettő"


def test_large_cardinals_are_read_digit_by_digit():
    n = 1_000_000_000_000_002
    words = "egy " + "nulla " * 14 + "kettő"
    assert number_words(n) == words
    assert number_words(-n) == "mínusz " + words


@pytest.mark.parametrize("n, words", [(1, "első"), (2, "második"), (3, "harmadik"), (12, "tizenkettedik"),
                                      (13, "tizenharmadik"), (21, "huszonegyedik"), (100, "századik")])
def test_ordinals(n, words):
    assert ordinal_words(n) == words


@pytest.mark.parametrize("n, words", [(1, "elseje"), (2, "másodika"), (5, "ötödike"), (21, "huszonegyedike"),
                                      (30, "harmincadika")])
def test_days(n, words):
    assert day_words(n) == words


@pytest.mark.parametrize("word, suffix, out", [
    ("tizenkettő", "es", "tizenkettes"), ("három", "kor", "háromkor"), ("három", "as", "hármas"),
    ("hét", "es", "hetes"), ("ezer", "et", "ezret"), ("óra", "tól", "órától"), ("nulla", "s", "nullás"),
    ("kettő", "t", "kettőt"), ("elseje", "ig", "elsejéig"),
])
def test_attach(word, suffix, out):
    assert attach(word, suffix) == out


@pytest.mark.parametrize("text, spoken", [
    ("A 12-es busz 3 perc múlva indul, utána 14:25-kor jön a következő.",
     "A tizenkettes busz három perc múlva indul, utána tizennégy óra huszonötkor jön a következő."),
    ("Ma 2026. december 21. van, hétfő.", "Ma kétezer-huszonhat december huszonegyedike van, hétfő."),
    ("Kint -3,5 °C van.", "Kint mínusz három és fél fok van."),
    ("A bolt 8:00-tól 20:30-ig van nyitva, a jegy 1 500 Ft.",
     "A bolt nyolc órától húsz óra harmincig van nyitva, a jegy ezerötszáz forint."),
    ("Március 15-én és december 1-jén.", "Március tizenötödikén és december elsején."),
    ("Az M2-es metró és a 7E busz.", "Az em kettes metró és a hét é busz."),
    ("2 és 3, 2 alma, 50%-kal, 3. emelet, XIII. kerület",
     "kettő és három, két alma, ötven százalékkal, harmadik emelet, tizenharmadik kerület"),
    ("Bástyával a6-ra lépek, honnan: e1-ről vagy h2-ről? Gyalog e4.", "Bástyával á hatra lépek, honnan: é egyről vagy há kettőről? Gyalog é négy."),
    ("Kb. 2,75 kg", "Körülbelül két egész hetvenöt század kilogramm"),
    ("Wesselényi u.-tól", "Wesselényi utcától"),
    ("2026-12-21-én", "kétezer-huszonhat december huszonegyedikén"),
    ("A 4-es és a 6-os villamos 22:47-kor indul.", "A négyes és a hatos villamos huszonkét óra negyvenhétkor indul."),
])
def test_sentences(text, spoken):
    assert normalize(text) == spoken


def test_plain_text_untouched():
    for text in ("Szia! Mikrobi vagyok, miben segíthetek?", "", "Egyszer volt, hol nem volt."):
        assert normalize(text) == text
    assert not any(ch.isdigit() for ch in normalize("1 2 3 10 100 1000 2,5 3:15 4. 5-ös 6%"))
