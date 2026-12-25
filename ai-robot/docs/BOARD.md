# Mikrobi board (household prototype)

The private admin panel's **Tábla** tab shows the selected robot's link. Anyone with the link can view its board. Keep it private. Rotating the link disconnects current viewers and invalidates the previous URL.

Set the public HTTPS address of the HTTP listener (normally port 8003 behind the tunnel) in `data/.config.yaml`. Without a valid HTTPS address the tab shows a setup hint and the server cannot create or rotate links.

```yaml
board:
  public_base_url: https://robot.example.org
selected_module:
  Intent: function_call
```

- Public GET `/board/{token}` and `/board/{token}/manifest.webmanifest`, assets `/board/static/board.js`, `board.css` and `icon.png`, WebSocket `/board/{token}/live`. Keep token paths out of proxy logs.
- Private GET `/api/boards` returns device, name, URL and an SVG QR code per row. With no valid public address, `url` and `qr` are null and `hint` gives the configuration instruction. Without Segno, `qr` is null. POST `/api/boards/rotate` accepts `{"device":"aa:bb:cc:dd:ee:ff"}` with the usual JSON and `X-Robi-Admin: 1` headers.

Both admin endpoints use the selected `scope`. Tokens in `data/admin/board.json` are bound to a device, scope, household, profile and assignment generation. Keep `data/admin/board.generations.json` alongside it. The server persists generation changes first so restoring an older token file cannot undo revocation. Links without generations expire on upgrade. If the link store is unreadable, all links are disabled. Open **Tábla** and create new links. Removing or reassigning a device invalidates its link, disconnects viewers and clears the scene and replay log. The server checks the allowlist on reload, periodically for idle tabs and on public page and WebSocket requests.

Scene and replay data stay in memory (the requests to the model, which name them, are kept for 14 days: [PROMPT_LAYERS.md](PROMPT_LAYERS.md)). A drawing is stored only when somebody asks for it ("Tedd el a rajzot!"): the `board_keep` tool writes its draw operation to `data/drawings/`, 50 per household, and comes with the `board_show` grant. It finds, shows and deletes them too. Before a deletion the server asks in fixed words of its own, with the child, the day and the title ("Bence tegnapi rajzának ez a címe: Cica a kertben. Biztosan töröljem?"). It deletes only when that question was heard to its end as the last thing the robot said, and the very next sentence is a clear yes within a minute. A question worded by the model never counts. The server carries out such a yes itself, before any game, lesson or model call, and says what really happened: deleted, already gone, or not possible now. Any other answer goes to the model as usual. For `board_show`, tool logs, reports and saved turn history retain only operation counts, known operation types and outcomes alongside normal call metadata. For `board_keep` the saved turn history holds the whole call and its result, so also the title, date and child's name of a drawing, like `family_memory`. They stay there after the drawing is deleted. The log has its arguments only at DEBUG level, and only the action at INFO. Spoken explanations and user messages follow the usual conversation history settings.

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

An isolated robot needs an explicit `board_show` entry in its device's `grants` list in `households.yaml`. With function calling enabled, the server includes the tool and its instruction only when the robot has permission and the board is open. While it is not, one short fixed text in the layer Home tells the model so (`board_offer.closed`), for robots that have a valid link and the grant.

`board_show({"ops":[{"op":"clear"},{"op":"text","id":"title","text":"Törtek"}]})` accepts only operations. The authenticated robot connection starts a board session and supplies the device and turn. The tool queues a validated batch without waiting for paint. A spoken preamble yields RECORD. A silent call, unavailable viewer, invalid batch or busy board yields REQLLM. A batch that is ready before the first sound of its reply waits for that sound; if the reply is cut off first, it is dropped.

Each WS text message carries one `{v:1,session,seq,turn,ops}` frame. The viewer messages are `{"v":1,"resume":0}` (or the last applied sequence), `{"v":1,"ack":1}` after paint, a tap in a game of chess, and `{"v":1,"seen":1}` or `0`: whether the page is visible (see "Open means visible"), after the socket opens and at every change. The page sends `seen` only if the server put `data-seen="1"` on `<body>`, because a server that does not know it ends the connection. Use 1–12 operations per batch, at most 8 KiB, four batches per second and 120 per session. Clear goes first. IDs upsert within their original type.

