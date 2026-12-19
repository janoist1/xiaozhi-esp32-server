import pytest

from core.utils.exit_phrases import is_exit_phrase, is_greeting_only


@pytest.mark.parametrize(
    "text",
    [
        "pihenj le",
        "menj pihenni",
        "Robi, menj aludni kérlek",
        "ne figyelj",
        "ne figyelj tovább",
        "most már ne figyelj",
        "Mondom hogy ne figyelj Robi",
        "ne figyelj rám",
        "aludj",
        "menj aludni",
        "pihenj",
        "elég",
        "elég lesz",
        "köszi, ennyi",
        "kösz, ennyi",
        "ennyi volt",
        "ennyi",
        "szia",
        "szia Robi",
        "viszlát",
        "jó éjt",
        "jó éjszakát",
        "kapcsolj ki",
        "kapcsold ki magad",
        "hagyj békén",
        "ne zavarj",
        "lépj ki",
        "lépjél ki",
        "Lépjél ki figyelő üzemmódból",
        "most ne figyelj",
        "befejeztük",
        "csá",
        "kosz, ennyi",
        "VISZLAT!",
        " jo  ejt, Mikrobi. ",
        "Lepjel ki figyelo uzemmodbol",
        "Figyelj Robi, kérlek, most már ne figyelj tovább!",
        "Na, jó, akkor pihenj, légyszi.",
        "Oké, jó éjszakát, köszönöm!",
        "Robi, ne\tfigyelj rám, koszi!",
    ],
)
def test_exit_phrase(text):
    assert is_exit_phrase(text)
    assert not is_exit_phrase(text + "?")


@pytest.mark.parametrize(
    "text",
    [
        "elég jó",
        "a macska aludjon",
        "aludj jól, cica",
        "kész a rajz, nézd",
        "kész",
        "Kész!",
        "szia, mesélsz egy mesét",
        "ne figyelj oda",
        "figyelj!",
        "figyelj Robi",
        "ne figyelj oda rá, hanem mesélj",
        "elég jó volt a mese",
        "kész vagyok a házival",
        "szia, hogy vagy?",
        "aludni szeretnék, mesélj egy esti mesét",
        "mit csinálsz ha alszol",
        "pihenj egy kicsit és utána mesélj",
        "kapcsold ki a lámpát",
        "ki kell kapcsolni a tévét?",
        "",
        "ennyi az egész?",
        "Kész?  ",
        "Robi, aludj？",
        "  ...  ",
        "jó",
        "köszi Robi",
        "nefigyelj",
        "azt mondta, hogy ne figyelj",
        "szia, hogy vagy",
    ],
)
def test_other_utterance(text):
    assert not is_exit_phrase(text)


@pytest.mark.parametrize("text", ["szia", "Szia Robi!", "csá", "jó szia"])
def test_greeting_only(text):
    assert is_greeting_only(text)


@pytest.mark.parametrize("text", ["viszlát", "ne figyelj", "köszi, ennyi", "szia, ennyi volt"])
def test_not_greeting_only(text):
    assert not is_greeting_only(text)
