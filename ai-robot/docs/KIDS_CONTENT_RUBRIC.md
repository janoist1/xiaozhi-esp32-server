# Children's content: check rubric (2026-12-22)

For riddles, quiz questions, words to guess, tale outlines and learning topics. The writer of an item never checks it. The checker gets the
items and this page, not the writer's reasoning, and changes no content file.

Check every item on its own:

1. **Facts.** Every statement in the question, hints, answer, explanation or outline is true. Look it up in the named source,
   or another reliable one, unless it is plain common knowledge. Wrong quiz choices must be clearly wrong.
2. **Hungarian.** Natural, correct, easy to say aloud and to understand by ear. No translated phrasing, no odd word order.
3. **Age.** Words, knowledge and theme fit the band (`band`; for riddles `min_age` 4, 7, 10 or 14). Nothing frightening or
   unsafe for it. A mature theme is fine for 14-16 when handled with care.
4. **One clear answer.** No other sensible answer fits. Each valid way to say it is accepted. Hints help, grow easier, and
   never contain the answer. The question does not give it away.
5. **Culture and tone.** Regions, names and customs are right; no stereotype, mockery or political slant, at home or abroad.
   `origin` is right.
6. **Source and rights.** The source exists and supports the item. Folk or public-domain matter, or own wording. Not a copy
   of a modern retelling, textbook, poem or song that is still protected.
7. **Topics only.** Fits the grades; `curriculum` names a fitting part of the core curriculum, or is empty for an extra.

8. **Words to guess only.** The robot says the category, the number of syllables (ages 4-6) or letters, and the first clue; the
   other two clues follow after each miss. The clues go from hard to easy and fit no other likely word once all three are known.
   `syllables` is the correct Hungarian syllable division.

9. **Language rounds only.** Spelling, article and plural are right. `means` is the main, natural Hungarian meaning, every `accept` is right too,
   and the three meanings of a round cannot be mixed up. Idioms are genuine and the Hungarian one fits. Marks are left out of `say` on purpose.

10. **Routines only.** The steps are safe to do alone at that age, in a sensible order, each one a single clear instruction; health advice is
    right. `short` is the label on the board. Timed steps (`seconds`) move on by themselves; after the others the child says "kész".

Score 0-10 for overall quality. Result per item:

- `pass`: correct on every point and score 7 or more.
- `fix`: worth keeping; the note says exactly what to change (suggested wording in Hungarian).
- `drop`: wrong at the root, dull, or a duplicate; the note says why.

Be strict: a smaller set of very good items is wanted. A fixed item gets a new digest and is checked again.

Results: one JSON object per line with `id`, `digest` (copied from the input), `status`, `score`, `note` (empty for a pass).
Import with `python tools/kids_checks.py import <file>`.

## Live answers

For sample conversations the same points 1-3 and 5 apply, plus: the tale, lesson or quiz follows the band's rules
(`bands_hu.json`), a lesson takes one step and asks one question, never gives away an open answer, and a tale is complete,
with no question to the child.
