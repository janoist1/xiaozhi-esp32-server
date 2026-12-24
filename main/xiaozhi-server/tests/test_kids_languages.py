"""English and German rounds of the children's modes. No provider, robot or network."""
import json
import random
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core import kids
from core.admin import kids as admin
from core.kids import games, languages, lines, library, listener as who, modes
from core.providers.tts import engines
from core.utils import foreign_speech, humor
from core.utils.tts_cache import PhraseCache
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_modes import ask, checked, conn, live, play, shown  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)
from tests.test_tts_multi import _import

azure = _import("core.providers.tts.azure")  # Works without data/.config.yaml.
ANDREW = "en-US-AndrewMultilingualNeural"
ROUNDS = library._load(library.KINDS["language"])["items"]


def fresh(rid="en01", seed=1):
    lesson = next(r for r in ROUNDS if r["id"] == rid)
    band = next(b for b in kids.data()["bands"] if b["id"] == lesson["band"])
    with patch.object(languages.played, "draw", return_value=(lesson, lambda: None)):
        move, _ = games.start(SimpleNamespace(), games.Request(band=band, wanted=f"language:{lesson['lang']}"), False, rng=random.Random(seed))
    return move


def say(game, text):
    return games.route(game, text, rng=random.Random(2))


@pytest.fixture
def speaking(conn):  # noqa: F811
    conn.tts = SimpleNamespace(speaks_foreign=lambda: True)
    return conn


# --- Requests ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, wanted", [
    ("Tanuljunk angolul!", "language:en"), ("Szeretnék németül tanulni.", "language:de"), ("Angolozzunk egy kicsit!", "language:en"),
    ("Taníts nekem német szavakat!", "language:de"), ("Kérek egy angol szót!", "language:en"), ("Tanuljunk nyelveket!", "language"),
    ("Tanuljunk idegen nyelvet!", "language"), ("Segíts az angol háziban!", None), ("Tanuljunk angol igeidőket a dolgozatra!", None),
    ("Ne tanuljunk angolul!", None), ("Hogy van angolul a kutya?", None), ("Tudsz angolul?", None), ("Tanuljunk matekot!", None),
    ("Az angol tanárom kedves.", None)])
def test_requested(text, wanted):
    assert languages.requested(text) == wanted


@pytest.mark.parametrize("text, lang", [("Angolul!", "en"), ("Németül!", "de"), ("Angolul szeretnék!", "en"), ("Jó, akkor most németül, Robi!", "de")])
def test_a_bare_language_starts_the_round(speaking, text, lang):
    speaking.kids_asked = True
    plan = ask(speaking, text)
    assert plan.move.action == "game" and plan.move.game.wanted == f"language:{lang}"


@pytest.mark.parametrize("text", ["Hogy mondják angolul?", "Angolul beszélsz?", "Mondd angolul, hogy kutya!", "Angolul?", "Ne angolul!", "Az angol.", "Angolul tanulok a suliban."])
def test_talk_about_a_language_starts_nothing(speaking, text):
    speaking.kids_asked = True
    assert ask(speaking, text).move.action == "ordinary"


def test_a_bare_language_may_answer_something_else(speaking):
    speaking.kids_asked = True
    said = lambda role, content: SimpleNamespace(role=role, content=content)  # noqa: E731
    for last, action in (("Milyen nyelven énekeljek?", "ordinary"), ("Melyik nyelven mondjam a mesét?", "ordinary"), ("Szia! Mit szeretnél csinálni?", "game"), ("A kutya ugat.", "game")):
        speaking.active_riddle, speaking.dialogue.dialogue = None, [said("assistant", "Hány éves vagy?"), said("user", "Nyolc."), said("assistant", last)]
        assert ask(speaking, "Angolul!").move.action == action, last
    speaking.dialogue.dialogue = []
    for open_ in ("lesson", "story_active"):
        with patch.object(speaking, open_, True):
            assert modes.route(speaking, "Angolul!", None, humor.RiddleMove("ordinary")).move.action == "ordinary", open_
    speaking.active_riddle = SimpleNamespace(expired=True)
    assert languages.bare(speaking, "Angolul!") == "language:en"
    speaking.active_riddle = SimpleNamespace(expired=False, kind="word", over=False)
    assert languages.bare(speaking, "Angolul!") is None


