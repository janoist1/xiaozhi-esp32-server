# Children's modes: stories, learning, riddles and quiz (ages 4-16)

One age source, one set of age bands, one check for prepared content and one admin page for all modes. The board stays
optional, except where a game cannot be played without seeing it ("Without an open board" below). Stage 1 is stories, learning, riddles and quiz; stage 2 (games, languages, routine) is at the end.

## What existed

| Mode | Content | Age | Board |
|---|---|---|---|
| Story | live model output, prompt rule 5 | none | none |
| Learning | topic catalogue (grades 1-8) + live output | spoken grade, profile, family age, asks once | yes |
| Riddles | 249 prepared riddles, answered locally without the model | everyone treated as 4 | none |

## Bands

`config/assets/kids/bands_hu.json`: **4-6, 7-9, 10-13, 14-16**. The suggested 10-12 / 13-16 split moved by one year because
the catalogues are already tagged `min_age` 4, 7, 10, 14 (a 13-year-old must not get items tagged 14), and because 14 is
where Hungarian secondary school starts. Each band holds the language, story, avoid and learning rules and the riddle
selection. The rules are in Hungarian: the model gets the same text that the admin page shows.

A riddle band takes the listed tags, so a teenager no longer gets toddler riddles: 4-6 takes tag 4 with difficulty 1-2;
7-9 tag 7, and tag 4 from difficulty 2; 10-13 tag 10, and tag 7 from difficulty 2; 14-16 tags 14 and 10, and tag 7 with
difficulty 3. Current counts per mode and band are on the admin page.

## Prepared content

| Kind | File | Used by |
|---|---|---|
| Riddles | `config/assets/humor/riddles_hu.json` | local game, no model |
| Quiz | `config/assets/kids/quiz_hu.json` | local game, no model |
| Tale outlines | `config/assets/kids/tales_hu.json` | the model retells one when the child leaves the choice to us, or only names a people or region |
| Learning topics | `config/assets/kids/topics_hu.json` | offered by the learning mode |

**Culture.** Hungarian material leads, with its regions and the Hungarian-speaking areas across the borders; the wider world
is clearly present too. `origin` points into `origins_hu.json` (label and group: Hungarian, world, not tied to a culture),
and the admin page shows the mix per mode and band.

**Rights.** Folk or public-domain matter, or our own wording. `source` names where the item or its facts come from; without one
it is our own text. No modern retellings, textbook or NKP text, protected poems or songs.

**Curriculum.** NAT 2020 (Decree 110/2012 as amended by 5/2020) is a guide, not a limit. A topic's `curriculum` names the part
it belongs to; empty means extra. The version, address and reading date are in `topics_hu.json`. The grade-by-grade order of the
2020 framework curricula was seen through local school curricula. No teacher has checked the placement.

### Independent check

Whoever writes an item never approves it. A separate, fresh agent checks every item against
[KIDS_CONTENT_RUBRIC.md](KIDS_CONTENT_RUBRIC.md) and gives `pass`, `fix` or `drop` with a reason and a score. The results are in
`config/assets/kids/checks_hu.json`, apart from the content, with a digest of the exact text (for a tale also
of the origin the robot says aloud). **Only a passed item with a
matching digest is used**, so any edit puts the item back to "unchecked" by itself. The admin page shows status, date, score and
note, also for items that are not in use.

```
python tools/kids_checks.py export out.jsonl [kind ...]    # items without a valid check
python tools/kids_checks.py import results.jsonl
python tools/kids_samples.py out.md                        # fixed live conversations for the same judge
```

The model's own output cannot be approved in advance. The samples (one prepared tale and one three-turn lesson per band, two
free tales) are judged by the separate agent when the prompts, rules or model change.

## Who is there (`core/kids/listener.py`)

The connection keeps one current person (`conn.kids_person`: name, and an age or grade that was said). Nothing here needs a voice. Sleep or a new
connection forgets the person, not the family list. Every mode asks `resolve`:

