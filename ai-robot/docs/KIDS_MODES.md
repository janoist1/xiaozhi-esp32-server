# Children's modes: stories, learning, riddles (ages 4-16)

One age source, one set of age bands and one admin page for the three modes. The board stays optional everywhere.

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

Riddles per band. A band takes the listed tags, so a teenager no longer gets toddler riddles:

| Band | Takes | Before | Now |
|---|---|---|---|
| 4-6 | tag 4, difficulty 1-2 | 109 | 107 |
| 7-9 | tag 7; tag 4 with difficulty 2+ | 109 | 129 |
| 10-13 | tag 10; tag 7 with difficulty 2+ | 109 | 110 |
| 14-16 | tags 14 and 10; tag 7 with difficulty 3 | 109 | 82 |

The gap was 14-16: only 5 riddles were written for it. This branch adds 20 more (r0251-r0270). They had one review pass,
not the two-model critic pipeline of the first 250.

## Age flow (`core/kids/listener.py`)

The lookup order comes from the learning mode, which now calls it too:

1. **This sentence:** "hét éves vagyok", "harmadikos vagyok", "ovis vagyok".
2. **Who it is:** "X vagyok" or a voice recognised for sure; otherwise a *probable* voice, which only sets the level.
   Without voice recognition a single profile counts.
3. **Said earlier on this connection**, unless somebody else is recognised for sure.
4. **Learning profile** (grade), then the **family memory** (age).
5. **Unknown:** one local question, at most once per connection: "Hogy hívnak, és hány éves vagy?"

The question needs no model call. The next reply always moves on: an age is used, a name is looked up, and "nem mondom meg"
or an unclear short reply starts the mode at the youngest band. A different request is simply answered. The age is asked only for a riddle or a
clear request for a tale; "mesélj a Holdról" never triggers it. Learning keeps its own question about the grade, asked by the model.

If the child gives both a name and an age, they go to the family memory (same rules and grant as the existing
`family_memory` tool), unless an age is already stored. The admin **Család** tab can correct them. A probable voice of
somebody over 16 is ignored: a child may be speaking. A known adult is not asked and gets no child rules. Jokes keep their own fixed limit.

## Board (`core/kids/boards.py`)

- **Riddles:** built by the server, not by the model. Question, then the hints already given, then the picture and answer once the
  riddle is solved or given up. The operations are built from the game state, and the answer is only passed in by the closing move.
  They are published with the first audio packet of the spoken reply, so the board is never ahead of the voice and never delays it.
- **Stories:** the reply stays one uninterrupted tale (decision: only the button stops a story), so there are **no choices per
  scene**. The model tells the whole tale and then sends 3-5 small scenes in one `board_show` call. The server shows each when the
  playback gets there, estimated from the share of the text already spoken. A bad call is dropped without another model round.
- **Learning:** unchanged.
- **Pictures** are emoji, drawn large by the viewer. Riddle pictures are in `pictures_hu.json`. A reviewed set of local
  illustrations (for example openly licensed SVGs) could fill the board's empty image manifest later. No image generation.

Without a viewer no board code runs, and the prompt has no board text.

## Learning, 14-16 and 4-5

The catalogue gains grades 9-10 and a playful pre-school band (grade 0, from the age only).

## Admin page (private panel, read-only)

Tab **Gyerekmódok**, `GET /api/kids`, `/api/kids/items`, `/api/kids/sessions`. For each mode: what is prepared, what the model makes up
live, counts per band and the rules in use. Riddles and topics can be browsed. Recent sessions show the age used, where it came from and
the riddles or topics used. For this, a turn in one of the modes stores a small `kids` object in the local history (mode, age, band, source, item id).
Deleting the history deletes it.

## Reuse outside this server

`config/assets/kids/*.json`, `config/assets/humor/riddles_hu.json` and the topic lists are plain data without server imports.
`bands_hu.json`: `{version, default_age, adult_age, ask{}, bands[{id, from, to, label, language, story, avoid, learning, riddles[{min_age, difficulty[]}]}]}`.
A riddle fits a band when any rule matches its `min_age` and, if given, its `difficulty`.

## Configuration

```yaml
kids:
  enabled: true    # false: no age rules and no question; riddles for age 4 as before
  ask_age: true    # false: never ask, use what is known
```

## Steps

1. Bands and the shared age source; learning uses it. 2. Admin page. 3. Riddles by band, with the board. 4. Stories by band, with the board.
