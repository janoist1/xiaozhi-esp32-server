# The thread ("Fonal")

A small running note of what the child is trying to say or get, so that Robi puts the pieces together instead of judging the last sentence alone. A fast model talks, and the same model in the background keeps the note for it (Talker-Reasoner, arXiv 2410.08328); a question or a thought is voiced only when it is worth it (Inner Thoughts 2501.00383, selective clarification 2512.21120).

## Parts

- `core/thread_note/`: the logic, and nothing of this server. It imports only itself and the standard library (a test proves it), takes the clock and the model from outside, and speaks plain data, so another server can take it as it is.
  - in: `heard`, `tools`, `replied`, `over`, `leave` / `wake`; out: `view()` (note, prompt block, likely words, decisions), a `Job` for the model, and whether a sentence settles what was asked.
  - `note.py` the note and its rules, `keeper.py` the call that writes it, `figures.py` the numbers of a day.
- `core/thread_adapter.py`: reads the connection, asks the model, keeps the record. Its hooks: `llm_request.messages`, `startToChat`, `_handle_function_result`, `close`, and `_judge` and `_phrases_for_turn` of the recogniser.
- `core/thread_settings.py`, `core/admin/thread.py`: the switch and the tab "Fonal".

## A turn

1. The first new words of the child free the note, the first request (the early start or `chat()`) freezes it. A keeper that ends in between counts from the next turn.
2. If a wish is open, something was not understood or the last sentence was not for Robi, a `<thread>` block goes into Moment, with the two freshest wishes at most. Each brings only the rule that applies:
   - of the last sentence: do it if the words now go on with it, ask for the missing piece, or say that only this is still needed. Robi never chooses a picture or a bag for the child. Not certain: never done before it is said clearly.
   - older: never done; offered once, when nothing else is open and no drawing runs.
   - of any age: cannot work (only a used-up limit), was begun, or waits for the drawing before it. The last is begun as soon as the child shows that the other one is there.
   - not understood: one excuse until a clear sentence came, never that it is loud; after that a short answer.
3. Tool results and the question Robi asks are written without a model, and win over it. A picture put on the same bag closes a wish under another name. Only a tool begins a drawing; one that asks back ("Melyik táskára?") has not begun, and one that is refused because another runs puts the wish in the queue.
4. When `chat()` is through, the keeper is asked: old note, the last 4 to 8 turns, tool results. At most 8 s, no retry. New words of the child cut it unless its answer has begun; a wrong answer, or one that comes after something newer, is dropped.

A new wish needs the child's own words that ask for it; the server checks that they were said. A wish that nobody takes up for 3 turns or 90 s is let go, one that the child waives at once; the turns and the time while a drawing may run do not count. A drawing counts as begun until the tool tells its end, the child is glad of it, a new one starts, or 10 minutes have passed. The robot does not report that it is ready, so Robi does not claim that it is still being drawn, and it holds back no other wish.

No keeper in games, lessons and tales, after greetings and commands, with fewer than 40 calls left under a household limit, or for isolated robots. The note lives in memory; a new conversation of the same robot within 2 minutes goes on with it.

**Overheard:** with `overhear` on ([TURN_END.md](TURN_END.md)) words that came while Robi was thinking stand in the block of the next turn, once, at most 3 pieces and 90 s old. They are no part of the note: the keeper does not read them, and no wish comes from them.

With the switch on, the likely words also go to the recogniser, and when Robi has asked for a piece: the expected words end the turn as an `answer`, and a sentence that only repeats what is known counts as `incomplete` ([TURN_END.md](TURN_END.md)).

## Others talk to each other
The keeper marks a sentence that was not meant for Robi (`heard: "aside"`). For the next `OTHERS` = 2 turns the talking model may then answer with "…" alone: nothing is said, the
robot goes on listening, the turn gets the history flag `quiet`, and no waiting phrase comes. The model decides from the words of the turn, and in doubt it speaks. The server does not
offer silence when the sentence holds his name ("robi", "mikrobi"), nor in games, lessons and tales. So the first sentence of others may still get a reply.

**He goes to sleep** without a word when he has answered with silence and the sentence before was not for him either (`may_doze()`; flags `quiet` and `dozed`, `slept_by_itself`). Not if his name was heard since. The wake word, or a drawing that is ready, wakes him, and the first sentence after that is always for him. Off: settings page "Beszédvég", "Elalvás, ha nem hozzá beszélnek".

Measured on the real talks of 2026-12-24/25: none of about 60 sentences for Robi was marked, 7 of others were. Scenarios: `others_talk`, `others_then_child`, `others_child_tells`.

"Mikrobi, aludj" ends the talk without the model wherever it stands in a sentence (`is_sleep_order` in `core/utils/exit_phrases.py`), only with his name beside it.

## The switch

`off` (default), `watch` (the note is kept and shown, nothing else changes; it costs the same), `on`. For the whole server, from the next turn. Off, or any exception in the adapter, gives the same request letter by letter.

The first sentence of a talk has no note. That "Varázsolj valamit!" is asked back and not made up is therefore said in the tool's description (`_NOTES` in `device_mcp/mcp_client.py`), with the switch in any position.

History shows under each turn the note as it stood; it lies in the prompt log and goes with it. The table per day comes from the words of the replies, so it is an estimate, but the same one for days before the switch. Cost comes from the gateway (purpose `thread`, whole server).

## The keeper's model

Invented talks, one call each, on a Mac through the gateway, 2026-12-25 (10 talks, then 4 again after changes to the prompt):

| | median | longest | list price per call |
|---|---|---|---|
| Haiku 5.5 | 3.2 s, 4.9 s | 5.5 s | $0.0004 |
| Sonnet 5.6 | 1.9 s, 2.0 s | 3.9 s | $0.005 |

Sonnet 5.6, the robot's own model: faster here, and it put a misheard bag name together in both runs, Haiku in neither. In the scenarios its calls took 1.2 to 3.5 s.

## Trying it

```bash
python tools/thread_replay.py <history>.jsonl            # what the note would have held, turn by turn; the output quotes the talk
python tools/thread_replay.py <history>.jsonl --figures  # only the numbers, no model
tools/scenarios/run.sh thread_pieces thread_correction   # and the other thread_* cases
```
