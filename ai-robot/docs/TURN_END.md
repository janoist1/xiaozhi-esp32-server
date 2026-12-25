# How the robot knows that you have finished speaking

The robot must not interrupt, and it must not feel slow. This page describes how the server decides. It holds from `feat/patient-listening` on; the version before it knew only the words, not the situation.

## In short

1. The robot streams the sound. A voice detector (Silero) marks when somebody speaks.
2. Azure turns the sound into text while the child is still speaking.
3. Every 40 ms the server asks two questions: **how long has it been quiet**, and **how long should we wait here**.
4. When the silence is as long as the wait, the turn is over and the answer starts. If the child goes on before that, the text continues in the same turn.

The wait depends on two things: what the conversation is about, and what the words look like. The sound of the voice (intonation) plays no part.

## The waits

| Situation | Wait |
|---|---|
| Ordinary talk: a question, an order of one word ("mesélj"), a greeting, thanks, "igen" or "nem tudom" | 0.9 s |
| Ordinary talk, or after a yes/no question: an order of several words ("rajzolj egy kutyát"). An order that `core/direct.py` serves by itself (the volume, a picture together with its bag) keeps the shorter wait | 1.2 s |
| Ordinary talk: everything else, such as "tegnap este" or "éhes vagyok". It may be the start of a story | 1.6 s |
| After a yes/no question of the robot | 0.8 s; a bare "nem" 1.2 s |
| Quiz, language round | 1.8 s |
| An open question inside a tale | 2 s |
| Riddle, word guessing, a question of the learning mode, a move in a game | 2.5 s |

Some words matter more than the situation:

| What was said | Wait |
|---|---|
| Command ("halkabban", "állj", "mondd újra", the lamp), the right answer, "nem tudom", "feladom", asking for help | 0.6 s |
| A complete move on the board ("B3", "kettő és öt") | 0.9 s |
| A whole answer that is not the right one: one option of the quiz, a number in a lesson, a single word as a riddle guess ("szerintem a macska") | 1.5 s |
| No words yet, also a bare "ööö" that the recogniser leaves out | at least 1.2 s |
| An unfinished sentence ("mesélj egy", "mert", "szeretnék") or a usual beginning ("képzeld", "és utána", "nekem van") | at least 1.8 s |
| Only a time, a place or a person in ordinary talk ("tegnap", "képzeld a kutyám"); after a question of the robot with when, where or who it is a whole answer | at least 1.8 s |
| An order without its object ("tedd fel", "varázsolj a táskára"), "tudod mit?" | at least 1.8 s; after a yes/no question 1.5 s |
| The stream has failed, so there are no words to judge; REST reads the recording afterwards | at least 1.5 s |
| Only a name ("Robi,") | at least 2 s |
| Thinking aloud ("várj", "gondolkodom", "ööö", "várj, megszámolom") | 4.5 s, and it never counts as a wrong answer |

"At least" means that a situation with a longer wait wins. A doubtful answer ("talán a kutya", "a kutya, nem...") is not taken for the right answer, so it gets the full time. So does half a move (one memory card, one axis in tic-tac-toe) and a description ("van négy lába"). In a lesson the server does not know the right number, so every number waits 1.5 s.

Azure drops a lone article at the end: "Tedd fel a ..." comes as "Tedd fel." That is why an order that needs an object and has none counts as unfinished, also with only a place or a person ("rajzolj nekem"). "Igen, tedd fel!" answers a question and is whole.

A "vagy" at the end counts as "or" and is unfinished, but not in "hogy vagy", "hány éves vagy" or "jól vagy", where it means "you are".

**Example.** In a riddle the child says "szerintem ez egy", thinks for two seconds, then says "kutya". The riddle asks for 2.5 s, so it stays one turn. "Kutya" is the right answer, so the robot replies after 0.6 s.

## Tuning without a new build

Single waits can be changed in the server configuration, under the entry of the streaming recogniser. They are read at start, so a restart is enough:

```yaml
ASR:
  AzureStreamASR:
    turn_end:
      waits: {telling: 2000, riddle: 3000}
```

The names are the keys of `WAITS` in `turn_end.py`: `talk`, `telling`, `yes_no`, `quiz`, `riddle`, `lesson`, `game`, `tale`, `thinking`, `command`, `no`, `answer`, `guess`, `move`, `order`, `half_order`, `failed`, `empty`, `incomplete`, `vocative`. A name that is left out keeps the value of the code. An unknown name or a value outside 300 to 8000 ms leaves a warning in the log and keeps the default. Without `waits` everything is as in the tables above. The word rules cannot be changed this way.

## Early start (off by default)

`core/early_start.py` watches when the model could already start: on Azure's final piece, after 0.4 s of silence, when the sentence is whole. The log line says how many starts were possible, whether the last one was kept and how much earlier it was, for example `early start (not made): 1 possible, the last one kept, 1.16 s earlier`. "Not plain talk" names what would have stopped it, such as an open game.