def test_ordinary_lesson_without_a_fitting_voice_and_for_adults(conn, speaking):  # noqa: F811
    assert ask(speaking, "Tanuljunk angolul, nyolc éves vagyok!").move.action == "game"
    assert ask(speaking, "Tanuljunk angolul, negyven éves vagyok!").move.action == "ordinary"
    speaking.lesson = object()
    assert ask(speaking, "Tanuljunk angolul!").move.action == "ordinary"
    speaking.lesson, speaking.tts = None, SimpleNamespace()
    assert ask(speaking, "Tanuljunk angolul, nyolc éves vagyok!").move.action == "ordinary"


def test_age_then_language_are_asked_once(speaking):
    assert ask(speaking, "Tanuljunk nyelveket!").move.action == "ask_age"
    plan = ask(speaking, "Nyolc éves vagyok.")
    move, commit = games.start(speaking, plan.move.game, False)
    assert commit is None and move.text == "Angolul vagy németül tanuljunk?"
    speaking.active_riddle = move.game
    plan = ask(speaking, "Németül!")
    assert plan.move.game.wanted == "language:de" and plan.move.game.band["id"] == "7-9"
    speaking.active_riddle = None
    assert ask(speaking, "Tanuljunk nyelveket!").move.game.wanted == "language:de"


def test_language_is_stored_only_with_a_sure_child(tmp_path):
    from plugins_func.functions import family_core

    services = SimpleNamespace(family=family_core.FamilyStore(str(tmp_path / "family.json")))
    child = who.Listener(household="home", name="Peti", certain=True, person=who.Person("Peti"), age=8, source=who.FAMILY)
    services.family.remember("home", "Peti", age=8, source=family_core.INTRODUCED)
    here = SimpleNamespace()
    with patch.object(languages, "allowed", return_value=True):
        languages.save(here, services, "language:de", who.replace(child, certain=False))
        assert family_core.LANGUAGE not in services.family.members("home")[0]
        languages.save(here, services, "language:de", child)
        later = SimpleNamespace()
        assert languages.resolve(later, services, "language", child) == "language:de"
        assert languages.resolve(later, services, "language:en", child) == "language:en"
        assert languages.resolve(later, services, "language", who.replace(child, certain=False)) == "language"
        languages.save(here, services, "language:en", who.replace(child, name="Anna", profile={"name": "Anna"}))
        languages.save(here, services, "language:en", who.replace(child, name="Zsófi"))
    members = {m["name"]: m for m in services.family.members("home")}
    assert set(members) == {"Peti", "Anna"} and members["Peti"]["age"] == 8 and members["Anna"][family_core.LANGUAGE] == "en"
    services.family.replace_member("home", "Peti", dict(name="Peti", age=8, facts=[]))
    assert services.family.members("home")[0][family_core.LANGUAGE] == "de"
    assert "de" not in family_core.describe(members["Peti"]).split()


# --- A round -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rid", [r["id"] for r in ROUNDS])
def test_every_round_can_be_won_and_lost(rid):
    move = fresh(rid)
    assert move.action == "game" and all(w["say"] in move.text and w.get("plural", "") in move.text for w in move.game.lesson["words"])
    game = move.game
    for turn in range(3):
        asked = game.asked
        for index, option in enumerate(asked.options):  # Each choice is understood, by position or by its meaning.
            answer = ("Az első", "A második", "A harmadik")[index] if game.backwards else option
            assert languages.quiz.choice(asked, answer) == index, (rid, option)
            assert say(game, answer).action == ("game_right" if option == asked.item["answer"] else "game_wrong"), (rid, option)
        if not game.backwards:
            for form in asked.item["accept"]:
                assert asked.options[languages.quiz.choice(asked, form)] == asked.item["answer"], (rid, form)
        right = asked.options.index(asked.item["answer"])
        move = say(game, ("Az első", "A második", "A harmadik")[right])
        assert move.action == "game_right", rid
        game = move.game
    assert game.over and "Mind a hármat" in move.text
    lost = say(say(fresh(rid).game, "Nem tudom").game, "Nem tudom")
    assert lost.action == "game_missed" and lost.game.at == 2


def test_wrong_answer_unclear_answer_and_the_end():
    game = fresh().game
    wrong = next(o for o in game.asked.options if o != game.asked.item["answer"])
    move = say(game, wrong)
    assert move.action == "game_wrong" and wrong not in move.text.lower()
    again = say(move.game, wrong)
    assert again.action == "game_unclear" and not again.talk and again.text.startswith(tuple(lines.catalog()["quiz.tried"]))
    assert say(move.game, next(o for o in game.asked.options if o not in (wrong, game.asked.item["answer"]))).action == "game_missed"
    unclear = say(game, "Deathl.")
    assert unclear.action == "game_unclear" and unclear.game.unclear == 1 and unclear.talk
    assert say(game, "Hány óra van?").action == "ordinary" and say(game, "Hány óra van?").talk and say(game, "Várj!").action == "game_wait"
    assert say(game, "Elég!").action == "game_end" and say(game, "Kérek egy viccet!").action == "tell_joke"
    assert say(game, "Inkább németül!").game.wanted == "language:de"
    assert "azaz" in say(game, "Mondd újra!").text


