"""The model's own reasoning is never spoken; everything else passes unchanged and without waiting."""
import random

import pytest

from core.utils.self_talk import SelfTalk

ANSWER = "🙂 Szívesen! Nekem jó napom volt, mert sokat beszélgettem. Te mit csináltál ma?"
LEAK = (ANSWER + "\n\nWait, I must use only allowed emojis.\n\n<think>The user asks how my day was. I should reply in Hungarian, starting with one "
        "emoji from the list. The previous draft contained a self-correction and an invalid emoji; I must say the answer once, cleanly.</think>"
        "🙂 Szívesen! Nekem jó napom volt, mert sokat beszélgettem veletek. Te mit csináltál ma?")


def run(text, sizes=(1,), names=frozenset({"peti"})):
    talk, out, sizes = SelfTalk(names=names), [], list(sizes)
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
    "The user asks about dogs. I should give a short answer.", "Okay, so I need to fix my previous reply.", "I'll use start_mode now.",
    "<reasoning>short</reasoning>", "Calling board_show now.", "We need to answer in Hungarian.", "Wait, that emoji is not allowed.",
    "Wait, I used the wrong emoji.",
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
    "Let's draw an emoji! Rajzoljunk egy emojit!", "I can't find the tool! Mondd utánam: I can't find the tool!", "Let me use the red tool, please.",
    "I will send you an emoji.", "I have to write my first draft.", "I must write my reply tomorrow.", '"I must use the tool," said Bob the Builder.',
    "Szia! Let me use the tool box! Jó. Let me try! I will help you! Mondd utánam: I will help you! Jó.", "Let me write in Hungarian!",
    "I need to fill in the missing letter: c_t. Mi hiányzik?", "I have to br_sh my teeth.", "The previous answer was good.", "I need to answer the question.", "Calling all children!", "That emoji is funny.",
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


@pytest.mark.parametrize("call", [
    '<invoke name="x"></invoke></invoke>', '<function_calls>\n<invoke name="board_show">\n<parameter name="ops">[{"op": "clear"}]</parameter>\n</invoke>\n</function_calls>',
    '<ns:invoke name="start_mode"><ns:parameter name="kind">quiz</ns:parameter></ns:invoke>', "<tool_call>{\"name\": \"start_mode\"}</tool_call>", "</invoke>"])
def test_a_tool_call_written_as_text_is_never_spoken(call):
    for sizes in ((1,), (2, 5), (7,), (10000,)):
        said, talk = run(call, sizes)
        assert not said.strip() and talk.lost, (sizes, said)
        said, talk = run(f"Szia! Jól vagyok. {call} És te?", sizes)
        assert " ".join(said.split()) == "Szia! Jól vagyok. És te?" and talk.dropped and not talk.lost, (sizes, said)


@pytest.mark.parametrize("text", [
    "<think>I use </invoke> now. Titkos terv.</think> Jó!", '<think>a <invoke name="x"></invoke> b titok</think> Jó!', "<think>titok</thinking> Jó!",
    '<invoke\nname="x">a</invoke> Jó!', '<my_ns:invoke name="x">a</my_ns:invoke> Jó!', '<invoke name="x"/> Jó!', "<INVOKE name='x'>a</Invoke> Jó!",
    '<invoke name="a"><parameter name="k">quiz</parameter> titok </invoke> Jó!', "<tool_calls>titok</tool_call> Jó!"])
def test_only_its_own_end_closes_a_tag(text):
    for sizes in ((1,), (2, 5), (7,), (10000,)):
        assert run(text, sizes)[0].strip() == "Jó!", sizes


def test_a_call_that_never_ends_is_dropped_and_other_angles_stay():
    assert run('Szia! <invoke name="x">{"a": 1', (3,))[0].strip() == "Szia!"
    for text in ("Ez <i>dőlt</i>.", "Az <invokel> nem szó.", "3 <5 és a:b <c:d", "Írd le: <parameters> és <tool>!", "<" + "a" * 400, "<invoke " + "a " * 200):
        for sizes in ((1,), (4,), (10000,)):
            assert run(text, sizes)[0] == text


def test_random_pieces_give_the_same_text():
    rng = random.Random(7)
    for _ in range(300):
        assert run(LEAK, [rng.randint(1, 30) for _ in range(40)])[0].strip() == ANSWER


