# What the robot uses

Admin page (superadmin only), tab "Fogyasztás": Claude, speech and the Raspberry Pi, for the last 14 days or 8 ISO weeks. For the whole server, numbers only: no words, no names. Parents and demo users have no such page or route. Code: `core/admin/usage.py` (the sums and texts), `core/usage_machine.py` (the samples), `/api/usage?by=day|week`.

## Claude

The numbers come from the AI Gateway (0.2.7 or later, `GET /v1/usage`). With an older or unreachable gateway the page says so and shows the rest.

- **Purpose.** Every call to the gateway carries the header `X-Gateway-Purpose`: `answer`, `draft` (`core/early_start.py`), `chess`, `thread` ([THREAD.md](THREAD.md)), `memory_day`, `memory_fade`, or `other` when the caller says nothing. `refresh` is the gateway's own: it keeps the lasting layers ([PROMPT_LAYERS.md](PROMPT_LAYERS.md)) from expiring. A caller marks its call with `llm_select.marked(llm, purpose)`. It is a header, so the request, and with it the comparison of the early start, stays the same. Only a provider with `_keep_warm` sends it.
- **Dropped drafts.** A draft that was taken became the answer. The server counts these per day (`adopted`), and the page moves that many whole drafts, at their average price, from "Eldobott gondolatok" to "Válaszok".
- **Price.** List price in USD. The subscription is not billed by it; it only makes the parts comparable. A dropped answer is priced from the tokens known when it ended, so it is a lower bound.
- **Windows.** How full the 5 hour and weekly windows are, as of the last answer. They hold everything on the subscription, development too.
- **The robot's part of the week.** The list price of the robot's calls since the weekly window began, divided by `usage.week_usd`. That is an estimate which the owner sets; without it the page says "még nem ismert". To estimate it, divide the list price of everything used on the subscription in some span by the rise of the weekly window in that span. The first window after the gateway's update is only counted from the update on.
- Calls without a purpose come from other programs on the same gateway. They are shown on a line of their own and count in no share. Descriptions of pictures (VLLM) and the check of a newly chosen model carry no purpose yet, so they are on that line too.

## Speech

Recognised minutes from `usage.json` of every robot (`core/households.py`), spoken characters from `data/tts_metrics.json`. A robot with an isolated scope leaves no character counts.

## Raspberry Pi

Once a minute a worker thread reads the memory, CPU time and network bytes of this container (cgroup v2, `/proc/net/dev`), the free memory, load, temperature and free disk space of the machine, and the same container numbers of the gateway. A minute counts as "talk" if a robot was connected at any time in it, otherwise as "rest". Per day and state it keeps the count, sum, smallest and largest value.

- Memory is without the file cache that the kernel gives back when it is needed.
- CPU is in percent of one core.
- `data/admin/usage_machine.json`, 60 days, written at most every 5 minutes and at the stop. A damaged file is put aside as `.damaged`.

## Warnings

Only when true: weekly or 5 hour window over 80 %, a household over 80 % of `llm_calls_per_day`, free memory under 1 GB, free disk under 10 GB, temperature over 75 °C. The last three need a sample of the last 10 minutes.