1. **Who:** a clear introduction ("Zsófi vagyok", "de most én vagyok Zsombi"), or the person the request is for ("az unokámnak, Bencének, hatéves").
   Only a word for a relative or a known family name directly at the request counts, never what the tale is about ("ahol Bencének van egy sárkánya").
   Then whoever introduced themselves earlier: no voice result replaces them. Only then a recognised voice, and last a single learning profile.
2. **Age:** said now, said earlier by the same person, learning profile (grade), family memory, else unknown.

Somebody new takes over at once: nothing of the one before is reused, a running round goes on, and the quiz score starts again. After a finished
round "engem is kérdezz!" starts the round that was offered.

**Asking** costs no model call, comes one question at a time, and only before a riddle, quiz, word guessing, language round or a clear request for a tale.
Tic-tac-toe and memory never ask (see Games):

| What is known | What the robot does |
|---|---|
| Nobody | asks the name (`who.name.play`, `who.name.story`) |
| A name with a known age | greets (`who.hello`) and starts |
| A child somebody asks for, without a name ("Mesélj az unokámnak!") | asks for the child's name (`who.name.other`); a grown-up who gives their own name is greeted and asked once more |
| Several children ("az unokáimnak") | asks nothing and starts at the youngest level (tic-tac-toe and memory: at the middle one) |
| A name without an age | asks the age (`who.age`, about a child somebody asks for: `who.age.other`) |
| A name like one of the household's (`first_names.py`) | asks once whether it is them (`who.confirm`); after a no the name counts as new |
| No answer or a refusal | starts at the youngest level (`who.skip`, `who.skip.name`) and does not ask again on this connection |

**Answers.** The server reads an answer by itself only in the turn right after the question, and only when the whole sentence is one (`understood`): a name, an age, both, yes or no to `who.confirm`,
or a plain refusal. Anything else goes to the model with a `<waiting>` note (`entry.waiting`): what was asked, what waits and what is known. The model
sees to pain, fear or another wish first; if the sentence does answer, it calls `start_mode` with the waiting kind, `who` and `age`. Both count only
when they stand in the child's own sentence (`passed_on.py`), in the child's own form (Hanna, though the model wrote Anna), and what came this way
is never written to the family list. The request waits for two turns of ordinary talk. The time, lights and volume do not end it; another
mode, a stop, "Hagyjuk", the button or sleep does.
An open question ends with the first sound of the reply that answers it, so an aborted turn keeps it. The board says "Kivel játszom?" with each question.

**Names** (`first_names.py`): the exact name, or a pair in the pet-name table of `names_hu.json` ("Zsombi", Zsombor) with exactly one member of the
household, is that person. A pet name without such a pair is somebody else (Boti is not Bori). A mere likeness ("Bense" for Bence) is asked about once.

A lesson for somebody else ("Taníts matekot Bencének, hatodikos!") does not change the age or grade of the current person.

A visitor lives only on the connection. Only a member of the family list without an age gets the one that was said, and only when the name was
clear. Lessons write no notes about a visitor. A probable voice only sets the level, and one of somebody over 16 is ignored. A known adult is not asked
and gets no child rules. Learning keeps its own question about the grade, asked by the model. Jokes keep their own fixed limit.

## Two to four children in turn (`core/kids/group.py`)

`conn.kids_group` holds the players (name, age, level) and whose turn it is. It lives on the connection only: sleep, a new connection or 5 minutes
of silence forget it; guests are not stored and names are not logged. It is a thin layer: quiz, riddle, word guessing and memory keep their rules and
their judging, and the group only chooses the next player and changes the words around the result. Tic-tac-toe, languages and tales are for all at once, at the
level of the youngest. In tic-tac-toe and memory a player of unknown age counts as 7-9. A change of the group counts from the first sound of the reply; with a judged move that the model speaks it counts at once, like the move.

- **Start:** the server acts alone only when the whole sentence is a count ("Ketten játszunk"), names ("Zsófi és Bence vagyunk"), or these with one request.
  "Én Panni vagyok, ő meg a barátom, Marci, ő már hét, és kvízt szeretnénk játszani!" counts, too, but only with the wish and without a grown-up, a pet or a toy.
  Everything else goes to the model, which has `players` in `start_mode`; a name or an age counts only when it stands in the child's own sentence.
  `family_memory` refuses a name only when a group is really meant (`entry.only_to_play`): the server reads one in this sentence, the robot has just asked the
  group for names or an age, or the model passes several players in the same answer. Everything else is stored as for one child.
  When only one name was said, the robot greets that child and asks who else plays. Without names the game starts as for several children before. More than four are offered pairs, and then play that way, too.
