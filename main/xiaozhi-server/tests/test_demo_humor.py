"""Offline humor turns with the public socket, fake speech and a temporary ledger."""

import asyncio
import builtins
import io
import logging
import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from core.demo.humor_route import HumorRoute
from core.utils import humor
from tests.ai_robot_paths import load_module
from tests.test_demo_privacy import event, gateway

f = load_module("demo_fakes", "a1_fakes")
JOKES = [
    dict(id="j1", setup="Hol a tű?", punchline="A párnán!", min_age=4, quality=6),
    dict(id="j2", setup="Ki csönget?", punchline="A postás.", min_age=4, quality=10),
]
RIDDLE = dict(id="r1", question="Mi zöld?", answer="fű", accept=["a pázsit"],
              hints=["A kertben nő.", "Nyírni szokták."], explanation="Zöldek a fűszálak.",
              min_age=4, quality=8)


class Routing(unittest.TestCase):
    def test_requests_switch_and_only_immediate_followups_repeat(self):
        route = HumorRoute(360)
        self.assertIsNone(route.reply("Még egyet!"))
        for text in ("Viccet!", "Nevettess meg!", "Mondj valami vicceset!", "Még egy viccet!"):
            self.assertEqual(route.reply(text)[0], "😆")
        for text in ("Találós kérdést!", "Rejtvényt!", "Fejtörőt!", "Másikat!"):
            self.assertEqual(route.reply(text)[0], "🤔")
            self.assertEqual(route.game.item["min_age"], 4)
        self.assertEqual(len(route.recent["riddles"]), 4)
        self.assertEqual(route.reply("Viccelj!")[0], "😆")
        self.assertIsNone(route.game)
        self.assertIsNone(route.reply("Segíts!"))
        self.assertIsNone(route.reply("Másikat!"))

    def test_public_requests_stay_at_age_four(self):
        route = HumorRoute(360)
        older = dict(JOKES[1], min_age=7)
        with patch.object(humor, "_catalog", return_value=[JOKES[0], older]):
            self.assertIsNone(route.reply("3 éves vagyok, mondj egy viccet!"))
            self.assertIsNone(route.reply("Hétéves vagyok, mondj egy viccet!"))
            self.assertIn(JOKES[0]["setup"], route.reply("Mondj egy viccet!")[1])
            self.assertIn(JOKES[0]["setup"], route.reply("Még egyet!")[1])

    def test_polite_and_postposed_requests(self):
        route = HumorRoute(360)
        for text, tool in (("Mondasz egy találós kérdést?", "get_riddle"),
                           ("Mesélj el egy viccet!", "tell_joke"),
                           ("Mondj egy viccet a dinoszauruszokról!", "tell_joke"),
                           ("Felteszel egy találós kérdést?", "get_riddle"),
                           ("Mesélsz egy viccet?", "tell_joke"),
                           ("Mondanál egy viccet?", "tell_joke"),
                           ("Egy találós kérdést mondanál?", "get_riddle"),
                           ("Viccet tudsz mondani?", "tell_joke"),
                           ("Találós kérdést tudsz feltenni?", "get_riddle"),
                           ("Egy viccet tudnál mesélni?", "tell_joke"),
                           ("Tudnál feladni egy találós kérdést?", "get_riddle"),
                           ("Egy viccet mesélsz?", "tell_joke")):
            self.assertEqual(route.reply(text)[0], "😆" if tool == "tell_joke" else "🤔", text)
        for text in ("Nem mondasz egy viccet?", "„Mesélsz egy viccet?”", "Ha mondasz egy viccet, nevetek.",
                     "„Felteszel egy találós kérdést?”", "Ha felteszel egy találós kérdést, válaszolok.",
                     "Ne mesélj el egy viccet!", "Hallottam egy viccet a dinókról.",
                     "Viccet nem tudsz mondani?", "„Találós kérdést tudsz feltenni?”"):
            self.assertIsNone(route.reply(text), text)

    def test_ordinary_turns_clear_the_game_and_any_offer(self):
        for text in ("Ki vagy?", "Hány éves vagy?", "Ez unalmas.", "Mesélj egy mesét!",
                     "Holnapi időjárás!", "Mai dátum", "Igen, kérek egy mesét!", "Nem kérek zenét.",
                     "Hangosabban!", "Vonat indulás", "„Feladom!”", "„Igen!”", "„Mondasz egy viccet?”"):
            with self.subTest(text=text), patch.object(humor, "_catalog", return_value=[RIDDLE]):
                route = HumorRoute(360)
                route.reply("Rejtvényt!")
                route.reply("Kő")
                self.assertIsNone(route.reply(text))
                self.assertIsNone(route.game)
                self.assertIsNone(route.last)
                self.assertIsNone(route.reply("Igen!"))
                self.assertIsNone(route.reply("Másikat!"))

    def test_short_answers_to_hint_offers(self):
        answers = ("Jó!", "Igen.", "Kérek!", "Persze", "Igen, kérek", "Igen, kérek egy tippet",
                   "Igen, kérek egy kis tippet", "Nem tudom")
        for misses, answer in enumerate(answers, 1):
            with self.subTest(answer=answer), patch.object(humor, "_catalog", return_value=[RIDDLE]):
                route = HumorRoute(360)
                route.reply("Rejtvényt!")
                for _ in range(misses):
                    _, prompt = route.reply("Kő")
                self.assertIn("újra", prompt)
                self.assertIn("feladom", prompt)
                self.assertTrue(prompt.endswith("Kérsz egy tippet?"))
                self.assertEqual(route.reply(answer)[1], RIDDLE["hints"][0])
                self.assertEqual(route.game.misses, misses)
                self.assertEqual(route.reply("Persze")[1], "Rendben, gondolkodj csak!")
                self.assertEqual(route.game.hints_given, 1)

    def test_declining_a_hint_leaves_the_guess_open(self):
        for answer in ("Nem kérek.", "Nem, köszönöm", "Nem kérek tippet", "Nem kérek egy tippet.",
                       "Nem kérek egy kis tippet"):
            with self.subTest(answer=answer), patch.object(humor, "_catalog", return_value=[RIDDLE]):
                route = HumorRoute(360)
                route.reply("Rejtvényt!")
                route.reply("Kő")
                self.assertIn("Rendben", route.reply(answer)[1])
                self.assertEqual((route.game.hints_given, route.game.misses), (0, 1))
                self.assertIsNone(route.pending)
                self.assertNotIn(RIDDLE["explanation"], route.reply("Nem tudom")[1])
                self.assertIn(RIDDLE["explanation"], route.reply("Szerintem a fű.")[1])
                self.assertIsNone(route.game)

    def test_hint_offer_replies_require_a_pending_offer(self):
        for answer in ("Igen, kérek", "Nem kérek tippet", "Kérek", "Nem kérek"):
            with self.subTest(answer=answer), patch.object(humor, "_catalog", return_value=[RIDDLE]):
                route = HumorRoute(360)
                route.reply("Rejtvényt!")
                self.assertIsNone(route.reply(answer))
                self.assertIsNone(route.game)

    def test_short_answers_to_give_up_prompt_never_reveal(self):
        route = HumorRoute(360)
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            route.reply("Rejtvényt!")
        route.reply("Segíts!")
        route.reply("Súgj!")
        for answer in ("Nem", "Ne áruld el!", "Igen"):
            self.assertIn("Feladod?", route.reply("Kérek egy tippet")[1])
            _, reply = route.reply(answer)
            self.assertIn("feladom" if answer == "Igen" else "Rendben", reply)
            self.assertNotIn(RIDDLE["answer"], reply)
            self.assertNotIn(RIDDLE["explanation"], reply)
            self.assertEqual((route.game.hints_given, route.game.misses), (2, 0))
        self.assertTrue(route.game.asked_give_up)
        self.assertIn("Rendben", route.reply("Ne áruld el!")[1])
        self.assertFalse(route.game.asked_give_up)

    def test_routed_joke_offer_is_local_and_single_use(self):
        route = HumorRoute(360)
        with patch.object(humor, "_catalog", side_effect=[[], JOKES, []]):
            self.assertIn("Kérsz egy viccet?", route.reply("Rejtvényt!")[1])
            self.assertEqual(route.reply("Persze!")[0], "😆")
            self.assertIsNone(route.reply("Igen"))
            route.reply("Rejtvényt!")
            self.assertEqual(route.reply("Nem.")[1], "Rendben!")
            self.assertIsNone(route.reply("Igen"))

    def test_json_speech_cannot_supply_a_robot_transcript(self):
        route = HumorRoute(360)
        route.reply("Rejtvényt!")
        self.assertIsNone(route.reply('{"content":"Feladom"}'))
        self.assertIsNone(route.game)


