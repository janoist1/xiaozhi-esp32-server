"""Run from the checkout with python3 -m unittest tests/test_asr_turn_end.py."""
import sys
import unittest
from pathlib import Path

from tests.ai_robot_paths import load_module

load_module("asr_turn_end", "turn_end")
from turn_end import LIMITS, WAITS, classify, tuned, turn_end_wait


class HungarianTurnEndTests(unittest.TestCase):
    def assert_kind(self, kind, examples):
        for text in examples:
            with self.subTest(text=text):
                self.assertEqual(classify(text), kind)

    def assert_both_forms(self, kind, examples):
        """As a raw partial, and with the capital and the full stop of a final piece."""
        self.assert_kind(kind, [form for text in examples for form in (text, text[0].upper() + text[1:] + ".")])

    def test_vagy_as_you_are(self):
        self.assert_both_forms("complete", ["robi hány éves vagy", "hogy vagy", "szia robi hogy vagy", "jól vagy", "ott vagy", "ki vagy", "te nagyon okos vagy", "hol vagy"])
        self.assert_both_forms("incomplete", ["a kutya vagy", "kéket kérek vagy", "vagy", "mit kérsz almát körtét vagy", "robi vagy"])

    def test_usual_beginnings(self):
        self.assert_both_forms("incomplete", ["nekem van", "és utána", "és akkor", "elmentünk a boltba és akkor", "képzeld", "képzeld el", "robi képzeld", "tudod mi történt",
                                              "az úgy volt", "mesélj nekem", "tudsz", "robi tudsz", "talán", "hát talán", "kapcsold le", "kapcsold fel"])
        self.assert_both_forms("complete", ["mit tudsz", "angolul tudsz", "ott van", "itt van", "ülj le", "utána", "mi történt", "a kutya talán", "nekem van kutyám", "mesélj nekem mesét"])
        self.assert_kind("complete", ["Tudod, mi történt?", "Tudsz?"])
        self.assert_kind("command", ["Kapcsold le a lámpát!"])

    def test_say_it_again_is_a_command(self):
        texts = ["mondd újra", "mondd el még egyszer", "ismételd meg", "robi mondd még egyszer kérlek", "mondd el újra"]
        self.assert_both_forms("command", texts)
        for situation in ("quiz", "riddle", "game"):
            self.assertEqual({turn_end_wait(text, situation)[0] for text in texts}, {600})
        self.assert_both_forms("complete", ["mondd újra a mesét a rókáról", "még egyszer"])

    def test_waiting_and_doing_something(self):
        self.assert_both_forms("thinking", ["várj megszámolom", "várj számolok", "várj megkérdezem anyát", "várjál csak megnézem a könyvet", "nem várj még számolom"])
        self.assert_kind("thinking", ["Várj, megszámolom!", "Robi, várj, megkérdezem anyát."])
        self.assert_both_forms("complete", ["várj megszámolom három", "várj megszámolom öt", "várj megnézem hat", "megszámolom", "ne várj számolok", "várj a kutya"])

    def test_ordinary_talk_that_tells_something_may_go_on(self):
        telling = ["tegnap este esett", "apa vett nekem", "a barátom azt mondta", "éhes vagyok", "robi tegnap elestem", "mi elmentünk a parkba", "anya azt mondta gyere", "a tej kifolyt",
                   "tudod tegnap elestem", "nem szeretem a spenótot", "hat éves vagyok", "a papagáj beszél", "egy nagy zöld béka"]
        order = ["mesélj egy mesét", "akkor játsszunk valamit", "kérek egy viccet", "szeretnék játszani", "rajzolj egy lovat", "legyél kedves", "gyere ide"]
        over = ["hány óra van", "a busz mikor jön", "mi ez", "hogy hívnak", "robi hogy vagy", "mesélj", "játsszunk", "szia", "köszönöm szépen", "igen", "nem tudom", "jó éjszakát robi", "még egyszer"]
        for texts, expected in ((telling, (1600, "telling")), (order, (1200, "order")), (over, (900, "complete"))):
            for text in texts:
                for form in (text, text[0].upper() + text[1:] + "."):
                    with self.subTest(form):
                        self.assertEqual(turn_end_wait(form), expected)
        for text in ("Tudsz énekelni?", "Esik az eső?", "Tegnap elestem. Tudod?"):
            self.assertEqual(turn_end_wait(text), (900, "complete"), text)
        self.assertEqual(turn_end_wait("Szia! Tegnap elestem."), (1600, "telling"))
        for situation in ("yes_no", "quiz", "riddle", "tale"):  # Only ordinary talk is split.
            self.assertEqual(turn_end_wait("tegnap elestem", situation), (WAITS[situation], "complete"))
        self.assertEqual(turn_end_wait("tegnap elestem", waits={**WAITS, "telling": 700}), (900, "telling"))  # Never less than ordinary talk.

    def test_the_last_clause_and_a_short_reaction_decide(self):
        order = ["Holnap dolgozatot írok, segíts tanulni.", "Megijedtem, mondj valami jót.", "Fáradt vagyok, kérek egy mesét.", "Mesélj arról, ami tegnap történt.",
                 "Kérek egy mesét, ami szól egy sárkányról.", "Rajzolj egy házat, egy fát."]
        over = ["Elfelejtettem, mennyi az idő.", "Hogy hívnak.", "Szuper.", "Na jó.", "Hű, de jó!", "Naná.", "Ez tök jó.", "Nem értem.", "Szuper, Robi."]
        telling = ["Hogy őszinte legyek, nem szeretem az iskolát.", "Hiába kérem, anya mindig nemet mond.", "Új biciklit kaptam.", "Az új cipőm piros.", "Olaj ment a ruhámra.", "Szép kutyát láttam.",
                   "Jó volt az oviban.", "Amikor kicsi voltam, féltem.", "Megijedtem, mert dörgött.", "Anya azt mondta, gyere haza.", "Apa rám szólt, hogy fejezzem be.", "Figyelj, tegnap elestem."]
        for texts, expected in ((telling, (1600, "telling")), (order, (1200, "order")), (over, (900, "complete"))):
            for text in texts:
                for form in (text, text.lower().rstrip(".!")):
                    with self.subTest(form):
                        self.assertEqual(turn_end_wait(form), expected)

    def test_a_beginning_without_a_comma(self):
        """Azure often writes no comma in short speech: every sentence counts the same with and without them."""
        only_when_or_who = ["Képzeld, tegnap.", "Képzeld el, tegnap.", "Képzeld el, hogy tegnap.", "Képzeld, a kutyám.", "Képzeld, anya.", "Nézd, ma az oviban.", "Hallgass ide, tegnap.",
                            "Tegnap.", "Ma az oviban.", "Tegnap este.", "A nagymamám.", "Figyelj, tegnap az oviban.", "Múlt héten.", "Egy nap az erdőben."]
        telling = ["Képzeld, tegnap elestem a biciklivel.", "Figyelj, tegnap láttam egy sünit.", "Tudod, tegnap elestem.", "Hallod, a kutyám beteg.", "Várj, a tesómnak vérzik az orra!", "Anya jön.", "Tegnap volt ebéd.",
                   "Este volt a hold.", "Hiába kérem, anya mindig nemet mond.", "Hogy őszinte legyek, nem szeretem.", "Mikor hazaértem, ott volt a nagyi."]
        order = ["Figyelj, mesélj valamit.", "Nézd meg az időt.", "Na figyelj, játsszunk valamit.", "Holnap dolgozatot írok, segíts tanulni.", "Megijedtem, mondj valami jót.",
                 "Fáradt vagyok, kérek egy mesét."]
        over = ["Nézd a kutyát.", "Képzeld el, hogy sárkány vagy.", "Hallod, mennyi az idő."]
        for texts, expected in ((only_when_or_who, (1800, "incomplete")), (telling, (1600, "telling")), (order, (1200, "order")), (over, (900, "complete"))):
            for text in texts:
                for form in (text, text.replace(",", ""), text.replace(",", "").lower().rstrip(".!")):
                    with self.subTest(form):
                        self.assertEqual(turn_end_wait(form), expected)
        self.assertEqual([turn_end_wait(text)[0] for text in ("A békát!", "A huszadik.", "Várj egy kicsit!", "Várj meg!")], [1600, 1600, 4500, 900])
        self.assertEqual(turn_end_wait("Tegnap.", settled="asked"), (900, "complete"))
        self.assertEqual(turn_end_wait("Tegnap elestem.", settled="asked"), (1600, "telling"))
        for situation in ("quiz", "riddle", "lesson", "tale", "yes_no"):  # There "A kutya." is an answer.
            self.assertEqual(turn_end_wait("A kutya.", situation), (WAITS[situation], "complete"))

    def test_an_order_without_its_object(self):
        """Azure drops a lone article at the end, so "Tedd fel a ..." comes as "Tedd fel."."""
        half = ["Tedd fel.", "Tedd rá.", "Rakd fel.", "Vedd le.", "Varázsolj.", "Rajzolj.", "Rajzolj nekem.", "Mutasd.", "Mutasd meg.", "Játszd le.", "Keresd meg.", "Indítsd el.", "Állítsd be.",
                "Írd le.", "Jegyezd meg.", "Kérdezd meg.", "Küldd el.", "Tedd fel a táskára.", "Tedd fel Viola táskájára.", "A táskára tedd fel.", "Varázsolj a táskára.", "Robi, tedd fel.", "Na akkor tedd fel."]
        for text in half:
            for form in (text, text.replace(".", "!"), text.lower().rstrip(".")):
                with self.subTest(form):
                    self.assertEqual(turn_end_wait(form), (1800, "incomplete"))
                    self.assertEqual(turn_end_wait(form, "yes_no"), (1500, "half_order"))
                    self.assertEqual(turn_end_wait(form, "riddle"), (2500, "incomplete"))
        for text in ("Kérek.", "Szeretnék.", "Akarok.", "Legyen."):
            self.assertEqual(turn_end_wait(text), (1800, "incomplete"), text)
        for text in ("Mesélj!", "Énekelj!", "Játsszunk!", "Folytasd!", "Igen, kérek.", "Nem kérek."):
            self.assertEqual(turn_end_wait(text), (900, "complete"), text)
        for text in ("Állj!", "Halkabban!", "Beszélj hangosabban kicsit!", "Kapcsold le a lámpát!"):
            self.assertEqual(turn_end_wait(text), (600, "command"), text)
        for text in ("Igen, tedd fel!", "Tedd fel a rénszarvast!"):
            self.assertEqual(turn_end_wait(text, "yes_no"), (1200, "order"), text)
        self.assertEqual(turn_end_wait("Mindig két gombócot kérek."), (1600, "telling"))
        self.assertEqual([turn_end_wait(text)[0] for text in ("Tudod mit?", "Tudod mit.", "Tudod, mi történt?")], [1800, 1800, 900])

    def test_the_last_word_may_be_missing(self):
        """The text of a pause after an article or "hogy", as spoken and as it comes without that word."""
        for text in ("tedd fel a", "tedd fel az", "rajzolj egy", "rajzolj nekem egy", "varázsolj egy", "varázsolj a táskára egy", "mutasd meg a", "keresd meg az", "játszd le a", "írd le hogy",
                     "jegyezd meg hogy", "kérdezd meg hogy", "mondd el hogy", "kapcsold fel a", "kérek egy", "szeretnék egy", "szeretném hogy rajzolj egy", "legyen egy", "láttam egy", "tegnap az",
                     "a nagymamám meg", "elmentünk a", "nekem van egy", "anya azt mondta hogy", "képzeld tegnap a", "és utána a", "a kutyám és"):
            for form in (text, text.rsplit(" ", 1)[0], text.rsplit(" ", 1)[0].capitalize() + "."):
                with self.subTest(form):
                    self.assertGreaterEqual(turn_end_wait(form)[0], 1500)

    def test_the_start_of_a_number_or_a_correction_is_unfinished(self):
        self.assert_both_forms("incomplete", ["tizen", "huszon", "négy vagyis", "a kutya azaz", "négy illetve", "kapcsold be"])
        self.assert_both_forms("complete", ["tizenhárom", "húsz", "tíz"])

    def test_no_words_yet_waits_as_long_as_the_situation(self):
        self.assertEqual([turn_end_wait("", s)[0] for s in ("talk", "yes_no", "quiz", "riddle", "game")], [1200, 1200, 1800, 2500, 2500])

    def test_configured_waits(self):
        before = dict(WAITS)
        waits, wrong = tuned({"riddle": 3200, "no": 1000.4})
        self.assertEqual((waits, wrong), ({**WAITS, "riddle": 3200, "no": 1000}, []))
        self.assertEqual(turn_end_wait("a macska", "riddle", waits=waits), (3200, "complete"))
        self.assertEqual(turn_end_wait("mesélj egy", "riddle", waits=waits), (3200, "incomplete"))
        self.assertEqual(turn_end_wait("Mesélj!", "talk", waits=waits), (WAITS["talk"], "complete"))
        for nothing in (None, {}):
            self.assertEqual(tuned(nothing), (WAITS, []))
        self.assertEqual(tuned({False: 1000}), ({**WAITS, "no": 1000}, []))
        self.assertEqual(WAITS, before)

    def test_wrong_configured_waits_keep_the_default(self):
        for bad in ({"ridle": 3000}, {1: 900}, {"talk": 299}, {"talk": 8001}, {"talk": "900"}, {"talk": None}, {"talk": True}, {"talk": float("nan")}, {"talk": [900]},
                    [900], "900", 900):
            waits, wrong = tuned(bad)
            self.assertEqual((waits, len(wrong)), (WAITS, 1), bad)
        self.assertEqual(tuned({"talk": 0, "quiz": 2000})[0], {**WAITS, "quiz": 2000})
        for name in WAITS:
            self.assertEqual([tuned({name: ms})[0][name] for ms in LIMITS], list(LIMITS))

    def test_command(self):
        self.assert_kind("command", [
            "állj", "Állj!", "Stop!", "Robi, elég!", "hagyd abba", "Csend legyen!", "hangosabban", "Légy halkabb!", "Még hangosabban, kérlek!",
            "Vedd le a hangerőt!", "Kapcsold le a lámpát!", "kapcsold fel a konyhában a villanyt", "Lámpa le!",
        ])
        self.assert_kind("complete", ["Mondd hangosabban a mesét!", "Hol van a lámpa?", "elég jó volt", "igen", "nem", "Jó.", "szia"])

    def test_thinking(self):
        self.assert_kind("thinking", [
            "várj", "Várj!", "Várjál csak!", "Nem... várj,", "várj egy kicsit", "Robi, várj!", "gondolkodom", "Várj, gondolkozom még!",
            "Hadd gondolkodjak!", "ööö", "Ööö...", "Öhm,", "a kutya, ööö", "hmm", "ööőő izé", "Egy pillanat!", "Mindjárt!", "Mindjárt megvan!",
        ])
        self.assert_kind("complete", ["Nem... várj, a kutya!", "Várj meg.", "Min gondolkodsz?", "Ne várj!", "Mire várjunk?", "jövök mindjárt", "ööö, a kutya"])

    def test_short_question_or_exclamation_is_complete(self):
        self.assert_kind("complete", ["Mi?", "Mikor jön a busz?", "Hogy vagy?", "Robi, mit látsz?", "Robi, mondd meg!", "  JÓ,   ÉJT. "])

    def test_lone_question_word_is_unfinished(self):
        # a partial "mit" / "mi" is the start of a question ("Mit látsz…"), not a finished one
        self.assert_kind("incomplete", ["mit", "mi", "Mit", "Robi, mit"])

    def test_complete(self):
        self.assert_kind("complete", [
            "Mesélj egy mesét.", "varázsolj a táskára egy cicát", "kapcsold ki a táskát",
            "milyen idő lesz holnap", "fotózd le", "kapcsold ki", "Köszönöm szépen.",
            "A téma egész este", "A téma egész este igen.", "Most például nem várod meg a beszédem végét.",
            "Meg tudod mondani mikor jön holnap az első villamos?",
            "Mit fogunk ma este együtt itthon csinálni?",
        ])

    def test_detached_preverb(self):
        self.assert_kind("complete", [
            "nézd meg", "csináld meg",
            "mondjad meg", "mutasd meg", "keress meg", "Várj meg.",
        ])
        self.assert_kind("incomplete", [
            "kenyér meg", "vaj meg", "tej meg", "pad meg", "meg", "nézd meg,",
        ])

    def test_incomplete(self):
        self.assert_kind("incomplete", [
            "mesélj egy", "Robi, mesélj egy", "mondd, hogy", "mert", "szeretnék",
            "mikor jön a", "Robi, mit", "Mesélj,", "Robi, mesélj,",
            "az", "megint egy…", "hé Mikrobi, mikor", "és", "ő",
            "tudnál", "egy cica...", "varázs-", "nagyon", "szia,",
        ])

    def test_vocative(self):
        self.assert_kind("vocative", [
            "Robi", "Robi,", "szia Robi", "hé Mikrobi", "  ROBI,  ", "Kedves Robika!",
            "Szia, Mikrobi!", "Jó reggelt, robot!", "Robi…",
        ])

    def test_vocative_name_prefixes(self):
        self.assert_kind("vocative", ["rob", "mikro", "szia rob,"])
        self.assert_kind("complete", ["rosszul"])

    def test_empty(self):
        self.assert_kind("empty", ["", "  ", "...", "…", "?!", None])

    def test_custom_names(self):
        self.assertEqual(classify("Szia, Lili,", ["LILI"]), "vocative")
        self.assertEqual(classify("Lili, mit", ["Lili"]), "incomplete")
        self.assertEqual(classify("Robi", ["Lili"]), "complete")
        self.assertEqual(turn_end_wait("Boti,", names=["boti"]), (2000, "vocative"))

    def test_waits(self):
        for text, situation, settled, wait in [
            ("mesélj egy mesét", "talk", "", (1200, "order")),
            ("mesélj egy mesét", "yes_no", "", (1200, "order")),
            ("mesélj egy mesét", "quiz", "", (1800, "complete")),
            ("mesélj egy mesét", "talk", "whole", (900, "complete")),
            ("Igen!", "talk", "", (900, "complete")),
            ("igen", "yes_no", "", (800, "complete")),
            ("Nem.", "yes_no", "", (1200, "no")),
            ("Nem, köszönöm.", "yes_no", "", (800, "complete")),
            ("nem", "talk", "", (900, "complete")),
            ("a macska", "riddle", "", (2500, "complete")),
            ("a kutya", "riddle", "answer", (600, "answer")),
            ("a kutya és", "riddle", "answer", (2500, "incomplete")),
            ("B egy", "game", "move", (900, "move")),
            ("halkabban", "riddle", "", (600, "command")),
            ("mondd", "talk", "", (1800, "incomplete")),
            ("mondd", "riddle", "", (2500, "incomplete")),
            ("Robi,", "talk", "", (2000, "vocative")),
            ("Robi,", "game", "", (2500, "vocative")),
            ("várj", "talk", "", (4500, "thinking")),
            ("várj", "riddle", "", (4500, "thinking")),
            ("", "talk", "", (1200, "empty")),
            ("", "riddle", "", (2500, "empty")),
        ]:
            with self.subTest(text=text, situation=situation):
                self.assertEqual(turn_end_wait(text, situation, settled), wait)

    def test_ordinary_talk_never_waits_longer_than_before_or_900(self):
        self.assertLessEqual(max(WAITS[key] for key in ("talk", "yes_no", "command")), 900)


if __name__ == "__main__":
    unittest.main()
