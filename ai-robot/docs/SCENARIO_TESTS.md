# Scenario tests: trying the robot's behaviour without the robot

`main/xiaozhi-server/tools/scenarios/` plays written conversations against a real, isolated server on the Mac and checks the
replies, tool calls, the board, the family memory and the timing. An exchange takes about 3 s of waiting instead of the 30–60 s
of a spoken one, and scenarios run side by side: 12 scenarios with 29 exchanges take about a minute and 17 model calls.

```bash
cd main/xiaozhi-server
tools/scenarios/run.sh                                   # everything, prints PASS / FAIL with times and model calls
tools/scenarios/run.sh quiz_question story_with_scenes   # some of them (--list shows all)
tools/scenarios/run.sh --say "Mit tudsz?" --say "Rajzolj egy házat!" --shots   # an improvised conversation, no checks
tools/scenarios/run.sh --repeat 3 remembers_yesterday    # three plays, prints 3/3 (scenarios without model calls play once)
MIKROBI_SERVER=~/path/to/other/checkout/main/xiaozhi-server tools/scenarios/run.sh drawing_request   # test another branch
```

Needs: `uv`, Homebrew's `opus`, Chrome (only for `--shots`), a signed-in `claude` CLI and the source of the Pi's AI gateway add-on
(private repository): copy its folder to `~/.config/mikrobi/ai_gateway` or set `MIKROBI_GATEWAY_DIR`. Every run writes a transcript, the model's prompts and the pictures to
`tmp/scenarios/<time>/` (not in git). A failed scenario also keeps its `sandbox/` with the server's log and data.

One pass of a scenario that uses the model proves little. To decide whether a change made something better or worse, play the
affected ones with `--repeat 3` before and after it, and compare the counts.

## What is real and what is pretended

Real: `app.py` and everything behind it, unchanged, in one process per scenario; the prompt, tools, kids' modes, board, memory,
history, sentence splitting; the Pi gateway's own prompt code; the robot's model (`claude-sonnet-5-6`, through the subscription).

Pretended (`isolated_server.py`, `fakes.py`, `robot.py`): speech recognition (the text arrives with the sound), the voice (silence
of realistic length, played 10× faster), the clock, the robot's device key, Home Assistant, the departures service and the robot's own tools. The server
listens on 127.0.0.1 and cannot connect anywhere else. Its data folder is new and empty: no live data, robot or key is involved.

## Chess

The chess service is a program of its own (`mikrobi-chess`, on this Mac only). Cases with `seed: {chess: true}` play against the real one:

```bash
CHESS_URL=http://127.0.0.1:8391 tools/scenarios/run.sh chess_first_moves chess_needs_board chess_without_board
CHESS_URL=http://127.0.0.1:8391 python -m pytest tests/test_chess_service.py   # the recorded answers of the unit tests against the real service
```

One whole game with the real model; the child's moves come from the chess service and are said in changing Hungarian forms. After each reply the spoken
move is compared with the stored game. `--child` and `--robot` are levels, `--talk` mixes in other sentences, `--black` gives the child the black pieces:

```bash
CHESS_URL=http://127.0.0.1:8391 tools/scenarios/chess_game.sh --child 4 --robot 1 --talk
```

`--taps 5` lets the child tap the first five moves on the board, through the real board socket; the board has to show the stored game and the robot has to say
its own move by itself. To see and tap the board in a browser, without a robot or a model (the game is in a temporary folder):

```bash
uv run --no-project --python 3.10 --with aiohttp --with requests --with pyyaml python tools/board_demo.py --port 8394 --chess http://127.0.0.1:8391   # prints the address
```

Without `CHESS_URL` a run of all scenarios leaves them out and says so. All other scenarios run without chess, as the live robot does.

## Staying like the live robot

`server_config.yaml` has the live robot's behaviour settings and tools of 2026-12-22. After a change on the robot, list what differs.
This prints setting names only, never values, and skips credentials:

```bash
<command that prints the live .config.yaml> | uv run --no-project --with pyyaml python tools/scenarios/drift.py
```

The report names the model, the effort and the Claude CLI version here and on the live gateway, and warns when the gateway source is
not the live one. After a gateway update, refresh the copy and `LIVE_SOURCE`, `LIVE_CLI` in `fakes.py`.

## Writing a scenario

One YAML file in `cases/`. The file name is the scenario's name.

```yaml
about: What a person would expect, in one sentence
owner: kids-modes            # who hears about a failure
board: true                  # a board is open from the start
speed: 2                     # optional: slower playback, see the limits below
seed: {family: [{name: Zsófi, notes: [8 éves]}]}   # optional: known family members; memories: [{date, text}]: what Robi remembers; next: <item id> forces a riddle, question or tale; portal: true turns the family portal on; bags: 1 or 2 gives the family so many LED bags, with a pretend cloud for the chooser on the board; thread: on (or watch) switches the thread note on; device: {self.bag.magic: text} is what the device answers to that tool, {without: bag, text: ...} only when that argument is missing
steps:
  - say: Kérek egy kvíz kérdést.
    expect: {mode: quiz, model_calls: 0, reply: hány éves}
  - say: "{answer}"          # or {wrong}: the answer to the prepared riddle or question in play
    shot: true               # with --shots: phone, tablet and desktop pictures of the board
  - next_day: true           # the server restarts at 9:00 the next day and writes its own summary of the day before
  - reconnect: true          # a new conversation on the same day
  - close_board: true        # the board page is closed
  - hide_board: true         # the page goes out of sight and stays connected; after a few seconds it counts as closed
  - show_board: true         # it comes back, and the robot listens as after open_board
  - open_board: true         # it is opened, and the robot listens in silence for up to 5 s: the checks look at what it says or draws by itself
  - wait: true               # the robot listens in silence for up to 5 s, as after open_board: for what it says after its own turn
  - say: Mesélj egy mesét!
    press: 6                 # the child presses the button when the sixth sentence begins
    meanwhile: Egy kutyásat! # what the child adds while the robot thinks (`overhear`), handed to the thread note without the recogniser
  - say: Emlékszel, mit meséltem tegnap?
    expect: {judge: Does the reply recall the football match?}
```