A robot reconnect starts a new session. Connected tabs receive a clear batch at sequence 1, turn 1. Page loads and WebSocket upgrades share a limit of 16 pending initial link checks. Excess requests and checks that exceed five seconds receive HTTP 503. The server accepts up to three viewers per board and 32 total, including upgrades in progress. Excess upgrades receive HTTP 429. Each viewer can resume once per second with a burst of two. Each link also allows ten resumes per rolling minute across reconnects. Excess resumes close the socket with code 4008. Upgrades, sends, pings, pongs and explicit closes each have a five-second deadline.

Supported operations are clear, text, markdown, math, shape, svg, diagram, image, draw, quiz, grid and highlight; chess and tiles come only from the server. A grid is `{id, columns (2-4), cells (1-16 short texts), marked (cell indexes)}`, and optionally `headers: true`: letters above and numbers on the left, and cells that are not marked stay empty. `cells` still holds their names (A1, B1, ...), because a page opened before the update ignores the field and shows them. Only the server's games use a grid, the model is not told about it. Vector assets are `pizza4` (clockwise from upper right), `halves` (right first), `tenframe` (reading order) and `line10` (0–10). Parts start at 1. An `image` is one of the ready pictures in `core/board/art/`; a picture has no parts to highlight.

## The page

One slim bar (title, the note about AI, connection sign, full-screen button) and the **stage**, `<main id="stage">`, which has the rest of the screen and is a
size container. A new view is a direct child of the stage with the class `view`: it fills the stage, and `hidden` takes it away (chess does this). Inside,
measure with `cqw`, `cqh` and `cqmin` and ask `@container stage (orientation:portrait)`; never use the size of the window. A view that is not made of
pictures, words or a quiz must also count as content where `render()` decides `idle`, or the waiting picture stays on top.

Pictures (`#drawing`), words (`#copy`) and a quiz share the stage; the classes `pictures`, `words`, `questions` on it say what is there. Every child of
`#drawing` is a size container of its own. `fit()` in `board.js` then picks the largest letters with which everything has room; at 1.15rem it stops and the
stage scrolls. A picture alone gets a blurred copy of itself around it, because it is 4:3 and the screen is not.

Without content the page shows Mikrobi waiting; a title that comes alone is his line. After 30 s without a connection he sleeps. Both pictures are loaded from the start.

**Full screen** needs a touch. The waiting picture asks for one until it has worked once, afterwards there is only the button in the bar. An iPhone has no
such function: there the page says how to put the board on the home screen, where it opens without browser bars. Its manifest names the secret address.
It is served only under that address, and the page links it only on those devices, because Chrome on Android sends the manifest of an app that it installs to
Google. After the link is rotated the icon on the home screen opens nothing and has to be made again. The screen stays on while the page is visible.

## Open means visible

The server announces with `data-seen="1"` on `<body>` that it understands `seen`. A page sends `{"v":1,"seen":0}` when it goes out of sight (`visibilitychange`) and `{"v":1,"seen":1}`
when it comes back. After it connects or reconnects while hidden, it sends `seen: 0` at once, before `resume`: a page that says so first within 3 s was never open. A page
that never sends it counts as visible. More than four such messages a second or 60 a minute close the socket with code 4008.

- `hub.connected()` (`boards.connected(conn)`): somebody can see the board, on any device. It decides what the robot says, which tools the model gets, and what may begin.
  A page counts as open for 3 more seconds after it was hidden.
- `hub.attached()` (`boards.attached(conn)`): any page is there. It decides what is drawn: a hidden page gets every frame, so it is right when it comes back.
- A page that comes back is a board that opens: what waited for it begins.

## Pictures

**Ready pictures** are SVG files in `core/board/art/`, served at `/board/static/art/{name}.svg` to anyone (cached for an hour). The file name is the
manifest: the server only accepts names that exist there.