def test_after_a_leak_english_is_said_again():
    said, _ = run("Wait, I must use only allowed emojis. Let me rephrase. Szia! Let me try! Azt jelenti: hadd próbáljam!", (5,))
    assert said == "Szia! Let me try! Azt jelenti: hadd próbáljam!"


@pytest.mark.parametrize("text", ["Kopp, kopp! Ki az? Kopp, kopp! Én vagyok.", "Let me try! Azt jelenti: hadd próbáljam!",
                                  "Boci, boci tarka! Se füle, se farka! Boci, boci tarka!"])
def test_a_reply_behind_its_thoughts_is_whole(text):
    assert run("<think>The user wants a song.</think>" + text, (6,))[0] == text


def test_a_new_sentence_after_the_leak_is_said():
    said, _ = run("Szia! Wait, I must use only allowed emojis. Szia! A kutya négylábú állat.", (4,))
    assert said == "Szia! A kutya négylábú állat."


def streams(board):
    """One reply through the real loop, without or with an open board. Returns what is spoken and what is kept."""
    from types import SimpleNamespace as NS
    from unittest.mock import Mock

    from tests.test_llm_guard import make_connection

    def turn(pieces, calls=None, before=None, cancel_after=None, asked="Szia!"):
        _, conn = make_connection()
        conn.dialogue.dialogue = [NS(role="user", content=asked)]
        conn.tts.get_tts_text, conn.tts.store_tts_text = lambda sid: before, Mock()
        if cancel_after is not None:
            def pieces_then_cancel(all_pieces=tuple(pieces)):
                for i, piece in enumerate(all_pieces):
                    if i == cancel_after:
                        conn.client_abort = True
                    yield piece
            pieces = pieces_then_cancel()
        conn.features, conn.system_introduced_speakers = {"emoji": False}, set()
        kept, failed = [], Mock()
        if board:
            conn._merge_tool_calls = lambda into, new: into.extend(new)
            conn._finish_response = lambda message, *a: message
            stream = ((p, c) for source in (((p, None) for p in pieces), [(None, calls)] if calls else []) for p, c in source)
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


@pytest.mark.parametrize("board", [False, True])
def test_behind_a_tool_no_extra_line_when_something_was_heard(board):
    assert streams(board)(["<think>done</think>"], before="Felkapcsoltam.")[0] == ""


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("word", ["Let me", "Jól vagyok"])
def test_an_abort_with_a_held_word_keeps_what_was_spoken(board, word):
    spoken, _, conn = streams(board)(["Szia, Peti! ", word, " try"], cancel_after=2)
    kept = [c.args[1] for c in conn.tts.store_tts_text.call_args_list]
    assert kept and kept[-1] == spoken and spoken.startswith("Szia, Peti!") and "Hoppá" not in spoken


@pytest.mark.parametrize("board", [False, True])
def test_a_held_word_is_spoken_before_the_error_line(board):
    def broken():
        yield "Szia! "
        yield "Let me"
        raise TimeoutError

    assert streams(board)(broken())[0].startswith("Szia! Let me")


@pytest.mark.parametrize("tags", [("<thinking type=\"x\">", "</thinking>"), ("<ns:think>", "</ns:think>"), ("<Think >", "</Think >"), ("<thoughts>", "</thoughts>"),
                                  ("<scratchpad>", "</scratchpad>"), ("<reflection>", "</reflection>")])
def test_other_forms_of_a_think_tag(tags):
    for sizes in ((1,), (2, 5), (7,), (10000,)):
        assert run(f"Szia! {tags[0]}The secret plan.{tags[1]} Jól vagyok.", sizes)[0].split() == ["Szia!", "Jól", "vagyok."]
        assert run(f"Szia! {tags[0]}The secret plan. Never closed.", sizes)[0].strip() == "Szia!"