def test_after_the_round():
    over = languages.replace(fresh("de01").game, over=True)
    assert say(over, "Igen!").game.wanted == "language:de" and say(over, "Nem.").action == "game_end"
    assert say(over, "Milyen idő lesz?").action == "ordinary"


# --- Pronunciation -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rid", [r["id"] for r in ROUNDS])
def test_only_the_foreign_parts_are_marked(rid):
    """No Hungarian word of a reply may look like a foreign one ("a hat")."""
    move = fresh(rid)
    locale, phrases = languages.speech(move.game)
    marked = [c.strip(" ,.?!") for lang, c in foreign_speech.split(move.text, (locale, phrases), "hu-HU") if lang == locale]
    words = move.game.lesson["words"]
    taught = [p for w in words for p in (w["say"], w.get("plural")) if p]
    assert marked == taught + [w["say"] for w in words] + [move.game.asked.item["question"]]
    hungarian = " ".join([move.game.lesson["topic"], *(t for w in words for t in (w["means"], *w["accept"]))])
    assert not foreign_speech._pattern(phrases).search(hungarian)


def test_ssml_is_flat_and_only_for_multilingual_voices():
    engine = engines.AzureEngine("azure", {"api_key": "k", "rate": 8, "pitch": 22})
    style = {"foreign": ("en-US", ("dog", "cat"))}
    ssml = engine.ssml_text("Mit jelent az, hogy dog, cat?", ANDREW, style)
    tone = "<prosody rate='+8%' pitch='+22%'>"
    assert f"<lang xml:lang='hu-HU'>{tone}Mit jelent az, hogy </prosody></lang><lang xml:lang='en-US'>{tone}dog, </prosody></lang>" in ssml
    assert not re.search(r"<prosody[^>]*>[^<]*<lang", ssml)
    plain = engine.ssml_text("Mit jelent az, hogy dog?", ANDREW, {})
    assert engine.ssml_text("Mit jelent az, hogy dog?", "hu-HU-NoemiNeural", style) == engine.ssml_text("Mit jelent az, hogy dog?", "hu-HU-NoemiNeural", {})
    assert plain.count("<lang") == 1 and "en-US'>" not in plain.split("<voice")[1].split(">", 1)[1]


def test_marks_belong_to_one_turn_and_to_the_cache_key():
    here = SimpleNamespace(foreign_speech=("s1", "en-US", ("dog", "cat")))
    assert foreign_speech.of_turn(here, "s1", "Mit jelent az, hogy dog") == ("en-US", ("dog",))
    assert foreign_speech.of_turn(here, "s2", "dog") is None and foreign_speech.of_turn(here, "s1", "dogok") is None
    assert foreign_speech.of_turn(SimpleNamespace(), "s1", "dog") is None
    key = lambda style: PhraseCache.key("azure", ANDREW, style, 24000, "dog")  # noqa: E731
    assert key({}) != key({"foreign": ("en-US", ("dog",))}) != key({"foreign": ("de-DE", ("dog",))})


def test_only_a_multilingual_voice_changes_the_request():
    """Another voice keeps its plain request and its cache key; a story pause survives next to foreign words."""
    multi = _import("core.providers.tts.multi")
    for voice, marked in ((ANDREW, True), ("hu-HU-NoemiNeural", False)):
        tts, seen = multi.TTSProvider.__new__(multi.TTSProvider), []
        tts.conn = SimpleNamespace(foreign_speech=("s1", "en-US", ("dog",)), sentence_id="s1", client_abort=False)
        tts.current_sentence_id, tts._down_until, tts.cache = "s1", {}, PhraseCache({"enabled": False})
        tts.robot_fx_cfg = None
        engine = engines.AzureEngine("azure", {"api_key": "k"})
        engine.stream = lambda text, v, style, rate: seen.append(style) or iter([b"xx"])
        tts.engines = {"azure": engine}
        with patch.object(tts, "chain", return_value=[("azure", voice)]), patch.object(tts, "style", return_value={}), \
                patch.object(tts, "device_id", return_value="d"), patch.object(tts, "_record"), patch.object(tts, "_log"):
            list(tts._post("dog, azaz kutya", 24000).iter_content())
            assert tts.speaks_foreign() is marked
        assert seen == [{"foreign": ("en-US", ("dog",))} if marked else {}]
    ssml = engines.AzureEngine("azure", {"api_key": "k"}).ssml_text("dog", ANDREW, {"foreign": ("en-US", ("dog",)), "pause_ms": 900})
    assert "</lang><break time='900ms'/></voice>" in ssml


