"""The model's own reasoning is never spoken; everything else passes unchanged and without waiting."""
import random

import pytest

from core.utils.self_talk import SelfTalk

ANSWER = "🙂 Szívesen! Nekem jó napom volt, mert sokat beszélgettem. Te mit csináltál ma?"
LEAK = (ANSWER + "\n\nWait, I must use only allowed emojis.\n\n<think>The user asks how my day was. I should reply in Hungarian, starting with one "
        "emoji from the list. The previous draft contained a self-correction and an invalid emoji; I must say the answer once, cleanly.</think>"
        "🙂 Szívesen! Nekem jó napom volt, mert sokat beszélgettem veletek. Te mit csináltál ma?")


def run(text, sizes=(1,)):
    talk, out, sizes = SelfTalk(), [], list(sizes)
    while text:
        n = sizes[len(out) % len(sizes)]
        out.append(talk.push(text[:n]))
        text = text[n:]
    return "".join(out) + talk.finish(), talk


@pytest.mark.parametrize("sizes", [(1,), (2,), (3, 7), (11,), (40, 3), (10000,)])
def test_the_real_leak_leaves_the_first_answer_only(sizes):
    said, talk = run(LEAK, sizes)
    assert said.strip() == ANSWER and talk.dropped and not talk.lost


@pytest.mark.parametrize("text", [
    "Wait, I must use only allowed emojis.", "<think>The user wants a song.", "<thinking>hm</thinking>", "Let me call the board_show tool.",
    "The user asks about dogs. I should answer in Hungarian.", "Okay, so I need to fix my previous reply.", "I'll use start_mode now.",
])
@pytest.mark.parametrize("size", [1, 5, 10000])
def test_self_talk_alone_loses_the_whole_reply(text, size):
    said, talk = run(text, (size,))
    assert not said.strip() and talk.lost


@pytest.mark.parametrize("text", [
    "🙂 Let me try! Ez azt jelenti: hadd próbáljam meg! Mondd utánam: Let me try!", "Wait, I must go home now! Mit jelent ez?",
    "I should answer the phone. I need to find my shoes.", "The previous day was Monday.", "Let's play! I will help you.",
    "Wait for me! Wait! No, no, no!", "Let it go, let it go! Can't hold it back anymore!", "I have to follow the instructions.",
    "Ich muss nach Hause. Der Hund ist groß.", "So, Soma, no, akkor most szóljon a zene! A kutya ugat.", "3 < 5, és 5 > 3. Igaz?",
    "Az emoji egy kis kép. Let me see!", "I will always love you. I can't stop the feeling!", "Oké, I", "Wait", "A", "<", "Ez <b>vastag</b>.",
    "My last name is Smith. I can only see a cat.", "Az i betű: I. Aztán L. Let me", "", "...", "\n\nSzia!",
])
def test_other_text_is_untouched(text):
    for sizes in ((1,), (2, 5), (10000,)):
        said, talk = run(text, sizes)
        assert said == text and not talk.dropped


def test_ordinary_text_is_not_held_back():
    text = "🙂 Szia, Peti! Igen, a kutya ugat. Nekem is tetszik, amit most mondtál. Lerajzoljam?"
    for word in range(1, len(text)):
        talk = SelfTalk()
        talk.push(text[:word])
        assert len(talk.held) <= 2, text[:word]


def test_a_tag_split_anywhere_and_text_before_it():
    text = "Szia! Jól vagyok <think>secret</think>és te?"
    for i in range(len(text)):
        talk = SelfTalk()
        assert talk.push(text[:i]) + talk.push(text[i:]) + talk.finish() == "Szia! Jól vagyok és te?"


def test_random_pieces_give_the_same_text():
    rng = random.Random(7)
    for _ in range(300):
        assert run(LEAK, [rng.randint(1, 30) for _ in range(40)])[0].strip() == ANSWER


def test_a_new_sentence_after_the_leak_is_said():
    said, _ = run("Szia! Wait, I must use only allowed emojis. Szia! A kutya négylábú állat.", (4,))
    assert said == "Szia! A kutya négylábú állat."


def streams(board):
    """One reply through the real loop, without or with an open board. Returns what is spoken and what is kept."""
    from types import SimpleNamespace as NS
    from unittest.mock import Mock

    from tests.test_llm_guard import make_connection

    def turn(pieces, calls=None):
        _, conn = make_connection()
        conn.features, conn.system_introduced_speakers = {"emoji": False}, set()
        kept, failed = [], Mock()
        if board:
            conn._merge_tool_calls = lambda into, new: into.extend(new)
            conn._finish_response = lambda message, *a: message
            stream = iter([(p, None) for p in pieces] + ([(None, calls)] if calls else []))
            conn._handle_function_result = Mock()
            if calls:  # Only the text before the call matters here.
                conn._merge_tool_calls = Mock(side_effect=InterruptedError)
            conn._board_response(stream, frozenset({"board_show"}), kept, failed, 0, None, conn.sentence_id)
        else:
            conn.llm.response.return_value = iter(pieces)
            conn._finish_response = lambda message, *a: kept.extend(message)
            conn.chat("Hogy telt a napod?")
        spoken = [m.content_detail for m in conn.tts.tts_text_queue.queue if m.sentence_type == "middle"]
        return "".join(spoken), "".join(kept), conn

    return turn


@pytest.mark.parametrize("board", [False, True])
def test_the_leak_is_neither_spoken_nor_kept(board):
    pieces = [LEAK[i:i + 9] for i in range(0, len(LEAK), 9)]
    spoken, kept, conn = streams(board)(pieces)
    assert spoken.strip() == kept.strip() == ANSWER
    logged = str(conn.logger.mock_calls)
    assert "Dropped self-talk" in logged and "allowed emojis" not in logged


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("text", ["Wait, I must use only allowed emojis.", "<think>The user asks", "🙂 <think>hm</think>"])
def test_one_line_instead_of_silence(board, text):
    from core.utils.self_talk import FALLBACK

    spoken, kept, _ = streams(board)([text[:7], text[7:]])
    assert spoken.replace("🙂", "").strip() == FALLBACK and FALLBACK in kept


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("text", ["Let me", "Szia! I", "Wait", "Rendben. Let me try"])
def test_the_held_end_of_a_reply_is_spoken(board, text):
    spoken, kept, _ = streams(board)([text])
    assert spoken == kept == text


def test_a_held_word_is_spoken_before_a_tool_call_and_a_leak_brings_no_extra_line():
    turn = streams(True)
    assert turn(["Szia! Wait"], [{"name": "x"}])[0].startswith("Szia! Wait")
    assert "Hoppá" not in turn(["Let me call the board_show tool"], [{"name": "x"}])[0]