- `story-*`: backdrops for `draw`. Twelve illustrations and four plain ones (sky, room, space, underwater).
- `learn-*`: opens a topic in a lesson. The model picks one with `image`.
- `quiz-*`: beside a quiz question. The questions are assigned in `config/assets/kids/covers_hu.json`.
- `riddle-<category>`: beside a riddle until it is solved. Then the answer's emoji takes its place.
- `part-*`: single objects, some cut out of the pictures by `tools/board_parts.py`. They replace the emoji they stand for (table in `parts.py`).
- `set-*`: ordinary things from Microsoft Fluent Emoji (MIT), made to fit by `tools/board_set.py`. They are served like the parts.

The style sheet for new pictures is `core/board/art/README.md`. `tests/test_board_art.py` rejects anything but plain shapes and gradients, and covers
that show an answer (keep its `SHOWN` list true when a picture changes). A new backdrop also needs a line in `board.SCENERY` and its ground, horizon and sky in `stage.py`.

**Drawing during a conversation.** `{"op":"draw","id":"pic","back":"meadow","parts":["🏠 60 50 55","🐕 25 70 25 flip"],"alt":"Kutya a ház előtt"}`:
a backdrop and 1-16 parts, back to front. A part is an emoji, its centre in percent and its size in percent of the height; `flip` mirrors it. The characters
(robot, children, princess, teddy, cat, dog, fox, bear, rabbit, dragon, T-rex, unicorn, snowman) take a mood as one more word, `🤖 50 60 50 sad`: happy, sad,
surprised, angry or sleepy, before or after `flip`. `core/board/faces.py` draws the face and `/board/static/art/part-robot-sad.svg` serves it. Before
anything reaches the page, `faces.tidy` brings a part into this form: a mood before the numbers, a Hungarian word, capitals or punctuation cost nothing, and unknown
words are left out.

After the mood a figure can take a pose: `bed` lies tucked up in a bed (every character), `kick` kicks a ball (boy, girl, robot), `run`, `wave`, `jump` (also flies)
and `hold` (everybody but the teddy and the snowman) and `sit` (people and the robot; an animal sits anyway). Who runs or jumps goes to the left, with `flip` to the right. When two run and neither has a `flip`, the stage turns them so that the first one written runs after the second. A dragon placed well above the ground flies without the word. What flies above a building covers at most about a fifth of it: both get smaller and the building lower. The castle of the `castle` backdrop cannot move, so `story-castle-empty` and a castle part take its place then. Everything that stands has a shadow at its feet wherever the stage moved it; a dragon in the air has none.
Last comes at most one relation to another part by its number: `on 2`, `behind 2`, `holds 3`. `core/board/poses.py` and `figures.py`
make these pictures from the same art (`part-bear-sleepy-bed.svg`) and `arrange` repairs the layout: a sleepy or `bed` character on a 🛏 is laid into it and
the 🛏 goes. A sleepy figure in a drawing on `night` or `room` goes to bed without being told, unless a thing in the picture could be where it sleeps
(`tucked`; not in tales). The ⚽ moves in front of the kicking foot (the figure turns towards it), a rain cloud goes up and behind everything (not in a room, and not in a row of weather signs). A pose a figure has no
picture of is dropped and named in the tool result. The server picks the backdrop: with 🌧, ⛈ or 🌦 a day sky becomes `story-meadow-rain.svg` without its
sun, unless there is a 🌈; with a ☀️ of its own `story-meadow-sunless.svg`, so that there are never two suns. A house drawn on `yard` or a castle on
`castle` moves the scene to the meadow, because those backdrops show one already, and a shark goes from the beach of `sea` to `underwater` if everything in the picture lives in the water. Scenarios with pictures: `drawing_weak_1` to `_4`; at most five
requests each: with six, the model did not draw the sixth in any play (probably the limit on reconnects within a minute). A tale gets the poses
and the weather, but keeps the backdrop it names.

A mood on anything without a face gives the plain picture, and the tool result names it so that the model claims no feeling. A skin tone on a child
picks one of three skins. The model
knows every emoji, so there is no list to send and nothing can be missing: emojis without a drawing of our own use the emoji font of the viewer's device.
`alt` is the heading when there is no title.