- **Age:** family list first, else asked once, at that child's first turn. Without an answer the easiest level, and one level up after two right answers in a row.
  An age said with another name is never given to the one who was asked.
- **Turns:** after a solved or revealed question the same reply asks the next player, at that player's level. After 5 turns each: "Jöhet még egy kör?".
- **A miss** asks another player for help. The next miss, or a "nem", brings the hint or the solution. Nobody loses.
  A wrong shout-in costs nothing: "Most hadd gondolkodjon ...".
- **Who speaks** cannot be heard. An answer belongs to the turn. A shout-in is known only from the words ("Zsombi vagyok, bagoly!", "Zsombi súgott"): it
  counts, and the player gets a new question; the second one in a row brings "Most hadd gondolkodjon ...". An unsure answer praises the team.
  "Nekem is mondj egy könnyűt!" is kept for the next player, who is told so by name.
- **Memory:** a pair keeps the turn, a miss passes it. The board title names the player.
- **Joining and leaving:** a newcomer comes after the current player. Who leaves is asked first, unless they say it with their own name. The last one goes on alone.
- **A child who is no player** ("Marci vagyok, kvízezzünk!") is kept in `Group.guest` and asked whether to join: by the server when the name comes with a plain wish to
  play, else by the model, for which `start_mode` starts nothing before that. A move beside the name counts. Until a yes, a "nem", a player's own name, a wake or the next round, no reply names a player. A tale is for everybody.
- **"Egyedül"** with a wish to play ends the group at once, whoever says it. The game is for one player, with the name just said or without any, and nobody is
  asked for one. It counts only with the wish in the same clause ("Egyedül kvízezek"), or bare as the direct answer to the question whether to join. A bare
  "egyedül" after the call for help lets the first child try again. Anywhere else ("Egyedül öltöztem fel!") it means nothing here. The server does it for a plain sentence; when the model starts a mode in such a turn, it is for one player, too.
- **Goodbye:** at most one fact the server has counted itself: pairs (from two) or a question solved after help.
  The group is over even when the goodbye is cut off. Only a memory of the names stays (`Group.past`), for "Játsszunk megint együtt!" or "Ketten játszunk!".
  Any other start of a game, tale or lesson, a name, an age, "egyedül" or a new conversation deletes it for good. Plain talk does not.
  From the start of a group on, `kids_person` is somebody without a name, so that no child of the home is taken for a guest.
- **The model** reads the players in the `<game>` block, or in `<group>` while no game is open. Do not add sentence patterns for new wordings.

Scenarios: `group_*`.

## Starting a mode (`core/kids/entry.py`)

Two ways lead to the same mode:

1. **Plain requests** ("Játsszunk amőbát!", "kérek egy amövert", "szia robi mondjál egy viccet") are recognised by the server, without the model
   (`modes.route`). One rule for all games, the quiz, riddles, jokes and tales (`core/kids/wish.py`): the stem of the mode's name, a wish, and only small
   words beside them; any other word leaves the sentence to the model. A bare name ("Memóriát!", "Matekot!") counts
   only when nothing is open and the very last thing the robot said allows it, the server's own replies included (`spoken_history.last_reply`). A yes to an
   offer of the model ("Kvízezni szeretnél?" - "Igen, azt!") is for the model: otherwise its history ends with the offer, and it starts the mode again later. Do not grow the lists for single wordings.
2. **Everything else** reaches the model ("Az angol", "Gondolj egy szóra!"), which has one tool, `start_mode`: kind, and language, topic or minutes if
   the child said them. `connection._handle_function_result` starts the mode in the same turn through `modes.enter`,
   the code of the first way, so questions, board and rules are the same. Costs one model call at the start and none after that.