def direct(board, text, width=6, before=None, judged=False, tags=False):
    """A direct_answer streamed as arguments, without or with an open board: spoken text and what is kept."""
    import json
    from types import SimpleNamespace as NS
    from unittest.mock import Mock

    from tests.test_llm_guard import make_connection

    _, conn = make_connection()
    conn.intent_type, conn.features, conn.system_introduced_speakers = "function_call", {"emoji": False}, set()
    if tags:
        conn.config["voiceprint_local"] = {"enabled": True}
    conn.func_handler, stored = Mock(), []
    conn.func_handler.get_functions.return_value = []
    conn.tts.get_tts_text, conn.tts.store_tts_text = lambda sid: "".join(stored) or before, lambda sid, said: stored.append(said)
    conn._say_judged = Mock(return_value=judged)

    def merge(calls, new):
        while len(calls) <= new[0]:
            calls.append({"id": str(len(calls)), "name": "direct_answer", "arguments": ""})
        calls[new[0]]["arguments"] += new[1]
    conn._merge_tool_calls = merge
    parts, stream = iter([0, text] if isinstance(text, str) else text), []
    for part in parts:  # Plain text, or the number of a call and its answer.
        if isinstance(part, str):
            stream.append((part, None))
            continue
        arguments = json.dumps({"response": next(parts)}, ensure_ascii=False)
        stream += [(None, (part, arguments[i:i + width])) for i in range(0, len(arguments), width)]
    if board:
        conn._board_response(iter(stream), frozenset({"board_show"}), [], Mock(), 0, None, conn.sentence_id)
    else:
        conn.llm.response_with_functions.return_value = iter(stream)
        conn.chat("Hogy telt a napod?")
    return "".join(m.content_detail for m in conn.tts.tts_text_queue.queue if m.sentence_type == "middle"), "".join(stored), conn


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("width", [3, 11, 5000])
def test_a_direct_answer_is_filtered_too(board, width):
    spoken, kept, conn = direct(board, "Szia, Peti! <think>The user asks how my day was.</think> Jól vagyok.", width)
    for text in (spoken, kept):
        assert "".join(text.split()) == "Szia,Peti!Jólvagyok."
    assert "Dropped self-talk" in str(conn.logger.mock_calls) and "how my day" not in str(conn.logger.mock_calls)


@pytest.mark.parametrize("board", [False, True])
def test_a_direct_answer_of_thoughts_only_is_no_silence(board):
    from core.utils.self_talk import FALLBACK

    assert direct(board, "<think>The user asks how")[:2] == (FALLBACK, FALLBACK)
    assert direct(board, "<think>The user asks how", judged=True)[0] == ""
    assert direct(board, "<think>done</think>", before="Felkapcsoltam.")[0] == ""


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("width", [1, 4, 5000])
def test_an_ordinary_direct_answer_is_whole(board, width):
    text = "Szia! Jól vagyok, és te? Let me"
    spoken, kept, _ = direct(board, text, width)
    assert spoken == kept == text


@pytest.mark.parametrize("tags", [False, True])
@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("text", ["Az okos lány elment.\n\nMit \"mondott\" (halkan)? \"Szia!\" :) Jó [így]. Vége", "\"}\nAz okos lány", "Az okos\n)\"}}\nlány.\"}}", "Jó :)))))"])
def test_a_direct_answer_is_spoken_as_it_is_kept(board, text, tags):
    """However the stream is cut, and JSON garbage at the start, within or at the end is in neither of them."""
    for width in (*range(1, 14), 5000):
        spoken, kept, conn = direct(board, text, width, tags=tags)
        assert spoken == kept == conn._clean_response_garbage(text) and not kept.startswith('"'), width


CAT = " A cica is a new drawing, so it replaces the dog.\n\n🙂 Jöjjön egy puha kis cica!\n"
KNOWN = 'Peti is already known, so just chat. Must start with an allowed emoji, differently from "Szia, Peti!"\n\n😊 De jó! Úgy látom, nagyon büszke vagy Pamacsra.'


@pytest.mark.parametrize("sizes", [(1,), (2,), (3, 7), (11,), (40, 3), (10000,)])
def test_english_about_the_task_is_dropped_and_the_hungarian_stays(sizes):
    assert run(CAT, sizes)[0].split() == "🙂 Jöjjön egy puha kis cica!".split()
    assert run(KNOWN, sizes)[0].split() == "😊 De jó! Úgy látom, nagyon büszke vagy Pamacsra.".split()
    assert run("Szia! " + CAT, sizes)[0].split() == "Szia! 🙂 Jöjjön egy puha kis cica!".split()


