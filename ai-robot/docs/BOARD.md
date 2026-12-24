# Mikrobi board (household prototype)

The private admin panel's **Tábla** tab shows the selected robot's link. Anyone with the link can view its board. Keep it private. Rotating the link disconnects current viewers and invalidates the previous URL.

Set the public HTTPS address of the HTTP listener (normally port 8003 behind the tunnel) in `data/.config.yaml`. Without a valid HTTPS address the tab shows a setup hint and the server cannot create or rotate links.

```yaml
board:
  public_base_url: https://robot.example.org
selected_module:
  Intent: function_call
```

- Public GET `/board/{token}`, assets `/board/static/board.js` and `/board/static/board.css`, WebSocket `/board/{token}/live`. Keep token paths out of proxy logs.
- Private GET `/api/boards` returns device, name, URL and an SVG QR code per row. With no valid public address, `url` and `qr` are null and `hint` gives the configuration instruction. Without Segno, `qr` is null. POST `/api/boards/rotate` accepts `{"device":"aa:bb:cc:dd:ee:ff"}` with the usual JSON and `X-Robi-Admin: 1` headers.

Both admin endpoints use the selected `scope`. Tokens in `data/admin/board.json` are bound to a device, scope, household, profile and assignment generation. Keep `data/admin/board.generations.json` alongside it. The server persists generation changes first so restoring an older token file cannot undo revocation. Links without generations expire on upgrade. If the link store is unreadable, all links are disabled. Open **Tábla** and create new links. Removing or reassigning a device invalidates its link, disconnects viewers and clears the scene and replay log. The server checks the allowlist on reload, periodically for idle tabs and on public page and WebSocket requests.

## Pairing by QR code (off by default)

The robot shows a QR code, a tablet scans it and stays connected to this robot's read-only board. The private link keeps working beside it. The robot needs its own device key and firmware that announces `mikrobi_board_qr`.

```yaml
board:
  pairing:
    enabled: true
    public_base_url: https://robot.example.org  # Optional if board.public_base_url is set. An https origin without a path
    trusted_proxies: [127.0.0.1]                # Where the tunnel connects from
```

It also needs a household list. If anything is missing there are no routes and no files. Forward `/tabla`, `/tabla/*` and `/board/static/*` to the public listener, preserving the Origin header.

- Public: page `/tabla`, state `/tabla/api/state`, `POST /tabla/pair`, WebSocket `/tabla/live`. The code is 10 characters after `#`, works once within 3 minutes, and ends with the robot's connection. Only its hash is kept, in memory.
- Private: with the feature on, each row of `/api/boards` has a `paired` list. POST `/api/boards/unpair` takes `{"device":…,"id":…}`, `/api/boards/unpair-all` takes `{"device":…}`. Both close the open boards at once, also when the file cannot be written; then the answer is an error and the server tries again every second and once more when it stops. If it is killed before that, a removed browser may come back; if neither file could be written, the browsers' file is deleted and everybody has to pair again.
- `data/admin/board_pairings.json` keeps per browser the hash of its key, the assignment, a coarse name, two days, and whether the robot has announced it. Keep `board_pairings.generations.json` alongside it: an older file, or one without its counter, brings nobody back. Five browsers per robot; one unused for 30 days gives way to a new one, and 90 days without use end a pairing.

At the robot (`core/board/voice.py`) the server understands these whole sentences itself, without the model, and leaves an open game, tale or lesson as it is:

- **A code:** "Mutasd a táblán!", "Kérek kódot a táblához!", "Csatlakoztasd a táblát!", "Mutasd a QR-kódot!". With an open board "Mutasd a táblán!" is about a drawing and goes to the model. The server keeps the conversation open while the code lives. On firmware without the feature these sentences work as before.
- **The news:** "Csatlakozott egy új tábla. Ha nem ti voltatok, mondd: Válaszd le a táblákat!" comes in a quiet moment. It is stored together with the new browser and comes again, at the latest in the next conversation, until it was heard to its end.
- **Removing:** "Válaszd le a táblákat!" removes all paired browsers at once and cancels a shown code. It asks nothing back, needs no special firmware, and leaves the private link alone.

Replace the household file atomically (write a new file beside it, then rename). One that is read half-written looks like a changed assignment and unpairs every browser for good, as it also ends the private links.

The text of a code goes to the robot only in its `board_qr` message, never to the model, the voice, the history or a log.

Scene and replay data stay in memory. A drawing is stored only when somebody asks for it ("Tedd el a rajzot!"): the `board_keep` tool writes its draw operation to `data/drawings/`, 50 per household, and comes with the `board_show` grant. It finds, shows and deletes them too. Before a deletion the server asks in fixed words of its own, with the child, the day and the title ("Bence tegnapi rajzának ez a címe: Cica a kertben. Biztosan töröljem?"). It deletes only when that question was heard to its end as the last thing the robot said, and the very next sentence is a clear yes within a minute. A question worded by the model never counts. The server carries out such a yes itself, before any game, lesson or model call, and says what really happened: deleted, already gone, or not possible now. Any other answer goes to the model as usual. For `board_show`, tool logs, reports and saved turn history retain only operation counts, known operation types and outcomes alongside normal call metadata. For `board_keep` the saved turn history holds the whole call and its result, so also the title, date and child's name of a drawing, like `family_memory`. They stay there after the drawing is deleted. The log has its arguments only at DEBUG level, and only the action at INFO. Spoken explanations and user messages follow the usual conversation history settings.