**"Mesélj" can also mean "tell me".** `story_mode.asks_tale` is the only place that knows a clear request for a tale, and the slow voice, the child
rules, the age question and the end of a running game all follow it. Clear: a tale is named ("Mondj egy mesét!", "Mesélj egy történetet a tengerről!"),
"mesélj" stands with nothing to talk about ("Robi, mesélj!", "Mesélj az unokámnak!"), or it is about a little animal ("a kismalacról"). Every other
sentence is an ordinary turn at normal speed. The model answers it ("Mesélj a Holdról!", "Mesélj valamit, mit tudsz csinálni?") or starts the tale with
`start_mode` ("Mesélj a farkasról!", "Mesélj egy sárkányról!", "Esti mese?"), which costs a second round before the first sound. "Folytasd!", "És aztán?",
"Mesélj még!" keep a running tale's voice, and "Folytasd a mesét!" brings it back after something else. While a tale waits for our question, "mesélj" beside
the answer ("Bence vagyok, mesélj!") starts that tale; only a named tale replaces it. With the modes off and in the public demo the voice follows the same rule, but nothing can start a
tale later: there "Mesélj a farkasról!" is answered at normal speed. Scenario: `tale_or_talk`.

- The model only names the mode. Questions, answers and moves never enter its history; it only sees that the mode has started.
- Tales and lessons are told by the model: the tool turns the mode on, and a second model call follows with the `<story>` or `<lesson>` rules.
- A likely but uncertain wish: the model asks one short question ("Kvízezni szeretnél?"). A yes starts the mode, anything else is ordinary talk.
- "Kérlek szépen, tanuljunk angolul!" used to open the learning mode, because that also listens for "tanuljunk". A sentence that names English or
  German and is not about school work is now left to the model (`languages.undecided`).
- Kinds `move` and `stop` belong to an open riddle, quiz or game (see Sounding alive).
- One mode per turn. If other tools were called with it, their results are only recorded; the mode has the last word.
- No `start_mode` for the public demo, with `kids.enabled: false`, or without function calling.

Scenarios: `enter_*` (at least ten wordings per mode), `no_mode_*` (ordinary sentences) and `entry_*` (longer conversations).

## Quiz (`core/kids/quiz.py`)

"Kvízezzünk!" starts it; with a subject ("kvízezzünk matekból") it is a lesson, as before. The server reads a question with three
shuffled choices and judges the answer by itself: the words, "B", "a második" or a number. One wrong try is allowed, then it tells the
answer with an explanation and asks whether to go on. No score is compared with anyone. A question or tale is not repeated until the
band's others were used (`kids_played.json`, per robot). The recogniser gets the open choices and the usual requests as phrase hints; a
riddle's answer never. A riddle answer also counts when it is only spelled as it sounds ("adagáj" for "a dagály"). Several right answers in a row are noticed.

## Games (`core/kids/games.py`)

"Játsszunk amőbát / memóriát / szókitalálót!", or "Játsszunk valamit!" for a short menu. Rules, state and judging are server code, no
model call for a move. A live game sits in `conn.active_riddle`, starts with its first sound and ends after five idle minutes. Afterwards the
robot offers another round.

- **Word guessing** works by voice alone. `words_hu.json` holds the words (checked like all content): category, size and three clues. Every
  miss brings the next clue, then the start of the word, then the answer. "Van benne A betű?" is free. Guesses use the riddle rules.
- **Tic-tac-toe** (3x3, "B2-re teszek" or "a jobb felső sarokba") and **memory** (6, 8 or 12 cards, "kettő és öt") need an open board; without one
  the robot asks for it and offers word guessing meanwhile (see "Without an open board"). The robot always says its move, so a lost viewer does not break a running game.
- Half a place in tic-tac-toe ("Oda alulra! A sarokba!") brings the server's own question about the other half, without the model. Only the next
  sentence can complete it ("Jobbra!"), also when the model passes that one on. A move, a denial, another topic or one more turn forgets it (`TicTacToe.offered`).
  When both halves came among other words, the model may join them: it passes on the whole place, and the server checks both sentences (`TicTacToe.heard`).
- Memory: two clear pairs in one breath ("Egy-négy az alma, kettő-hét a labda!") are played one after the other. When the first is no pair, only that
  one is, because the cards have to be seen. Four numbers that do not fall into two pairs still get "too many".