Without the switch that log is all, and no model is called. With the switch `early` on the settings page, or `early_start: true` in the configuration (the page counts first), a draft asks the model at that moment and keeps the answer to itself: no sound, tool, history or game. `chat()` runs as always. When its request is the same, letter by letter, it reads the draft; otherwise the draft is dropped and the model is asked as before. At most two drafts per turn, one at a time, none older than 6 s, none with fewer than 20 calls left under the household's limit, and none while a voice could be recognised or is being learned, or with a memory module that asks somebody. A dropped draft is still a model call: it counts in the daily limit and in the subscription.

**A dropped draft ends at once.** Its connection serves no other request, so dropping it shuts that socket down; the reading thread wakes up and the gateway (from 0.2.6) kills the model process within 0.1 s. Before, the process went on to its end, and the reader noticed the drop only at the next words.

**What it brings** is on the settings page: the seconds from the last word to the first sound of the reply, with the switch on and off, only for turns that a draft can serve (`early` in `turn_stats.json`). On the Mac with the real model, a wait of 1.6 s and six sentences each: median 3.5 s to the first words without it, 2.1 s with it, and also 2.1 s when the child had gone on once.

## The settings page

Admin page (superadmin only), tab "Beszédvég": every wait in seconds, the start of the waiting phrase, and the switches `overhear`, `repair`, `adapt`, `early`, `words` and `doze`. Parents and demo users have no such page or route. Code: `core/turn_settings.py` (what counts), `core/admin/turn_end.py` (labels, messages), `/api/turn-end` and `/api/turn-stats`.

- **What counts, first to last:** the page (`data/admin/turn_end.json`), `turn_end` of the recogniser in the configuration, the code. The page keeps only what was changed there, so everything else still follows the configuration. "Default" on the page is the value without the page.
- **When:** from the next turn, without a restart. A turn that has begun ends by the old values.
- **Limits:** 0.4-8 s for a wait, 2.5-15 s for the waiting phrase. A value outside is refused with a message, and nothing of that change is kept. A damaged file counts as empty.
- **The waiting phrase** counts from the last word, but it never comes sooner than 2.5 s after the end of the turn. After a question that was not spoken it comes after 4 s, whatever is set.
- **How the end is decided** has one way today, these rules. A second one would be one more field beside the switches.
- **The numbers** (below) are those of the household chosen on the page, and can be set to zero there.

## Overhear: what the child adds while the robot thinks is noted (off by default)

`overhear: true`, or the switch "Hallgatózás gondolkodás közben" on the settings page. It counts before `repair`, needs the thread note ([THREAD.md](THREAD.md)) switched on, and holds only plain talk, like the repair. Code: `core/turn_repair.py` (`noting`, `aside()`).

- "tts start" waits for the first sound, so the microphone stays open while the model works. The eyes still think: firmware 2.6.47 shows the listening look only until "stt". Children must not learn that they may talk at any time.
- **The reply goes on as it was asked for.** Nothing is cancelled or asked again, and tools run without waiting. What is heard goes into the thread note as uncertain words; the talker reads them once, in the next turn, and begins nothing because of them alone.
- A reply that is ready waits 1 s at most for somebody who is speaking. The words so far are noted, the rest is lost.
- Noise and "hahó, ott vagy?" are not noted. After an abort, or 20 s without a sound of the reply, a voice is a turn like any other.
- History has the flag `overheard`. Price: as with the repair, the button closes the conversation while the robot thinks.

## Repair: the child goes on while the robot thinks (off by default)

`repair: true` under `ASR.AzureStreamASR.turn_end`, or the switch on the settings page. Code: `core/turn_repair.py`.

The robot closes its microphone on the message "tts start", not on the first sound. Without the repair the server sends it right after the recognition, so a child who goes on is not heard while the model works. With it the message waits for the first sound (the reply, a waiting phrase or the end of the turn), and until then the robot listens.

- **Words come before the first sound:** the first turn is cancelled, its message leaves the history, and both halves are asked as one text. This can happen twice in a row.
- **Only plain talk is held.** A game, a lesson, a tale, an open question and a command are answered as ever.
- **A tool that may act** (everything except a short list of tools that only read) waits while a voice is heard. Then the microphone closes and the turn goes on as without the repair. So nothing runs twice, and nothing that was done is cut off or forgotten.
- **At most two times in a row.** After that the turn is answered as without the repair: a television never stops talking.
- **Without a voice nothing waits:** the first sound goes out as soon as it is ready, as without the repair.
- **Noise** holds a finished reply until it has been quiet for 0.5 s, and for 1.2 s at most. If the recogniser is still working on a voice that has ended, for 3 s at most.
- **No words after all:** a first half that was cancelled is always answered. If the second one brings no words, is dropped or fails on its way, the first one is asked again after 0.3 s without a voice.
- **"Hahó, ott vagy?"** and the robot's name alone are no second half. The reply goes on.
- **A second half that stands by itself** ("Viszlát!", "Játsszunk kvízt!") is not joined. Neither is anything after a first half that has opened a game, a lesson or a question.

