# What the model gets: four layers

Every request holds everything the model may know. It goes out in layers, **the most lasting first**, because a provider can only reuse the beginning of a request: whatever stands behind the first
changed word is read, and paid for, anew.

| Layer | Contents | Changes | Kept by the provider |
| --- | --- | --- | --- |
| **Character** (Jellem) | rules, personality, tools, two examples of a reply | with a new version | 1 hour |
| **Home** (Otthon) | the people of the home, memories, the board's instruction and tools while one is open, else one fixed text that it is not | about daily | 1 hour |
| **Talk** (Beszélgetés) | what was said in this conversation | grows at its end only | 5 minutes |
| **Moment** (Pillanat) | time and date, the mode in play, notes for this one answer, the sentence to answer | in every turn | never |

- The template `prompts/agent-prompt.txt` marks where Home (`<!-- home -->`) and Moment (`<!-- dynamic -->`) begin; `core/utils/dialogue.py` sends each layer as a system message of its own.
- The gateway (`gateway/common.py: layered`) sets the breakpoints and puts the talk between Home and Moment. With other providers the system messages simply follow each other.
- The example turns (`_inject_tool_call_fewshot`, tool call ids `fewshot_…`) travel as messages, and the gateway writes them into Character. Left at the head of the talk, the model named them as
  things the child had said in 4 of 5 plays; the scenario `examples_are_not_the_talk` watches this.
- `board.with_instruction` adds to Moment, `board.with_layer` puts a text that stays for a while before it.
- The thread note adds its `<thread>` block to Moment, only while something is open or doubtful ([THREAD.md](THREAD.md)).

## Rules for a change

1. Nothing that changes by the minute, by the child or by the answer goes into Character. One changed letter there writes the whole layer (about 17,000 tokens) anew, which costs as much as ten answers.
2. What was said is never rewritten later; the talk only grows.
3. A tool that comes and goes belongs to Home (today those whose names begin with `board_`). Taking a lasting tool out for one answer is dear: it happens only after a refused move and before a tale.
4. A new note for one answer goes into Moment, short.
5. What the model knows about a closed board (`board_offer.closed`) lies in Home, where the instruction of an open one would be. It must stay the same word for word, so it never uses the changing
   wordings of `lines_hu.json`. Opening, closing or hiding the board writes Home anew.

While the robot is quiet the gateway reads the first two layers again every 50 minutes, for ten hours, so that the next talk finds them.

## Seeing it

The private panel's **Prompt** page shows the requests of a turn as they were sent; so does **Mit kapott a modell?** under each turn of **Előzmények**. They are in `data/history/prompts/`, one compressed
file a day, for 14 days (`history.prompt_days`, 0 keeps none), and go with the turn, the day or the whole history when that is deleted. They hold everything the model got, so also the family, the memories
and the scene of a drawing; they never leave the server, and no log has them. The gateway wraps the layers in tags and adds how to write a tool call; that frame is not shown.

`tools/scenarios/run.sh` writes the tokens and the list price of every answer to `gateway.log`.

Measured on 2026-12-25 with a talk of ten sentences: a later answer 0.0045 USD instead of 0.0065 at list price, and it no longer grows with the talk.