@pytest.mark.parametrize("text", [
    "The cat is a new picture, so it replaces the dog.", 'A "cica" is a new drawing so it replaces the dog.', "The user is seven years old.", "The user has a dog and likes it.",
    "Must use an allowed emoji."])
@pytest.mark.parametrize("size", [1, 5, 10000])
def test_the_same_forms_in_other_words(text, size):
    said, talk = run(text, (size,))
    assert talk.lost, said


GUEST = """I can answer in English or in Hungarian.
I can answer in English or in Hungarian. Let me tell you a joke!
We can talk, but I usually answer in Hungarian.
Hi John! I speak Hungarian, but I can reply in English and in Hungarian too.
I have a new drawing for you, so just look at the board!
This is a new picture, so just tell me what you see!
It is your turn, so just say a word!
It is my turn, so just wait!
The answer is wrong, so we should try again.
The answer is not right, but we can keep going, so just give it another try!
We should draw a new picture together!
We must draw a picture of your dog!
We have to give the picture to your mother.
I have to ask you a question before I show the answer.
I must say, that is a good drawing!
I must say that it is a good answer!
I should say sorry, my answer was not good.
I need to ask you something about the picture.
The old picture replaces the new one.
If you want a new drawing, we have to clear the board first.
If you need another drawing, just say so, or we can keep this picture.
No, that is not the answer, so just try again!
My name is Mikrobi, and I can draw a picture, so just ask!
The boy said he must draw a picture, so just wait.
The Beatles egy angol zenekar.
The Lion King a kedvenc mesém.
A the szó mit jelent?
It is a new day, so we should start with a short answer.
The cat is a new drawing, so it replaces your dog.
The cat is a new drawing, so I think it replaces the dog.
The song is already known, so just sing it with me!
Peti is already known here.""".split("\n")


@pytest.mark.parametrize("text", GUEST)
def test_what_a_guest_is_told_in_english_is_never_dropped(text):
    for sizes in ((1,), (2, 5), (10000,)):
        said, talk = run(text, sizes)
        assert said == text and not talk.dropped


FOREIGN = [  # With nothing else known about the conversation.
    "I couldn't find my key, so I waited in the rain.", "How do you say this in English?", "Where's Anna?", "The dog is in the garden.",
    "What has hands but cannot clap?", "The more you take, the more you leave behind. What am I?", "I have cities, but no houses.",
    "Yesterday I walked to school, because the bus was late.", "She has lived here since 2020.", "If it rains tomorrow, I will stay at home.",
    "Let it go, let it go! The cold never bothered me anyway!", "Twinkle, twinkle, little star, how I wonder what you are!",
    "We all live in a yellow submarine.", "The Lion King, The Jungle Book.", "Hello, how are you? Nice to meet you!", "I need to answer the phone.",
    "The answer is seven.", "The picture is on the wall.", "The child is happy.", "My favourite movie is Finding Nemo, it is about a fish.",
    "I must go home now, because my mother is waiting for me.", "Ich habe einen Hund, und er ist sehr groß.", "Der Hund ist im Garten, also gehen wir hinaus.",
    "Mi piace il gelato, ma non posso mangiarlo.", "The dog is called kutya in Hungarian.", "You should draw a cat, it is easy!",
    'Mondd utánam: "I must keep the answer short, so I should ask the child."', "A cica is aludt, a kutya is.", "A tale a mese, a story a történet.",
]


@pytest.mark.parametrize("text", FOREIGN)
def test_foreign_speech_survives_without_any_context(text):
    for sizes in ((1,), (2, 5), (10000,)):
        said, talk = run(text, sizes)
        assert said == text and not talk.dropped


@pytest.mark.parametrize("asked", ["Hello Mikrobi!", "Hi robot!", "Tell me a joke!", "Good morning!", "Sing a song!", "Where is Anna?", "My name is John.", "I am from London.",
                                   "Let's play a game!", "Draw a cat!", "Can you draw a cat?", "Thank you!", "Hogy van angolul az, hogy új rajz?"])
