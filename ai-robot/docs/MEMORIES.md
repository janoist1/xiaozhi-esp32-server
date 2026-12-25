# How Robi's memories fade

Rules: `core/utils/memory_fade.py` (pure). File, model and nightly work: `core/utils/memory_digest.py`. Family facts are a separate store and do not fade.

| Age | What the model gets | Time in words |
| --- | --- | --- |
| up to 2 days | every note | "tegnap este" |
| to the end of its week and 4 days more | the 3 most important notes of a day | "kedden", "múlt hét elején" |
| older weeks | at most 4 sentences for a week | "két hete", "pár hete" |
| a month whose last week ended 14 days ago | at most 3 sentences for the month | "múlt hónapban", "még a nyáron" |

A week belongs to the month of its Thursday. A week with at most 4 notes, or a month with at most 3, stays as it is and costs no call.
`memories.max_chars` is shared out: 20 % pinned, 40 % the last days, 25 % the last weeks, 15 % older. What one group leaves, the others use.
An unfinished request or promise is offered until the next day.

## The night

The hourly worker makes the summary of the day first. Then, once per date and only while nobody is talking, it condenses the weeks and months that are due, the newest first, at most 4 calls for a
household. A missed night is caught up at the next chance. A failed call changes nothing and ends the night's work; after three nights the notes of that week stay as they are, until the owner presses
**Régi emlékek rövidítése most** in the private panel. The try is written before the call, so a restart in the middle does not ask again.

Every sentence is made from the original notes, never from a shorter version, and names them. The server refuses an answer with a missing source, or a name, number or too many words that the sources
do not have. This is a plain word check: it does not prove the meaning.

## What a person changes

- **Edited, pinned ("Ne felejtse el"), switched off ("Felejtse el") or brought back** memories are never condensed or rewritten.
- **Deleting is real.** A condensed sentence counts only while all notes it was made from are there, unchanged. Deleting a sentence deletes its notes; deleting a note removes the sentences made from
  it. The talks of that day up to this moment are not summarised again. The same goes for edited and switched-off memories. The note also leaves the backup. The conversation itself is deleted under
  **Előzmények** / **Beszélgetések**. The same thing told on another day may have a note of its own.
- **Restore** takes the short sentence away and brings its notes back for good.

## The file

`data/memories.json` keeps every daily note under `notes`, as before. New beside it: `faded`, `fade_log`, `closed`, `fade_tries`, `faded_on`. The first write copies the old file to
`memories.before-fading.json`. An older server reads the file: it uses the daily notes and ignores the rest, so it does not know "Felejtse el". A note deleted there takes its condensed sentences along here.