## Known prototype follow-ups

- A timed-out `asyncio.to_thread` lookup can release its slot while the worker is still running. The privacy middleware in `core/http_server.py` can also start a scope lookup before board admission.
- Isolated robots discard the entire tool batch when it contains an unsolicited `board_show`, including otherwise valid calls.
- Malformed legacy `board_show` bodies can reach logs and assistant history without redaction when JSON parsing fails.
- The synthetic `queued: on the board.` status line survives the history filter after the last viewer leaves.
- Generation races (review round 6): a reload on a worker thread can advance the assignment generation between the final
  check in `core/board/routes.py` and `send_str()`, so one stale frame can still reach a revoked viewer; the reload cleanup
  in `core/board/links.py` is deferred to the event loop instead of finishing before the callback returns; and a publish
  already in flight in `core/board/__init__.py` is not rechecked after a generation bump. Likely fix: do the generation
  check and the send under one per-board lock, and run the reload cleanup on the loop before the callback returns.
- If both the generation write and the fallback removal from `board.json` fail, the server blocks the device in memory and retries persistence. A restart before a successful retry can make the old link valid again if the original assignment returns. The allowlist has no independent, durable assignment epoch. Keep public access disabled until storage is working and the affected links have been rotated.

## Voice and wire contract

An isolated robot needs an explicit `board_show` entry in its device's `grants` list in `households.yaml`. With function calling enabled, the server includes the tool and the dynamic prompt instruction only when the robot has permission and a viewer is connected.

`board_show({"ops":[{"op":"clear"},{"op":"text","id":"title","text":"Törtek"}]})` accepts only operations. The authenticated robot connection starts a board session and supplies the device and turn. The tool queues a validated batch without waiting for paint. A spoken preamble yields RECORD. A silent call, unavailable viewer, invalid batch or busy board yields REQLLM. A batch that is ready before the first sound of its reply waits for that sound; if the reply is cut off first, it is dropped.

Each WS text message carries one `{v:1,session,seq,turn,ops}` frame. The only viewer messages are `{"v":1,"resume":0}` (or the last applied sequence) and `{"v":1,"ack":1}` after paint. Use 1–12 operations per batch, at most 8 KiB, four batches per second and 120 per session. Clear goes first. IDs upsert within their original type.

A robot reconnect starts a new session. Connected tabs receive a clear batch at sequence 1, turn 1. Page loads and WebSocket upgrades share a limit of 16 pending initial link checks. Excess requests and checks that exceed five seconds receive HTTP 503. The server accepts up to three viewers per board and 32 total, including upgrades in progress. Excess upgrades receive HTTP 429. Each viewer can resume once per second with a burst of two. Each link also allows ten resumes per rolling minute across reconnects. Excess resumes close the socket with code 4008. Upgrades, sends, pings, pongs and explicit closes each have a five-second deadline.

Supported operations are clear, text, markdown, math, shape, svg, diagram, image, draw, quiz, grid and highlight. A grid is `{id, columns (2-4), cells (1-16 short texts), marked (cell indexes)}`, and optionally `headers: true`: letters above and numbers on the left, and cells that are not marked stay empty. `cells` still holds their names (A1, B1, ...), because a page opened before the update ignores the field and shows them. Only the server's games use a grid, the model is not told about it. Vector assets are `pizza4` (clockwise from upper right), `halves` (right first), `tenframe` (reading order) and `line10` (0–10). Parts start at 1. An `image` is one of the ready pictures in `core/board/art/`; a picture has no parts to highlight.

## Pictures

**Ready pictures** are SVG files in `core/board/art/`, served at `/board/static/art/{name}.svg` to anyone (cached for an hour). The file name is the
manifest: the server only accepts names that exist there.

- `story-*`: backdrops for `draw`. Eleven illustrations and four plain ones (sky, room, space, underwater).
- `learn-*`: opens a topic in a lesson. The model picks one with `image`.
- `quiz-*`: beside a quiz question. The questions are assigned in `config/assets/kids/covers_hu.json`.
- `riddle-<category>`: beside a riddle until it is solved. Then the answer's emoji takes its place.
- `part-*`: single objects, some cut out of the pictures by `tools/board_parts.py`. They replace the emoji they stand for (table in `board.js`).

The style sheet for new pictures is `core/board/art/README.md`. `tests/test_board_art.py` rejects anything but plain shapes and gradients, and covers
that show an answer (keep its `SHOWN` list true when a picture changes). A new backdrop also needs a line in `board.SCENERY`.