def test_english_from_the_user_switches_the_new_rule_off(asked):
    from types import SimpleNamespace as NS

    from core.utils.self_talk import self_talk

    def conn(text, **more):
        return NS(dialogue=NS(dialogue=[NS(role="user", content=text), NS(role="tool", content="the dog")]), **more)

    for here in (conn(asked), conn("Kutya.", lesson=NS(subject="angol")), conn("Kutya.", active_riddle=NS(kind="language"))):
        talk = self_talk(here)
        assert talk.push(CAT) == CAT
    for here in (conn("Most rajzolj egy cicát!"), conn("A kutya is jó, a cica is."), conn("Szia!", lesson=NS(subject="matematika"), active_riddle=NS(kind="quiz")), NS()):
        talk = self_talk(here)
        assert talk.push(CAT) != CAT


def test_a_broken_state_leaves_the_plain_filter():
    from types import SimpleNamespace as NS
    from unittest.mock import Mock

    from core.utils.self_talk import self_talk

    class Broken:
        @property
        def dialogue(self):
            raise RuntimeError("secret")

    here = NS(dialogue=Broken(), logger=Mock())
    talk = self_talk(here)
    assert talk.push("<think>hm</think>Szia!") == "Szia!" and "secret" not in str(here.logger.mock_calls)


@pytest.mark.parametrize("start", ["A cica is a new drawing ", "Let me ", "The user ", "<think>x</think>Szia "])
def test_a_sentence_without_an_end_is_said_after_240_characters(start):
    talk = SelfTalk()
    for piece in [start] + ["and so on "] * 100:
        talk.push(piece)
        assert len(talk.held) <= 240
    assert talk.said.endswith("and so on ")


def test_hungarian_never_waits_past_its_first_comma():
    """Speech is cut at a comma or later, so words that wait no longer than that cost no time."""
    for text in ("A cica, amelyik alszik, a tiéd.", "Peti, gyere ide, a kutya is itt van!", "A kutya is a cica is alszik, a nyuszi nem.", "Most, hogy itt vagy, a tale a mese.",
                 "Is-is, a new kutya, meg a macska.", "Nekem is tetszik, amit mondtál.", "Oké, a képen a cica, a nap, a fa.", "Hát, a the szó, az angol."):
        for n in range(1, len(text) + 1):
            talk = SelfTalk()
            said = talk.push(text[:n])
            assert "," not in talk.held[:-1] and len(talk.held.split()) <= 4, (text[:n], said)


@pytest.mark.parametrize("board", [False, True])
def test_the_cat_through_the_real_loop(board):
    spoken, kept, conn = streams(board)([" A c", "ica is a", " new drawing, so", " it replaces the dog.\n\n", "🙂 Jöjjön egy", " puha kis cica!\n"])
    assert spoken.split() == kept.split() == "🙂 Jöjjön egy puha kis cica!".split()
    assert "Dropped self-talk" in str(conn.logger.mock_calls) and "replaces" not in str(conn.logger.mock_calls)


def test_the_name_of_whoever_talks_is_known():
    from types import SimpleNamespace as NS

    from core.utils.self_talk import self_talk

    for here in (NS(kids_person=NS(name="Peti")), NS(system_introduced_speakers={"Peti", "Nagy Anna"})):
        here.dialogue = NS(dialogue=[])
        talk = self_talk(here)
        assert not talk.push("Peti is already known, so just chat.") and talk.dropped
        assert talk.push("Peti,") == "Peti,"
    assert run("Peti is already known, so just chat.", names=frozenset())[0]  # A stranger's name: said, as anything unclear.


@pytest.mark.parametrize("board", [False, True])
def test_the_loop_knows_what_the_user_said(board):
    text = "The cat is a new drawing, so it replaces the dog."
    assert streams(board)([text], asked="Draw a cat!")[0] == text
    assert text not in streams(board)([text])[0]


@pytest.mark.parametrize("board", [False, True])
@pytest.mark.parametrize("parts, said", [
    (["Szia, Peti! Jól vagyok.", 0, "<think>The user asks</think>"], "Szia, Peti! Jól vagyok."),
    ([0, "<think>The user asks</think>", 1, "Szia, Peti!"], "Szia, Peti!"), ([0, "Szia, Peti!", 1, "<think>The user asks</think>"], "Szia, Peti!"),
    ([0, "<think>a</think>", 1, "<think>b</think>"], None)])
def test_thoughts_beside_a_good_answer_bring_no_extra_line(board, parts, said):
    from core.utils.self_talk import FALLBACK

    spoken, kept, _ = direct(board, parts)
    assert spoken == kept == (said or FALLBACK)