- Tic-tac-toe strength: ages 4-6 random, 7-9 careful in about 60% of its moves, from 10 always wins or blocks when it can, yet a fork beats it.
  At 4-6 the robot completes its own three only when no other square is free. With an unknown age it does the same until the child has won or drawn
  a round or has asked for a harder one (`games.holds_back`, `conn.kids_warmed_up`). It never says so.
- **Tic-tac-toe and memory start at once,** without the question about name and age. What is known is used; an unknown age plays at the middle level
  (7-9), and "Nehezebbet!" or "Könnyebbet!" moves one step from there (`listener.for_board`). That level and such a wish
  (`conn.kids_board_level`) count only in these two games: for a quiz or a tale the age stays unknown, and the one question is still free.
  These games have three strengths, so 10-13 and 14-16 count as one: a step always changes the game, or the robot says that there is none.
  In a group's memory, everybody at the lowest level moves with the wish, because they share the cards.
- The tic-tac-toe board has the letters A to C above and the numbers 1 to 3 on the left; empty cells are empty.

## Sounding alive

- **Lines** (`core/kids/lines.py`, `config/assets/kids/lines_hu.json`): every spoken line of riddles, quizzes and games has many wordings, drawn like
  from a shuffled bag of the connection: none returns before the others were used, never twice in a row. A new line belongs in the file.
- **Rules only while they are new:** the first two turns explain how to go on, later ones say a few words or nothing. The explanation returns after
  45 s of silence or an impossible move. The robot also reacts to what happened: a picture seen before, pairs in a row, a blocked line.
- **Hesitation:** "öö", "hmm", "izé" are removed before a move is read ("hát" stays, so it is not taken for "hat"). If nothing else was
  said, the robot waits; the second time in a row it says how to go on.
- **Talk about an open game** ("nem értem", "unom", "képzeld..."): a route returns `talk=True`, `humor.current_move` turns it into `game_talk`,
  and the model answers in an ordinary turn while the game stays open. That turn alone gets a `<game>` block (`core/kids/state.py`) with what the
  child knows: never the answer, a hidden card, the word, or which choice is right. Moves still cost no model call.
  A move among other words ("Jó, akkor B2! Az a legjobb.") comes back from the model as `start_mode` kind `move` with the move alone; the server judges
  it like any other, and the model does not learn the result. It must be in the child's own sentence, also when slightly misheard
  (`core/kids/passed_on.py`), so the model cannot solve anything for the child. A refused move takes the tool away for the rest of the turn.
  With a question beside it, also in a language round, the model speaks the result together with an answer (`state.answers_remark`).
  A reason beside the answer ("A tibeti, mert tanultuk!") changes nothing, so the server judges it (`remarks.without_reason`).
  After a turn of the model a bare "igen" or "nem" goes to the model again, since it answers its question. The server must not answer it: its replies in a game are not in the history, so a second "Unom." would look like a repeated one and end the game. Exit and stop phrases never go that way. The model ends a game with `start_mode` kind `stop`; the goodbye is the server's. A tale, a lesson
  or another mode replaces the open game. A right answer beside that wish (the argument `answer`; `topic` is only a subject) is confirmed first and counts like any other. It must stand on its own in the sentence (`remarks.right_beside`); after a doubt, a second guess or a mere mention nothing is confirmed. When the sentence is
  nothing but an answer and a plain wish after it ("A csiga! Másikat!", "Panni vagyok, nyolc, nehezebbet!", "a csiga kérek még egyet"), the server does both without the
  model (`remarks.with_wish`). A wrong answer beside a wish for the next one of the same game gets the solution first, as after giving up, and in a group the turn passes on.
  Without punctuation the answer must be word for word that of the game, and after a number ("nyolc másikat") the wish must begin with its verb. With `kids.enabled: false`, in the demo or without function calling the old behaviour remains.
- **The model's own replies** (`core/utils/variety.py`): a short note at the end of the prompt names how the last four replies began and asks for
  few words after two drawings in a row. Not for tales.
