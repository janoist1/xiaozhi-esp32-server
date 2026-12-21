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

    def test_negated_and_multiple_guesses_do_not_solve_the_riddle(self):
        route = HumorRoute(360)
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            route.reply("Rejtvényt!")
        for misses, text in enumerate(("Nem a fű", "Fű, kő", "Pázsit vagy homok", "Ne áruld el!"), 1):
            emoji, speech = route.reply(text)
            self.assertEqual(emoji, "🤔")
            self.assertNotIn(RIDDLE["answer"], speech)
            self.assertNotIn(RIDDLE["explanation"], speech)
            self.assertEqual(route.game.misses, misses)
        self.assertIn(RIDDLE["explanation"], route.reply("Szerintem a fű.")[1])
        self.assertIsNone(route.game)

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

        def advance(sock, msg):
            if msg.get("state") == "stop" and session.dialogue:
                if len(self.exchanges) == session.turns:  # Reserved goodbye.
                    return
                self.exchanges.append(session.dialogue[-1])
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

    async def test_wrong_guess_hints_in_order_then_reveal(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Találós kérdést!", "Kő", "Súgj!", "Segíts!", "Kérek egy tippet", "Homok")
        self.assertEqual(ws.closed, (1000, "turns"))
        question, wrong, first, second, empty, reveal = [answer for _, answer in self.exchanges]
        self.assertEqual(question, RIDDLE["question"])
        self.assertTrue(wrong.endswith("?"))
        self.assertEqual([first, second], RIDDLE["hints"])
        self.assertIn("Feladod?", empty)
        for part in (RIDDLE["answer"], *RIDDLE["accept"], RIDDLE["explanation"]):
            self.assertNotIn(part, str(self.exchanges[:-1]))
        self.assertIn("fű. " + RIDDLE["explanation"], reveal)
        self.assertIsNone(self.route.game)
        self.assertFalse(self.media.messages)
        self.assert_usage(6)

    async def test_correct_noisy_guess_then_new_game_and_give_up(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Fejtörőt!", "Szerintem a pazst!", "Másikat!", "Feladom.")
        self.assertEqual(ws.closed, (1000, "turns"))
        correct = self.exchanges[1][1]
        self.assertTrue(correct.endswith("! " + RIDDLE["explanation"]))
        self.assertEqual(self.exchanges[2][1], RIDDLE["question"])
        self.assertIn("fű. " + RIDDLE["explanation"], self.exchanges[3][1])
        self.assertFalse(self.media.messages or self.route.game)

    async def test_topic_change_sends_only_spoken_history_to_stateless_gateway(self):
        post = gateway(event(delta={"content": "🙂 Szia!"}), b"data: [DONE]\n\n")
        self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
        question = "Mondd meg, mennyi az idő?"
        with patch.object(humor, "_catalog", return_value=[RIDDLE]), patch.object(f.providers, "_post", post):
            ws = await self.talk("Rejtvényt!", "Adj egy tippet!", question)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertIsNone(self.route.game)
        self.assertIsNone(self.route.last)
        post.assert_called_once()
        body = post.call_args.kwargs["json"]
        system = body["messages"][0]
        self.assertTrue(system["content"].startswith(self.settings.prompt))
        messages = [system, dict(role="user", content="Rejtvényt!"),
                    dict(role="assistant", content=RIDDLE["question"]),
                    dict(role="user", content="Adj egy tippet!"),
                    dict(role="assistant", content=RIDDLE["hints"][0]), dict(role="user", content=question)]
        self.assertEqual(body, dict(model="test", messages=messages, max_tokens=220, stream=True,
                                    stream_options={"include_usage": True}))
        self.assertEqual(self.exchanges[-1], (question, "Szia!"))
        self.assert_usage(3, self.ledger.turn.llm_tokens)

    async def test_daily_turn_cap_ends_with_reserved_goodbye(self):
        ws = await self.talk("Viccet!", "Másikat!", daily={"llm_turns": 1})
        self.assertEqual(ws.closed, (1000, "budget"))
        self.assertEqual(self.media.spoken[-1], f.config.GOODBYE)
        self.assertFalse(self.media.messages)
        self.assert_usage(1)

    async def test_sleep_precedes_active_game(self):
        with patch.object(humor, "_catalog", return_value=[RIDDLE]):
            ws = await self.talk("Találós kérdést!", "Aludj!")
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertEqual(self.media.spoken, [RIDDLE["question"], f.session.SLEEP_GOODBYE])
        self.assertFalse(self.media.messages)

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
            ws = await self.talk("Viccet!", "Rejtvényt!", "Kő")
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