**The stage.** The scene, its log and the model's note keep the model's own numbers. Only the frame for the page gets a `stage` (`core/board/stage.py`, pure
functions, called by `Board.sent`): feet on the ground of the backdrop, sizes that fit together, nobody in front of a face, the sun and the moon in free sky, food
on a table, far things on the far shore, shadows, and one light for everything (`night` with 🌙, `evening` with 🌇, `rain`, `winter`). Figures take
only a third of that light and their faces a tenth. The stage names the picture of every part, so the page has no table of its own: ours, then the set, then the
emoji of the device (`parts.py`). It corrects clear mistakes and leaves the rest. `pictures.py` makes every picture when it is first asked for, for example
`part-dog-happy-run-tail-night`. The model cannot send a `stage`: the validation refuses it.

**The living picture.** `draw()` in `board.js` lets the parts appear one after the other, all within about 2.3 s, then tails wag, eyes blink, smoke rises, stars, rain, snow and
waves move. Only `transform` and `opacity` change. A drawing that comes again stands still, and of an addition only the new parts appear. With
`prefers-reduced-motion` nothing moves.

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

## The LED bags' pictures

Children choose, put on and take off the bags' animations by voice ("Nyisd ki a varázstáskát!", "Kérem a hármast!", "Vedd le a kettest!"). The board shows
up to six numbered tiles: the bags, the topics, the pictures of a topic or a search, or what is on a bag. Nothing is tapped. The spoken and shown name is
`NAME` in `core/board/bag_view.py`; nothing else depends on it.

```yaml
bag_board:
  url: https://bags.example.org   # with an empty url or token there is no tool, no prompt text and no picture route
  token: "..."                    # secret, read only
```

- `core/board/bag_api.py` only reads: bags (kept for a minute), one bag (always asked anew), catalog (10 minutes), GIFs (a day, 16 MiB in all). It runs in
  its own threads with short deadlines. When the service is away, an older answer is used where there is one. Nothing is polled.
- `plugins_func/functions/bag_board.py` is the tool. It is offered where the service is configured, the robot has a valid board link and the four
  `self_bag` tools it needs, and it comes with the `board_show` grant. It stays offered while the board is closed: a tool that comes and goes would write the most lasting
  layer of the prompt anew ([PROMPT_LAYERS.md](PROMPT_LAYERS.md)). Then it prepares the page, asks for the board, and the page opens with the board (`board_offer.View`). What needs no
  picture to be seen is left to the `self_bag` tools (`bag_view.CLOSED`). The robot does every change, and its own words are what the model may claim.
  The bag is read again afterwards. A change goes on when the child cuts the turn off, and a second one is refused until it is done.
- A number means the page that was on the board when the child spoke. An unknown or outdated number is refused, never guessed.
- Taking a picture off needs a yes to a question that the server asks and remembers, by the rules of `board_keep`. It is taken off the bag only. Nothing
  is ever deleted from the gallery or the family's own pictures. The built-in animations (slots 50-61) are one tile that can be played, not removed.
- The operation is `{"op":"tiles","id":"bags","view":"topics|gallery|bag|bags","title","bag","page","pages","round","items":[{"n","name","pic","state"}]}` with
  1-9 items and the states `""`, `on`, `playing`, `busy`. It stands alone, and only the server sends it: `board_show` refuses it.
- `pic` is a random key. `GET /board/{token}/pic/{key}.gif` answers only for keys that the server has put on that very board. The server loads the GIF
  itself: https, from the configured service or the public gallery, no redirect, at most 512 KiB. The page never learns an address or the token.

Scenarios: `bag_board_*`.

## Standalone demo

From the repository root, with the server dependencies available, run

```sh
cd main/xiaozhi-server && python3 tools/board_demo.py --port 8013
```

The script binds only to 127.0.0.1 and prints an ephemeral URL. The first viewer starts the fixture and four more steps spaced 1.5 seconds apart. Restart the script for a fresh walkthrough. `--scene grid` shows one kind of content only (`--help` lists them), to look at it in every size of screen.
`--bags FOLDER` shows the four views of the LED bags' chooser in turn, with the GIFs of a gallery folder (`index.json`, `64x64/*.gif`).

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