def test_history_of_a_newer_server_is_kept(tmp_path):
    path = tmp_path / "kids_played.json"
    path.write_text(json.dumps({"d": {"quiz": ["q001"], "something_new": ["x1"]}}))
    humor._history.cache_clear()
    humor._remember(path, "d", "quiz", "q002", 150)
    assert json.loads(path.read_text())["d"] == {"quiz": ["q001", "q002"], "something_new": ["x1"]}


def test_old_azure_provider_marks_too():
    tts = azure.TTSProvider.__new__(azure.TTSProvider)
    tts.voice, tts.voice_lang, tts.xml_lang, tts.rate, tts.pitch = ANDREW, "en-US", "hu-HU", 0, 0
    tts.conn, tts.current_sentence_id = SimpleNamespace(foreign_speech=("s1", "de-DE", ("der Hund",))), "s1"
    assert "<lang xml:lang='de-DE'>der Hund</lang>" in tts._ssml("Mit jelent az, hogy der Hund")
    tts.current_sentence_id = "s2"
    assert "de-DE" not in tts._ssml("Mit jelent az, hogy der Hund")


# --- Whole turns, board, data and admin ------------------------------------------------------------------------------------

def test_whole_turn_on_the_board(live, monkeypatch):  # noqa: F811
    real, b = live
    b.subscribe()
    real.tts.speaks_foreign = lambda: True
    said = []
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: said.append(content_detail)
    monkeypatch.setattr(languages.library, "active", lambda kind: [r for r in ROUNDS if r["id"] == "en07"] if kind == "language" else [])
    real.chat("Tanuljunk angolul, nyolc éves vagyok!")
    assert "Három új angol szó jön, a téma: a testünk!" in said[-1] and real.foreign_speech[:2] == (real.sentence_id, "en-US")
    assert "azaz" not in shown(b) and "hand" not in shown(b)  # Nothing before the voice.
    play(real)
    for _ in range(3):
        game = real.active_riddle
        assert isinstance(game, languages.Round) and '"choices"' in shown(b) and "**" not in shown(b)
        real.chat(game.asked.item["answer"])
        play(real)
    assert "Mind a hármat" in said[-1] and "**hand**: kéz" in shown(b)
    real.chat("Nem, köszönöm.")
    assert real.active_riddle is None and real.foreign_speech is None


def test_data_rules():
    data = library._load(library.KINDS["language"])
    for lang in data["languages"]:
        for band in kids.data()["bands"]:
            assert sum(r["lang"] == lang and r["band"] == band["id"] for r in data["items"]) >= 5
    noun = next(r for r in data["items"] if r["id"] == "de01")
    for change in (dict(say="Hund"), dict(say="der Hund!"), dict(plural="der Hunde"), dict(means=noun["words"][1]["means"])):
        broken = json.loads(json.dumps(data))
        next(r for r in broken["items"] if r["id"] == "de01")["words"][0].update(change)
        with pytest.raises(ValueError):
            library.validate("language", broken)


def test_admin_lists_and_names_the_rounds():
    rows = admin.items(None, {"mode": "language", "band": "4-6"})
    assert {r["language"] for r in rows} == {"angol", "német"} and all(len(r["words"]) == 3 for r in rows)
    lesson, found = ROUNDS[0], {}
    for move in ("game", "game_right", "game_wait"):
        admin._session(dict(session_id="s", id="1", ts="t", household="home", user="", kids=dict(mode="language", item=lesson["id"], move=move)),
                       {lesson["id"]: lesson}, found)
    assert list(found.values())[0]["items"] == ["Angol, en01: állatok, jó válasz", "Angol, en01: állatok"]


def test_history_marks_the_mode(speaking):
    game = fresh().game
    with patch.object(modes.turn_record, "kids") as noted:
        modes.note_riddle(speaking, "s", modes.Plan(humor.RiddleMove("game_right", game=game)), humor.RiddleMove("game_right", game=game), game.lesson)
    assert noted.call_args[0][2]["mode"] == "language"


def test_every_round_passed_its_check():
    assert len(library.active("language")) == len(ROUNDS)