Many sentences with the same expectation, each at the start of a new conversation, need no steps of their own:

```yaml
each:
  confirm: Igen, azt!        # optional: said when the robot asks back instead of starting a mode; the checks then look at the next reply
  expect: {mode: game, item: tictactoe}
  say: [Egy amőbát., Amőbázzunk!]
```

Checks are in `checks.py`: `reply`, `reply_not`, `says` (any prepared wording of a line, such as `quiz.next`), `asks` (which question about the person: `name`, `again`, `confirm`, `age` or `"no"`), `words` (at most), `new_opening` (no earlier reply began so), `tools`, `tools_not`, `board_has`, `board_not`, `notes`, `home`, `home_not`
(regular expressions, one or a list), `item` (the prepared item or game and its move, such as `ask_age`), `mode`, `age`, `model_calls` (at most), `flags` (of the history, `-name` for one that must be missing), `first_s` (at most), `board` (`empty` or least counts
such as `{quiz: 1, choices: 3}`), `scenes`, `solution_hidden`, `family_has`, `family_lacks`. `judge` asks the model a yes/no question
and costs a call: use it only for what a pattern cannot decide. Some things always fail, for example a sentence said twice in a
reply, Chinese characters, or a tool call read aloud.

A failing scenario is a result. Tell the owner of the area; do not loosen the check to make it green.

## Limits

- Times are the Mac's. They show changes and model waits, not the robot's real delay.
- At 10× the speech ends much sooner than for a person, while the model takes its normal time. Where the two compete (pictures
  that follow a tale), set `speed: 2` or lower.
- Not covered: Azure's turn-end detection and phrase hints, interrupting by voice, follow-up listening, recognising who speaks.
- Only the robot can show: microphone, wake word, noise, how the voice sounds, eyes and display, Wi-Fi.

## Speech recogniser

Separate, because it uses the paid Azure key, which the live robot shares. `speech_phrases.yaml` has 30 sentences, spoken by a macOS
voice (free, local).

```bash
tools/scenarios/speech.sh                  # makes the recordings, prints the price, sends nothing
tools/scenarios/speech.sh --send           # sends them; ask the owner first, and not while the robot is in use
tools/scenarios/speech.sh --wavs folder    # real recordings: name.wav with the sentence in name.txt
```

One run is 43 s of sound: 0.2% of the free tier's 5 hours a month, 0.012 USD on the paid tier. The free tier allows one stream at a
time, so the robot may not hear during the run. A clear synthetic voice is the easy case: it finds sentences the recogniser gets
wrong even then. Children and the robot's microphone need real recordings.

## Traps

- At most five steps with `shot` in one scenario: a board allows ten resumes a minute and each step uses two. After that the viewer is
  refused, and the model answers as if there were no board.
- First ask whether the scenario is at fault. Seen so far: a quiz request without an age (the robot rightly asks for it first), a judge
  that did not know what the robot can do, and a repeated sentence in a tale, which is style there and a fault elsewhere.
- Transcripts and history have no punctuation: the server strips it. Do not judge punctuation by them.
- The judge is a model, too. Ask one narrow question and leave room ("up to eight sentences", not "about five").
- `MIKROBI_SERVER` tests the other checkout as it is, uncommitted changes included. The report prints its path.
- This repository is public. Keep names of private repositories, people and addresses out of scenarios and docs.

## Open points (2026-12-22)

Last full run on `ai-robot` 7a825c51: 10 of 12 passed. Both failures are the robot's, and both pass on `feat/kids-modes` 65b1bb39:
`quiz_with_name` and `routine_during_quiz`.

- The pictures of a tale failed in 2 of 6 plays since the settings match the live robot, so one pass of `story_with_scenes` proves nothing.
  Once the model wrote broken JSON in the `board_show` call and the gateway dropped it. Once 620 characters went to the voice as one segment
  and the board stayed on the first picture. Not fixed.
- `drift.py` has not been run on the live configuration. The settings here come from notes and a list of the live tools.
- The Claude CLI on this Mac (2.1.310) is older than the live gateway's (2.1.352).
- `speech.sh` has never been sent to Azure: it needs the owner's OK. Only then is it known whether it works against the real service.
- On the Pi `tests/test_scenarios.py` is skipped, because `time_machine` is not installed there.

## Sessions with simulated users

```bash
tools/scenarios/run.sh --people --jobs 4              # all people of people.yaml, about two and a half minutes
tools/scenarios/run.sh --people shy_5 teen_14
```

A model plays an invented person who has a wish but does not know the robot's commands. Code spoils some sentences the way the recogniser does
(lost first word, misheard name of a game, cut end). Code counts the facts: repeated sentences, equal openings, the turn in which a prepared mode
started, how often the robot asked who is talking. Another model call reads the transcript as that person would and names at most five problems.
Scores of one run move by a point or so, because the talk differs each time: compare the counted facts and read the transcripts (`session.md`).
This tests text only, not the voice, the microphone or the tablet. To compare with an older version, copy `tools/scenarios` into a worktree of it.