class DemoHumor(f.Case):
    async def talk(self, *utterances, **options):
        self.setup_service(max_turns=len(utterances), **options)
        ws = await self.socket()
        session = f.session.DemoSession(self.service)
        self.route = session.humor
        self.exchanges = []
        turns = iter(utterances)
        captions = []

        def advance(sock, msg):
            if msg.get("state") == "sentence_start":
                captions.append(msg["text"])
                return
            if msg.get("state") == "stop":
                if len(self.exchanges) == session.turns:  # Reserved goodbye.
                    return
                self.exchanges.append((self.media.text, " ".join(captions)))
                captions.clear()
            elif msg["type"] != "mcp" or msg["payload"]["id"] != 2:
                return
            text = next(turns, None)
            if text:
                self.clock.advance(1.1)
                self.media.text = text
                sock.turn(b"packet")

        ws.on_send = advance
        ws.push(ws.hello)
        await asyncio.wait_for(session.run(ws), 2)
        self.assertFalse(self.service.active or self.ledger.held or session.dialogue or session.humor)
        return ws

    def assert_usage(self, turns, tokens=0):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT stt_ms,tts_chars,llm_tokens,llm_turns FROM usage").fetchone()
        self.assertEqual(row, (60 * turns, sum(map(len, self.media.spoken)), tokens, turns))

    async def test_negations_and_incidental_mentions_go_to_the_model(self):
        texts = ("Ne mondj viccet!", "Nem kérek találós kérdést.", "Tegnap hallottam egy viccet.")
        ws = await self.talk(*texts)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual([messages[-1]["content"] for messages in self.media.messages], list(texts))
        self.assertEqual(self.route.recent, {"jokes": [], "riddles": []})
        self.assert_usage(len(texts), len(texts) * self.media.tokens)

    async def test_jokes_rotate_without_gateway_and_count_toward_caps(self):
        with patch.object(humor, "_catalog", return_value=JOKES):
            ws = await self.talk("Mondj egy viccet!", "Még egyet!", "Másikat!",
                                 daily={"llm_tokens": self.ledger.turn.llm_tokens})
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertFalse(self.media.messages)
        spoken = self.media.spoken
        self.assertEqual({tuple(spoken[:2]), tuple(spoken[2:4])},
                         {(j["setup"], j["punchline"]) for j in JOKES})
        self.assertEqual(spoken[4:], [*spoken[:2], f.config.GOODBYE])
        self.assertEqual(self.exchanges[1], ("Még egyet!", " ".join(spoken[2:4])))
        self.assertEqual(ws.out[3:11], [
            dict(type="stt", text="Mondj egy viccet", session_id=ws.sid),
            dict(type="tts", state="start", session_id=ws.sid),
            dict(type="llm", text="😆", emotion="laughing", session_id=ws.sid),
            dict(type="tts", state="sentence_start", text=spoken[0], session_id=ws.sid), b"opus",
            dict(type="tts", state="sentence_start", text=spoken[1], session_id=ws.sid), b"opus",
            dict(type="tts", state="stop", session_id=ws.sid),
        ])
        self.assert_usage(3)

    def test_riddle_expires_when_idle_on_session_clock(self):
        route = f.session.DemoSession(self.service).humor
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            route.reply("Rejtvényt!")
            for text in ("Kő", "Nem kérek.", "Tippet kérek!", "Fejtsd meg!", "Kavics"):
                self.clock.advance(humor._RIDDLE_IDLE_SECONDS - 1)
                self.assertIsNotNone(route.reply(text), text)
            self.assertEqual((route.game.hints_given, route.game.misses), (1, 2))
            self.assertEqual(route.pending, "hint")
            self.clock.advance(humor._RIDDLE_IDLE_SECONDS)
            self.assertIsNone(route.reply("Igen!"))
            self.assertIsNone(route.game)
            self.assertIsNone(route.pending)
            self.assertIsNone(route.reply("Másikat!"))
            route.reply("Rejtvényt!")
            self.clock.advance(humor._RIDDLE_IDLE_SECONDS)
            self.assertIsNone(route.reply("Másikat!"))

    async def test_polite_joke_request_ends_the_riddle(self):
        with patch.object(humor, "_catalog", side_effect=lambda kind: [RIDDLE] if kind == "riddles" else JOKES[:1]):
            await self.talk("Rejtvényt!", "Mondasz egy viccet?", "Mondd újra!", "Feladom!", "Mennyi az idő?")
        self.assertIn(JOKES[0]["punchline"], self.exchanges[1][1])
        self.assertEqual(self.media.messages[-1][-1]["content"], "Mennyi az idő?")
        self.assertIsNone(self.route.game)
        for secret in (RIDDLE["question"], RIDDLE["explanation"]):
            self.assertNotIn(secret, str(self.media.messages))

    def test_thanks_only_accept_offers_during_a_riddle(self):
        route = HumorRoute(360)
        route.pending = "get_riddle"
        self.assertIsNone(route.reply("Igen, köszönöm."))
        self.assertIsNone(route.game)

    async def test_unclear_replies_stay_local(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Rejtvényt!", "Nem a fű", "Nem tudom, mi az", "Várj!", "Könnyű, pázsit!")
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertFalse(self.media.messages)
        self.assertIsNone(self.route.game)
        for _, reply in self.exchanges[1:4]:
            self.assertNotIn(RIDDLE["answer"], reply.split())
            self.assertNotIn(RIDDLE["explanation"], reply)
        self.assertTrue(self.exchanges[2][1].endswith("Kérsz egy tippet?"))
        self.assertIn(RIDDLE["explanation"], self.exchanges[4][1])

    async def test_repeating_the_clue_or_asking_to_solve_repeats_only_the_question(self):
        question = "Mi az, ami zöld és a kertben nő?"
        repeats = (question, "zöld és a kertben nő", "Fejtsd meg!", "Mondd újra!", "Mi volt a kérdés?",
                   "Mit mondtál?", "Mit mondtál", "Mit mondtál az előbb?", "A kertben nő, zöld.")
        with patch.object(humor, "_catalog", return_value=[dict(RIDDLE, question=question)]):
            ws = await self.talk("Találós kérdést tudsz feltenni?", "Tippet kérek!", "Kő", *repeats)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.exchanges[1][1], RIDDLE["hints"][0])
        self.assertEqual(self.exchanges[3:], [(text, question) for text in repeats])
        self.assertEqual((self.route.game.hints_given, self.route.game.misses), (1, 1))
        self.assertIsNone(self.route.pending)
        self.assertFalse(self.media.messages)
        self.assert_usage(3 + len(repeats))

    async def test_repeat_after_hint_offer_still_judges_the_next_guess(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            await self.talk("Felteszel egy találós kérdést?", "Kő", "Igen, kérek", "Kő",
                            "Nem kérek tippet", "Mit mondtál?", "Fű!")
        self.assertEqual(self.exchanges[2][1], RIDDLE["hints"][0])
        self.assertEqual(self.exchanges[5][1], RIDDLE["question"])
        self.assertIn(RIDDLE["explanation"], self.exchanges[6][1])
        self.assertFalse(self.media.messages or self.route.game)
        self.assert_usage(7)

    async def test_uncertainty_after_give_up_question_keeps_the_answer_hidden(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            await self.talk("Találós kérdést!", "Kő", "Kérek", "Súgj!", "Segíts!",
                            "Igen", "Nem tudom", "Igen", "Mondd meg!")
        replies = [reply for _, reply in self.exchanges]
        self.assertIn("Feladod?", replies[4])
        for reply in replies[5:8]:
            self.assertIn("feladom", reply)
            self.assertNotIn(RIDDLE["answer"], reply)
            self.assertNotIn(RIDDLE["explanation"], reply)
        self.assertEqual(replies[8], humor.riddle_reveal(RIDDLE))
        self.assertFalse(self.media.messages or self.route.game)
        self.assert_usage(9)

    async def test_only_explicit_give_up_reveals_after_both_hints(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Találós kérdést!", "Kő", "Igen!", "Kavics", "Kérek!",
                                 "Kérek egy tippet", "Nem", "Nem tudom", "Kő", "Feladom!",
                                 reply_chars=len(f.config.FALLBACK))
        self.assertEqual(ws.closed, (1000, "turns"))
        replies = [answer for _, answer in self.exchanges]
        self.assertEqual(replies[0], RIDDLE["question"])
        self.assertEqual([replies[2], replies[4]], RIDDLE["hints"])
        self.assertIn("Feladod?", replies[5])
        self.assertIn("Rendben", replies[6])
        self.assertIn("feladom", replies[7])
        for index in (1, 3, 8):
            self.assertIn("feladom", replies[index])
            self.assertIn("újra", replies[index])
            self.assertEqual(replies[index].endswith("?"), index != 8)
        self.assertTrue(all(len(reply) <= self.settings.reply_chars for reply in replies))
        for part in (RIDDLE["answer"], *RIDDLE["accept"], RIDDLE["explanation"]):
            self.assertNotIn(part, str(replies[:-1]))
        self.assertIn("fű. " + RIDDLE["explanation"], replies[-1])
        self.assertIsNone(self.route.game)
        self.assertFalse(self.media.messages)
        self.assert_usage(10)

    async def test_only_exact_normalized_alias_solves_the_riddle(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Fejtörőt!", "Szerintem a pazst!", "Szerintem a pazsit!", "Másikat!", "Feladom.")
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertNotIn(RIDDLE["explanation"], self.exchanges[1][1])
        self.assertTrue(self.exchanges[2][1].endswith("! " + RIDDLE["explanation"]))
        self.assertEqual(self.exchanges[3][1], RIDDLE["question"])
        self.assertIn("fű. " + RIDDLE["explanation"], self.exchanges[4][1])
        self.assertFalse(self.media.messages or self.route.game)

    async def test_identity_question_goes_to_chat_before_and_after_hints(self):
        self.media.deltas = ["🙂 Mikrobi vagyok."]
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Mondasz egy találós kérdést?", "Kő", "Ki vagy?",
                                 "Rejtvényt!", "Segíts!", "Súgj!", "Ki vagy?")
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual([messages[-1]["content"] for messages in self.media.messages], ["Ki vagy?"] * 2)
        self.assertEqual([len(messages) for messages in self.media.messages], [2, 4])
        self.assertNotIn(RIDDLE["question"], str(self.media.messages))
        for hint in RIDDLE["hints"]:
            self.assertNotIn(hint, str(self.media.messages))
        self.assertEqual(self.media.spoken.count("Mikrobi vagyok."), 2)
        self.assertNotIn(RIDDLE["answer"], str(self.media.spoken))
        self.assertNotIn(RIDDLE["explanation"], str(self.media.messages))
        self.assertIsNone(self.route.game)
        self.assertIsNone(self.route.last)
        self.assert_usage(7, 2 * self.media.tokens)

    async def test_fixed_fallback_offers_a_riddle(self):
        self.media.deltas = [f.providers.UnsafeCompletion()]
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Mit látsz?", "Igen!")
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.exchanges, [("Mit látsz?", f.config.FALLBACK), ("Igen!", RIDDLE["question"])])
        self.assertEqual(len(self.media.messages), 1)
        self.assert_usage(2, self.ledger.turn.llm_tokens)

    async def test_model_text_cannot_arm_an_offer(self):
        self.media.deltas = [f.config.FALLBACK]
        await self.talk("Mit látsz?", "Igen!")
        self.assertEqual(len(self.media.messages), 2)
        self.assertIsNone(self.route.game)
        for phrase in ("mondj egy viccet", "mondj egy találós kérdést"):
            self.assertIn("mondd, hogy " + phrase, self.settings.prompt)

    async def test_topic_change_keeps_unsolved_riddle_out_of_stateless_gateway(self):
        post = gateway(event(delta={"content": "🙂 Szia!"}), b"data: [DONE]\n\n")
        self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
        question = "Mondd meg, mennyi az idő?"
        with patch.object(humor, "_catalog", return_value=[RIDDLE]), patch.object(f.providers, "_post", post):
            ws = await self.talk("Rejtvényt!", "Kő", "Igen", "Súgj!", question)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertIsNone(self.route.game)
        self.assertIsNone(self.route.last)
        post.assert_called_once()
        body = post.call_args.kwargs["json"]
        system = body["messages"][0]
        self.assertTrue(system["content"].startswith(self.settings.prompt))
        messages = [system, dict(role="user", content=question)]
        self.assertEqual(body, dict(model="test", messages=messages, max_tokens=220, stream=True,
                                    stream_options={"include_usage": True}))
        self.assertEqual(self.exchanges[-1], (question, "Szia!"))
        self.assert_usage(5, self.ledger.turn.llm_tokens)

    async def test_drawing_command_reaches_chat_without_the_overlapping_clue(self):
        berry = next(item for item in humor._catalog("riddles") if item["id"] == "r0065")
        command = "Rajzolj piros szívet és zöld sapkát!"
        with patch.object(humor, "_catalog", return_value=[berry]):
            await self.talk("Rejtvényt!", command)
        self.assertEqual(self.exchanges[0][1], berry["question"])
        self.assertEqual(self.media.messages[0][1:], [dict(role="user", content=command)])
        self.assertIsNone(self.route.game)
        self.assert_usage(2, self.media.tokens)

    async def test_solved_and_revealed_riddles_leave_only_ordinary_history(self):
        self.media.deltas = ["🙂 Mikrobi vagyok."]
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            await self.talk("Ki vagy?", "Rejtvényt!", "Fű!", "Másikat!", "Feladom!", "Hány óra van?")
        self.assertEqual(len(self.media.messages), 2)
        self.assertEqual(self.media.messages[-1][1:], [
            dict(role="user", content="Ki vagy?"), dict(role="assistant", content="Mikrobi vagyok."),
            dict(role="user", content="Hány óra van?")])
        self.assert_usage(6, 2 * self.media.tokens)

    async def test_daily_turn_cap_ends_with_reserved_goodbye(self):
        ws = await self.talk("Viccet!", "Másikat!", daily={"llm_turns": 1})
        self.assertEqual(ws.closed, (1000, "budget"))
        self.assertEqual(self.media.spoken[-1], f.config.GOODBYE)
        self.assertFalse(self.media.messages)
        self.assert_usage(1)

    async def test_sleep_precedes_active_game(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Találós kérdést!", "Szia!")
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertEqual(self.media.spoken, [RIDDLE["question"], f.session.SLEEP_GOODBYE])
        self.assertFalse(self.media.messages)

    async def test_unmatched_riddle_and_fallback_stay_out_of_gateway_history(self):
        with patch.object(humor, "_catalog", return_value=[dict(RIDDLE, explanation="x" * 100)]):
            await self.talk("Rejtvényt!", "Ki vagy?", reply_chars=60)
        self.assertIn("Kérsz egy viccet?", self.exchanges[0][1])
        self.assertEqual(len(self.media.messages), 1)
        self.assertEqual(self.media.messages[0][1:], [dict(role="user", content="Ki vagy?")])
        self.assert_usage(2, self.media.tokens)

    async def test_small_reply_and_daily_tts_caps(self):
        with patch.object(humor, "_catalog", return_value=[dict(RIDDLE, explanation="x" * 100)]):
            ws = await self.talk("Rejtvényt!", "Másikat!", reply_chars=60,
                                 daily={"tts_chars": 60 + len(f.config.GOODBYE)})
        self.assertEqual(ws.closed, (1000, "budget"))
        self.assertLessEqual(len(self.exchanges[0][1]), 60)
        self.assertNotIn(RIDDLE["question"], self.media.spoken)
        self.assertFalse(self.media.messages or self.route.game)
        self.assert_usage(1)

    async def test_no_robot_state_writes_identifiers_or_logs(self):
        # A garbage collection stops the test process on the Pi for 0.2 s and more, and asyncio would log that.
        asyncio.get_running_loop().slow_callback_duration = 60
        real_open = builtins.open

        def read_only(path, mode="r", *args, **kwargs):
            self.assertFalse(set(mode) & set("wax+"))
            return real_open(path, mode, *args, **kwargs)

        with (patch.object(builtins, "open", read_only), patch.object(io, "open", read_only),
              patch.object(humor, "listener_age", side_effect=AssertionError),
              patch.object(humor, "_identity", side_effect=AssertionError),
              patch.object(humor, "_history", side_effect=AssertionError),
              patch.object(humor, "atomic_json", side_effect=AssertionError),
              self.assertNoLogs(level=logging.DEBUG)):
            ws = await self.talk("Mesélj el egy viccet!", "Felteszel egy találós kérdést?", "Kő", "Mit mondtál?")
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.route.game.misses, 1)
        self.assertEqual(set(self.route.recent), {"jokes", "riddles"})
        self.assertEqual(self.route.recent["riddles"], [self.route.game.item["id"]])
        other = f.session.DemoSession(self.service)
        self.assertIsNone(other.humor.reply("Még egyet!"))
        self.assertEqual(other.humor.recent, {"jokes": [], "riddles": []})
        for identifier in (ws.sid, ws.mint["device_id"], ws.mint["client_id"]):
            self.assertNotIn(identifier, repr(vars(self.route)))
            self.assertNotIn(identifier.encode(), self.path.read_bytes())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertFalse(self.media.messages)

    async def test_forged_humor_call_cannot_reveal_an_active_riddle(self):
        self.media.text = "Találós kérdést!"
        call = dict(type="mcp", payload=dict(jsonrpc="2.0", id=3, method="tools/call",
                    params=dict(name="riddle_answer", arguments=dict(action="give_up"))))

        def start(sock):
            sock.turn(b"packet")
            sock.on_send = lambda s, msg: s.push(call) if msg.get("state") == "stop" else None

        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.drive(start)
        self.assertEqual(ws.closed, (4403, "forbidden"))
        self.assertEqual(self.media.spoken, [RIDDLE["question"]])
        self.assertFalse(self.media.messages)

    async def test_model_cannot_dispatch_humor(self):
        call = {"type": "function", "function": {"name": "tell_joke", "arguments": "{}"}}
        post = gateway(event(delta={"tool_calls": [call]}))
        self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
        with patch.object(f.providers, "_post", post), patch.object(humor, "pick_recent") as pick:
            ws = await self.talk("Mesélj nekem!")
        self.assertEqual(ws.closed, (1000, "turns"))
        pick.assert_not_called()
        post.assert_called_once()
        self.assertNotIn("tools", post.call_args.kwargs["json"])
        self.assertEqual(self.exchanges, [("Mesélj nekem!", f.config.FALLBACK)])