**Drawing during a conversation.** `{"op":"draw","id":"pic","back":"meadow","parts":["🏠 60 50 55","🐕 25 70 25 flip"],"alt":"Kutya a ház előtt"}`:
a backdrop and 1-16 parts, back to front. A part is an emoji, its centre in percent and its size in percent of the height; `flip` mirrors it. The characters
(robot, children, princess, teddy, cat, dog, fox, bear, rabbit, dragon, T-rex, unicorn, snowman) take a mood as one more word, `🤖 50 60 50 sad`: happy, sad,
surprised, angry or sleepy, before or after `flip`. `core/board/faces.py` draws the face and `/board/static/art/part-robot-sad.svg` serves it. Before
anything reaches the page, `faces.tidy` brings a part into this form: a mood before the numbers, a Hungarian word, capitals or punctuation cost nothing, and unknown
words are left out.

After the mood a figure can take a pose: `bed` lies tucked up in a bed (every character), `kick` kicks a ball (boy, girl, robot). `core/board/poses.py`
makes these pictures from the same art (`part-bear-sleepy-bed.svg`) and `arrange` repairs the layout: a sleepy or `bed` character on a 🛏 is laid into it and
the 🛏 goes. A sleepy figure in a drawing on `night` or `room` goes to bed without being told, unless a thing in the picture could be where it sleeps
(`tucked`; not in tales). The ⚽ moves in front of the kicking foot (the figure turns towards it), a rain cloud goes up and behind everything (not in a room, and not in a row of weather signs). A pose a figure has no
picture of is dropped and named in the tool result. The page picks the backdrop: with 🌧, ⛈ or 🌦 a day sky becomes `story-meadow-rain.svg` without its
sun, unless there is a 🌈; with a ☀️ of its own `story-meadow-sunless.svg`, so that there are never two suns. A house drawn on `yard` or a castle on
`castle` moves the scene to the meadow, because those backdrops show one already, and a shark goes from the beach of `sea` to `underwater` if everything in the picture lives in the water. Scenarios with pictures: `drawing_weak_1` to `_4`; at most five
requests each: with six, the model did not draw the sixth in any play (probably the limit on reconnects within a minute). A tale gets the poses
and the weather, but keeps the backdrop it names.

A mood on anything without a face gives the plain picture, and the tool result names it so that the model claims no feeling. A skin tone on a child
picks one of three skins. The model
knows every emoji, so there is no list to send and nothing can be missing: emojis without a drawing of our own use the emoji font of the viewer's device.
`alt` is the heading when there is no title.

The choice was measured on 2026-12-22 on a Mac with Sonnet 5.5 through the CLI, as the gateway calls it, six requests each (sun; house, tree and dog;
fire engine; dinosaur on a beach; solar system; princess and castle at night). Medians:

| | First sentence ready | Picture ready | Output tokens |
|---|---|---|---|
| Raw shapes (before) | 7.0 s | 13.3 s | 1590 |
| `draw` (chosen) | 3.3 s | 6.3 s | 460 |
| SVG written by Sonnet | 12.5 s | 22.4 s | 2340 |
| SVG written by Haiku in the background (2 requests) | not affected | 34-202 s | 1800-2830 |

The CLI was slow and noisy that day, so compare the rows rather than the absolute times. The first sentence got faster because the model has much less to plan.

A tale with drawn scenes starts about as late as with emoji scenes (three runs each: 8.9, 10.0, 7.9 s against 10.0, 9.8, 3.6 s); too few runs to rule out a
small difference.

Everything runs on the existing Claude subscription. Known weakness: sometimes a call lacks its last closing brace (1 of 12 with `draw`, 2 of 12 with shapes). The gateway drops such a call and
the child hears only the sentence. That predates `draw` and belongs in the gateway's `ToolParser`.

## Riddles and stories

The server draws riddles itself and paces the scenes of a story with the playback. See [KIDS_MODES.md](KIDS_MODES.md). A `text` that starts with an emoji is shown as a large picture with a caption.

## Standalone demo

From the repository root, with the server dependencies available, run

```sh
cd main/xiaozhi-server && python3 tools/board_demo.py --port 8013
```

The script binds only to 127.0.0.1 and prints an ephemeral URL. The first viewer starts the fixture and four more steps spaced 1.5 seconds apart. Restart the script for a fresh walkthrough.

## Drawings: replace or add

The server decides (`Board.redraw`), whatever the model remembered to clear: a new drawing clears the board first. It is an addition only when the model
sends the ID of a drawing on the board and keeps most of its pictures. All `board_show` calls of one reply belong together: the server remembers the IDs the
reply put up, and a clear or a new drawing in it removes only what is older. A bare clear empties the board. A running clock stays, an expired one goes.
In a lesson or an open game a drawing sent without clear replaces only older drawings, so a hint picture leaves the open question; a drawing the child
asks for ("Rajzolj ...") replaces everything (`boards.keeps`). An explicit clear of the model is obeyed there, because only the model knows that a
question was answered; the lesson rules tell it when.
The model gets the drawing on the robot's own open board in the dynamic part of the prompt (`drawing_note`), so that "rajzolj mellé egy fát" works.
Drawings are not stored; the note tells the model to say so.
Scenarios: `drawing_requests`, `drawing_replaced`, `drawing_in_parts`, `drawing_title_first`, `lesson_hint_picture`.
