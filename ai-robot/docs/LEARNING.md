# Learning mode (household prototype)

"Tanuljunk!", "gyakoroljunk", "kvízezzünk", "kérdezz ki", "segíts a matek háziban" and similar requests start a lesson on
the current connection. "Hagyjuk abba", "elég a tanulásból" ends it, and so do ten idle minutes and the robot going to
sleep. Outside a lesson the prompt, the tools and the reply path are unchanged.

- **Where:** `core/learning/lesson.py` (start, stop, prompt block, notes), `catalog.py` (subjects and topic hints),
  `store.py` (`data/learning.json`, per robot scope). Hooks in `core/connection.py`: `on_user_turn`, `with_lesson`, `finish`.
- **How it steers:** a `<lesson>` block goes to the end of the dynamic system prompt, so the cached static prompt stays the
  same. No extra tool and no extra LLM call before the reply. A story turn leaves the block out.
- **Who:** the child is the one who says "X vagyok", or the voice that is recognised for sure, or the only profile when
  voice recognition is off. A probable voice only sets the level. Grade: spoken, then profile, then the age in the family
  memory, then the robot asks once.
- **Profiles** (edited in the family portal): grade 1-8, favourite subjects, learning mode on/off, homework help
  (`answers`, `explain`, `hints`).
- **Notes:** when a lesson with at least two child turns ends, one background call with the memory digest's provider notes up
  to three topics as `new`, `practice` or `good`. The next lesson sees the last six of that child. No notes when the digest is
  disabled for the robot. The model gets the lesson's conversation, which the usual history also keeps.
- **Board:** with a viewer connected the block asks for drawings, sums and quiz cards through `board_show`.

## Limits of the prototype

- Explanations and quiz answers are generated live and are not checked by a teacher. The robot says it can make mistakes.
- Topic lists are our own short wording, placed roughly by age. They are not an official curriculum mapping. Never paste
  textbook or NKP text into the catalog or prompts.
- There is no voice barge-in, so replies stay short and end with one question.
- A lesson does not survive sleep. "Tanuljunk!" starts a new one with the earlier notes, once they are written.
