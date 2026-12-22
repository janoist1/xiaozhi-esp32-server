# Learning mode (household prototype)

"Tanuljunk!", "gyakoroljunk", "kvízezzünk", "kérdezz ki", "segíts a matek háziban" and similar requests start a lesson on
the current connection. "Hagyjuk abba", "elég a tanulásból" ends it, and so do ten idle minutes and the robot going to
sleep. Outside a lesson the prompt, the tools and the reply path are unchanged.

- **Where:** `core/learning/lesson.py` (start, stop, prompt block, notes), `phrases.py` (which sentences start and end a lesson),
  `catalog.py` (subjects; topic hints are data in `config/assets/kids/topics_hu.json`, see [KIDS_MODES.md](KIDS_MODES.md)),
  `store.py` (`data/learning.json`, per robot scope). Hooks in `core/connection.py`: `claims` (a lesson
  request during a riddle), `on_user_turn`, `commit`, `save_notes`, `with_lesson`, `finish`.
- **How it steers:** a `<lesson>` block goes to the end of the dynamic system prompt, so the cached static prompt stays the
  same. No extra tool and no extra LLM call before the reply. Stories, the usual commands (lights, volume, time, weather,
  departures, jokes: `phrases.aside`) and other known speakers get no block. Other off-topic questions still get it; it tells
  the model to simply answer them. A stop is checked before stories and commands. Commands do not extend the idle time.
  Translation requests and quoted text never start a lesson.
  The command list is not a router. On 2026-12-21, with sentences it was not tuned on: 0 of 22 ordinary sentences started a
  lesson, 0 of 16 answers were taken for a command or a stop, but 8 of 16 off-topic remarks inside a lesson still got the block.
- **Who:** the child is the one who says "X vagyok", or the voice that is recognised for sure, or the only profile when
  voice recognition is off. A probable voice only sets the level. Grade: spoken, then profile, then the age in the family
  memory, then the robot asks once. Stories and riddles use the same lookup: [KIDS_MODES.md](KIDS_MODES.md). Another child takes over by saying who they are, or by asking for a lesson in a voice
  recognised for sure. Other remarks from a different known voice are answered but stay out of the notes.
- **Profiles** (edited in the family portal, branch `feat/portal`; without it nothing edits them): grade 1-10 (younger children by age), favourite subjects, learning mode on/off, homework help
  (`answers`, `explain`, `hints`).
- **Notes:** when a lesson with at least two logged child turns ends, one background call with the memory digest's provider
  notes up to three topics as `new`, `practice` or `good`. The next lesson sees the last six of that child. Story turns are
  left out. No notes are written or used when the digest is disabled, or for an additional robot without the `family_memory`
  grant. Notes that arrive after the robot was reassigned or the child's profile was deleted are dropped.
  The transcript is capped at 40 entries / 8000 characters, and at most two such calls run at once. A topic is at most 40
  characters and six words, without family names, addresses or contacts (a pattern check, not a guarantee). The store keeps 100
  rows per household for 90 days; expired or unusable rows are removed from disk on the next read and by the hourly job.
- **Board:** with a viewer connected the block asks for drawings, sums and quiz cards through `board_show`.

## Limits of the prototype

- Explanations and quiz answers are generated live and are not checked by a teacher. The robot says it can make mistakes.
- Topic lists are our own short wording, placed roughly by age. They are not an official curriculum mapping. Never paste
  textbook or NKP text into the catalog or prompts.
- There is no voice barge-in, so replies stay short and end with one question.
- A lesson does not survive sleep. "Tanuljunk!" starts a new one with the earlier notes, once they are written.