- **Waiting for the model:** the eyes think as soon as a turn goes to the model (`core/utils/thinking_look.py`), until the reply's own emotion, its
  first real sentence, or the end of the turn. Not between the parts of a tale, and not with `features.emoji: false`. After 4 s of silence the robot
  says one phrase that fits the moment (`core/thinking_filler.py`, lines `filler.game`, `.tale`, `.draw`, `.learn`, else `filler`). Tale and
  drawing need a clear request ("mesélj", "rajzolj", no "nem" or "ne") or a tale that goes on. None is said twice in a
  conversation; when a set is used up, only the eyes show the wait. A phrase claims no result and promises nothing. The general ones are never
  playful: the child may just have said something sad. They stay out of the history and never open a mode.
  While a bag tool has not answered for 15 s, and again at 35 s, a line of `filler.slow` says that Robi still works on the bag.

Scenarios: `talk_in_*`, `chatty_moves`, `yes_and_no_in_a_game`, `drawings_in_a_row`.

## Languages (`core/kids/languages.py`)

"Tanuljunk angolul!", "Taníts német szavakat!" or "Tanuljunk nyelveket!". A round has three words, phrases or sentences of one topic: the
robot says them with their meaning, invites the child to repeat them aloud, then asks about each. Judging, one second try and "Jöhet még
három?" work like the quiz, without a model call. From 10 years the middle question goes from Hungarian to the foreign language.