Prices: the status line says "listening" while the robot thinks, and a press of the button in that time closes the conversation instead of stopping the reply (firmware 2.6.41).

## More time for somebody who was cut off (off by default)

`adapt: true`, or the switch on the settings page. After a cut-off the waits of ordinary, telling and unfinished sentences grow by x1.3 for this connection, up to x1.8 and 6 s. After three clean turns they go back one step. They are never shorter than the rules say; commands, right answers, moves and thinking time do not change.

## The numbers

`data/admin/turn_stats.json` counts per household, situation and kind: turns, cut-offs, joined ones, how long the child had been silent before it went on, and "hahó" while waiting. No text, no sound, no names; demo users are not counted. Without the repair most cut-offs are not heard and so not counted. Code: `core/turn_stats.py`.

## Late text

Azure is about 0.7 s behind the sound. So a silence alone does not end the turn: the text must also reach the end of the speech, or Azure must have been quiet for 0.45 s and the text must not be late. It is late when the voice reaches clearly further than the words, which happens on a slow network:

- a partial text ends more than 0.5 s before the voice does,
- a final text ends more than 1 s before it (Azure closes a sentence only after 0.6 s of silence, so it has heard that much more),
- there is no text at all, but 0.4 s of voice.

Every new text is judged again. Otherwise (noise in the room, or text that never comes) the turn ends 0.5 s after its wait, but not before 2.5 s of silence (`max_wait_ms`). A turn lasts at most 30 s. The log line of a turn shows with `ahead=` how far the voice reached past the text at the decision.

## Among people who talk (on by default)

The voice detector hears the others too, so there is no silence, and the turn used to run into the 30 s. With `words` (settings page "Mondatvég zajban", or `turn_end.words: false`) the turn also ends when the *words* are over although the voices go on: the text is final and no new word has come for 1.2 s if his name was said, or for 1.6 s in a turn of 8 s or more without it. It is never shorter than the wait the words and the situation ask for. The log line says `by words`. What follows at once is not counted as a cut-off.

Measured on 205 real recordings of 2026-12-24/25 with the live recogniser: 16 of the 19 that ran into the limit now end after 16 s on average (all 19 together); of the 186 others 19 end while words still follow, most of them words of other people. Continuous talk without a pause still lasts 30 s.

`doze` is in [THREAD.md](THREAD.md).

When the stream brings nothing at all for a recording of 1.5 s or more, REST reads it once more. Within 2 s after another turn this happens only if that turn had words and the robot was still silent: then it is the second half of a turn that was cut, and not the echo of the robot.

## Where it is in the code

All under `main/xiaozhi-server/core/`.

| File | Role |
|---|---|
| `providers/asr/turn_end.py` | the table `WAITS`, and `classify()`: what the words look like. Pure Python |
| `kids/patience.py` | `situation()`: which game, tale or question is open; `settled()`: is this already the whole answer. Only reads, changes nothing |
| `providers/asr/azure_stream.py` | `_watch()` compares silence and wait, `_judge()` puts the two together, only when the text or the game changes |

If judging the situation fails, the turn falls back to the waits of ordinary talk. The log has one line for every turn with the kind, the wait, the situation and the silence (`eot=complete/900ms situation=talk silence=...`).

## Limits

- Azure often writes no comma in short speech. So "képzeld", "figyelj", "nézd", "hallod", "tudod" and "várj" at the front are taken off with and without one, and what follows decides. A new rule has to be tried without commas, too.
- What tells something is decided by the kind of sentence, not by phrases: `tells()` looks for a question word, a "?", an imperative or a set phrase, and in doubt says "telling". So "Éhes vagyok." is answered 0.7 s later than a question.
- Words cannot tell everything. "Igen" may be the whole answer or the start of "igen, mert...". The old server then cuts in; the new stack will be able to take back an answer that has not been heard yet.
- The voice detector notices a voice up to 0.4 s late. If a turn ends in that gap, its sound after the last voice becomes the lead-in of the next turn, so that the start of the word is not lost.
- The waits are starting values. Real children on the real robot decide them.
- The web demo has its own copy of the rules (`core/demo/turns.py`), see [WEB_DEMO.md](WEB_DEMO.md).

## Testing

- `tests/test_asr_turn_end.py` checks the word rules, `tests/test_patient_listening.py` plays speech and pauses through the real decision with a fake clock. Neither needs Azure or a robot.
- `ai-robot/tools/asr_stream_bench.py` plays sound files through Azure and prints the end of speech, the decision and the text. It costs a little money.
- For tuning, compare two numbers: how often a pause cuts the child off, and how long the robot waits after the real end. Lowering one usually raises the other.