- **Measured on 2026-12-22 with the production voice and recogniser** (synthetic speech, a handful of words; no child's voice yet): under the
  Hungarian language tag the robot's voice says English badly (an English recogniser understood 2 of 8), with an English tag well (5 of 6).
  German was mostly fine either way (7 of 8 untagged, 2 of 2 tagged). The Hungarian recogniser understands almost no foreign word. Hence:
  - **The child answers in Hungarian** or by position ("a második"). Repeating aloud is never judged, and the recogniser stays as it is.
  - **The voice gets the language per phrase.** The text stays plain; `conn.foreign_speech` names the turn's foreign phrases and
    `core/utils/foreign_speech.py` splits the speech request. Only Azure voices called "Multilingual" are marked. With another voice the
    mode does not start and "tanuljunk angolul" is the ordinary lesson. If the voice service fails mid-round, the fallback voice reads
    the foreign words the Hungarian way.
- **Whose language:** a named language always wins. Otherwise the one stored with the child in the family memory
  (`learning_language`; only for a child known for sure), then the last one of this conversation; if none, the robot asks "Angolul vagy németül?".
- Homework and grammar ("segíts az angol háziban") and adults keep the ordinary lesson.
- `languages_hu.json`: 6 rounds per band and language. The loader refuses a German noun without article and plural, and marks inside a phrase.

## Board (`core/kids/boards.py`)

- **Riddles and quiz:** built by the server, not by the model. Question, then the hints already given, then the picture and answer once the
  riddle is solved or given up. The operations are built from the game state, and the answer is only passed in by the closing move.
  They are published with the first audio packet of the spoken reply, so the board is never ahead of the voice and never delays it.
- **Stories:** the reply stays one uninterrupted tale (decision: only the button stops a story), so there are **no choices per
  scene**. The model writes 3-5 short markers into the tale itself, `[[forest | 🐻 35 70 45 | Maci az erdőben]]`. The server takes them out of the stream
  before speech, subtitles and history (`boards.Marks`) and shows a scene with the sentence that follows its marker; the first one with
  the first sound. No JSON, no tool call: long `board_show` calls broke in about one tale of five. A badly closed marker costs at most
  its picture, never the text of the tale.
- **Learning:** unchanged.
- **Pictures:** each riddle category and each quiz question has a cover (`riddle-*`, `covers_hu.json`) that never shows an answer. Story scenes are
  `draw` operations on one of the backdrops. The answer of a riddle is an emoji from `pictures_hu.json`. See "Pictures" in [BOARD.md](BOARD.md).

Without a page nothing is drawn. The model is told in one fixed text that the board is not open and how it is opened (`board_offer.closed`), so it answers "Nyitva van a tábla?"
truthfully and asks for the board when somebody wants a drawing. "Open" means that somebody can see it: [BOARD.md](BOARD.md), "Open means visible".

### Without an open board (`core/kids/board_offer.py`)

The table is `NEEDS` in the code; a test fails when a mode is missing there.

| Mode | Board | Offer |
|---|---|---|
| Joke | none | - |
| Riddle, quiz, word guessing, language round (also in a group) | optional | first reply after the opening one that solves something or brings something new |
| Lesson | optional | from the second reply on, before a new question |
| Tale | optional | after its end; never at bedtime |
| Routine, timer up to 3 minutes | optional | - |
| Memory, tic-tac-toe, timer over 3 minutes | required | asks for the board |
| Chess | required, or by voice if the child wants that | asks for the board |
| The chooser of the LED bags' pictures | required | asks for the board |

- **Optional:** the mode starts by voice as always. The offer never stands in the first reply, and never in one after which the same question, riddle or
  word is still open (wrong answer, hint, repeat, not understood): it would tear the question from its choices. It comes after an explanation, before "Kérsz
  még egyet?", or before a new question, which stays last. At most once a calendar day per robot, only if the robot has the `board_show` grant and a valid
  link, and not after a board was open or talked about in the same conversation. It counts when it was heard: `kids_board.json` keeps the day and a
  "Ne ajánlgasd a táblát!" per robot, no names and no words.
- **Bedtime:** "esti mese", "elalváshoz", "alvás előtt" and the like, an evening routine under way, or 19:00-06:00.
- **What the child says:** "Kérjük a táblát!", "Jöhet a tábla!", "Mutasd a táblán!" work at any time, a bare "Igen!" only right after the offer and only
  while a yes means nothing to the open game, or when a solved riddle ended with the offer. The reply says how to open the board and asks the open question once more. "Nem kell tábla!" stops the
  offers until somebody asks for the board. Only whole sentences count; anything else is for the game or the model.
- **Required:** the game or timer waits for 3 minutes. The conversation is kept open; the robot gets a silent message every 45 s while it only listens, because it hangs up after
  120 s without one. When the board opens it begins by itself at the next free moment, a timer with its full time. In doubt the wish ends,
  because a game nobody waits for must never start: with any refusal ("Nem!", "Hagyjuk a memóriát!", "Nincs tablet."), another plan ("Játsszunk mást!", "Rajzolj egy cicát!",
  "Megyek aludni."), another mode or the question for a name or an age before it, a stop, the button, a wake word or a closed connection. Only the same request again, also after a no ("Nem, memóriát!"), silence, "Várj!", "Még nem.",
  "Ne kezdd el nélkülem!", a name, an age or "Nehezebbet!" (they count when the game begins, also for a group), a remark about something else (also "Nem találom a tabletet!") and a yes to the board keep it. Instead the robot offers word guessing, or a timer of 3 minutes.
- **Chess** (`chess.on_board`) waits in the same way, also when an unfinished game is continued and when the model starts it. The first step is ready before, so nothing waits
  for the chess service when the board opens. "Tábla nélkül!", "Játsszunk fejben!" or "Nem kell tábla!" begins it by voice, and then it is not asked for again in this
  conversation. An open game goes on when the board closes. A robot without a valid board link plays by voice, as nobody could open one.
- **The chooser of the LED bags' pictures** (`bag_board`, see [BOARD.md](BOARD.md)) waits in the same way. Wishes that need no picture to be seen go to the robot's bag tools.
- **Anything else with a view of its own** makes a subclass of `board_offer.View` with `begin()`, an entry in `NEEDS` and the line
  `board.need.<mode>`. While `boards.connected()` is false it answers with the step of `view_needs()`; from its first sound on the view waits and opens by itself.
- **A board that opens in the middle** shows the open question with the hints given, never the solution, unless something newer was drawn on
  it. Nothing is said about it.
- `open_board()` is the one place that says how to open the board. The link and its token are never spoken, logged or stored here.
- With an open board, with the children's modes off and in the public demo nothing of this runs. A robot without a board link is told nothing about a board. The one exception: asked for a board that is open, the
  robot says that it is open.

## Learning, 14-16 and 4-5

The catalogue gains grades 9-10 and a playful pre-school band (grade 0, from the age only).

## Admin page (private panel, read-only)

Tab **Gyerekmódok**, `GET /api/kids`, `/api/kids/items`, `/api/kids/sessions`. For each mode: what is prepared, what the model makes up
live, counts per band and the rules in use. Riddles and topics can be browsed. Recent sessions show the age used, where it came from and
the riddles or topics used. For this, a turn in one of the modes stores a small `kids` object in the local history (mode, age, band, source, item id).
Deleting the history deletes it.

## Limits kept on purpose

- The age question counts as asked only from its first sound. An abort before that, or a closed connection, forgets it.
- After the question only an age, a common first name or one known in the household, a refusal to tell ("titok") or a go-ahead resumes the riddle or tale. Everything else is a normal turn.
- `<story>` rules and the slow voice apply to a clear request for a tale, a tale the model has started, and their continuation, not to "mesélj a Holdról".
- The public demo and robots with the modes off keep the first riddle list (up to `r0250`) and matcher.
- The history of used items is read only up to 8 MB; a damaged or larger file counts as empty. The admin page reads one day at a time.

## Reuse outside this server

`config/assets/kids/*.json` and `config/assets/humor/riddles_hu.json` are plain data without server imports.
`bands_hu.json`: `{version, default_age, adult_age, ask{}, bands[{id, from, to, label, language, story, story_words, avoid, learning, riddles[{min_age, difficulty[]}]}]}`.
A riddle fits a band when any rule matches its `min_age` and, if given, its `difficulty`.

## Configuration

```yaml
kids:
  enabled: true    # false: no age rules, question, quiz, prepared tales or pictures; learning works as before (grades 1-8, first topics)
  ask_age: true    # false: never ask, use what is known
```

## Stage 2 (after stage 1 is merged; each a small merge of its own)

Same rules: shared age source, bands, voice first, board optional, checked content, admin page.

1. **Spoken games:** done, see above.
2. **Languages:** done, see above.
3. **Routine and timer:** done, see below.

### Routine and timer

Found first: neither robot nor server had a timer. The firmware's `self.schedule.*` only announces departures, by the minute. After 120 s of silence
the conversation closes, and the server cannot wake a sleeping robot. Hence:

- State belongs to the robot (`core/kids/routines.py`), not to the connection, so falling asleep loses nothing for 30 minutes. It is in memory
  only: a server restart ends it.
- **Up to 3 minutes** the conversation is kept open and the robot says when time is up (each full minute too). **3 to 60 minutes** need an open
  board: it counts down and rings by itself, also while the robot sleeps. Without a board the robot asks for one and offers 3 minutes instead.
- The robot speaks unasked only from the microphone stream (`follow_up.speak`), so only while it listens, never into a sentence or an open turn.
- Routines (`routines_hu.json`, checked like all content): morning, teeth, evening, tidying, school bag. "Kész" ticks a step off; tooth-brushing steps
  of 30 s move on alone. "Mossunk fogat" inside the morning returns to it. No age question; an unknown age gets the version for 4-6.
- The board's `countdown` uses the server's clock (the `Date` header). Browsers allow sound only after a touch, hence the bell button.
- To ring on the robot itself after 3 minutes, the firmware needs a one-shot timer that survives sleep.

## Later: tablet microphone on the board (only after a good trial)

The child usually sits closer to the tablet, and its microphone is better. A comparison trial with the production recogniser comes first
(same sentences recorded by both at once). The feature is built only if the tablet has clearly fewer wrong or empty results.

- An explicit "Mikrofon bekapcsolása" button with a clearly visible on state. While on, the tablet is the only input; the robot's
  microphone is ignored, so nothing is heard twice.
- The robot keeps speaking from its own speaker. The tablet does not listen while it speaks; no barge-in.
- When the page closes, the screen locks, the connection drops or permission is lost, the robot's microphone takes over in the same
  conversation.
- A board link never allows audio input. Only a device paired once by the owner may send audio, to that one robot; the owner can revoke
  it. View-only links stay view-only.
- Voice samples came from the robot's microphone, so a speaker match on tablet audio counts as *probable* at most until measured.
