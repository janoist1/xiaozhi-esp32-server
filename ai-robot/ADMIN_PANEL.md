# Robi admin panel

Robi serves a Hungarian, mobile-friendly page on a **separate HTTP listener on port 8099**.
It uses local JavaScript and CSS with the system light or dark theme. The robot WebSocket
and OTA/vision services on ports 8000 and 8003 have no admin routes.

## Home Assistant ingress

Add this fragment to the add-on's own `config.yaml` and rebuild or reload the add-on as appropriate.

```yaml
ingress: true
ingress_port: 8099
panel_icon: mdi:robot-happy
panel_title: Robi
panel_admin: true
```

Keep the listener private. Do not publish this port to the LAN, add it to the Cloudflare
tunnel or reverse-proxy it through a public localhost service. Home Assistant handles
user authentication and admin privileges. The application binds to `0.0.0.0` and allows
only the Supervisor ingress peer `172.30.32.2` and loopback `127.0.0.1` or `::1`.
It ignores forwarded addresses for authorization. Relative links work under the
`X-Ingress-Path` prefix. Every POST, PUT and DELETE requires a JSON object,
`Content-Type: application/json` and `X-Robi-Admin: 1`. There is no separate password.

## Adding physical robots

Start the server with only the original robot in the configured allowlist. Check that
`data/admin/legacy-owner.json` exists before adding another entry. Back it up with the
stores. Only the normalized device ID selects the owner. Normalization trims the
ID, lowercases it and replaces hyphens with colons. Older markers may also contain
household and profile labels. Changing those settings or moving from a text list to
YAML keeps the owner's files, prompt and tools. Removing the owner from the allowlist
does not transfer ownership. If the file is temporarily unavailable, admin access to
the legacy stores remains available and the server retries admission on reload.

Isolation assumes authenticated device identity. A scope separates storage and tool
permissions for an admitted ID. It cannot detect a client impersonating that device.
Without a configured allowlist, all connections retain the original shared behaviour.

With a missing marker the server pins a sole device only on a fresh installation.
Any entry under `data/devices/` or a quarantined marker blocks all assignments
until offline recovery. Restore the original marker with any backup, especially
when the backup omits those directories or lists only a replacement robot.

The server preserves an unreadable or corrupt marker as
`legacy-owner.json.corrupt-<timestamp>` when possible. Keep it until recovery.
On the boot that detected the damage, a sole device with no additional stores
can still run in legacy mode without a durable pin. On restart a missing marker
alongside the quarantine requires recovery.

For manual recovery stop the server, confirm the original ID from a trusted record,
and restore the marker from backup. If no backup exists, use this offline command
from `main/xiaozhi-server` with the original ID in place of the example. It creates a
missing marker only. If a damaged file could not be renamed, preserve it offline and
resolve the filesystem permissions first. Restart after confirming the owner.

```sh
python3 -m core.device_scope --pin-legacy-owner '02:00:00:00:00:01'
```

Each additional tuple starts empty under `data/devices/<key>/` and uses `tmp/devices/<key>/`
for scratch. The key is the full lowercase SHA-256 of the UTF-8 compact JSON array
`[device_id,household,profile]`. Renaming a household or profile selects a different
store only for additional robots. Changes to assignments, grants, HA bindings,
limits or provider selections invalidate active sessions before further privileged
work. Top-level display names and descriptions can change without interrupting
sessions. HA entity names affect control and require a new session.
The legacy admin retains access to historical households, including `default`.
Usage limits apply independently to each new store. Streaming recognition reserves each started second before sending
audio and charges a REST retry separately.

The ingress-only `GET /api/scopes` lists current keys and live session IDs. Use the
robot picker or `?scope=<key>` on admin operations. Omission selects `legacy`.
When multiple connections are live, select a connection for tuning or provide its
`session_id` to `/api/audio`. Ambiguous requests return HTTP 409.

Additional robots use local configuration, Silero VAD, Azure speech and an OpenAI-compatible
LLM. Use stateless backends for their profiles. The initial local tools are exit and story
tempo. Optional `devices.<id>.grants` in `households.yaml` accepts a list of these names.

* `family_memory` enables the robot's own family tool, family prompt and memory
  digests. Ordinary replies can repeat family details without a tool call. Without
  the grant, scheduled and manual digests send no transcript to the LLM, and
  prompts omit digest notes. History and notes remain stored. Restoring the
  grant permits summarizing pending days again.
* `home_control` requires household `home_assistant.url`, an allowed `devices` list
  and `home_assistant.token_env` naming a key in this scope's `home_assistant.env`.
* `get_departures` also enables display and announcement requests. Set the household
  `homestop_token_env` to a key in this scope's `homestop.env`.

The token files live directly under the scope's data directory. No default household
credential is used. Voice identification, recordings, MCP including live tuning, bag,
vision, media, remote memory, manager reports and the shared log viewer are unavailable
for additional robots.

With the multi-provider TTS router, `data/admin/tts_voices.json` and
`data/tts_metrics.json` remain legacy-only. Additional robots use the configured
default voice and fallback chain for their selected TTS module. They skip both
files and the shared phrase cache. Voice switching, previews and TTS usage
reports are available only in the legacy scope.

## What you can do

| Tab | Contents |
| --- | --- |
| Áttekintés | Connected socket count, household, firmware, board, IP, OTA and connection times, daily turns, last latency, server version, optional `/opt/ai-robot/FORK_REF`, uptime and storage sizes |
| Robot | The robot's voice (legacy scope with the multi router, see TTS.md): list of voices, preview, save, back to default. Language model for the whole server (see below) |
| Prompt | Read-only: what the model was sent for each turn of the last 14 days, layer by layer. See [docs/PROMPT_LAYERS.md](docs/PROMPT_LAYERS.md) |
| Gyerekmódok | Read-only: what stories, learning, riddles and the quiz draw from, their origin and check status by age band, and which age recent sessions used. See [docs/KIDS_MODES.md](docs/KIDS_MODES.md) |
| Előzmények | Search days, including archives, by text, device, household and tool. Inspect replies, tool details, latency and flags. Delete one turn, a whole day, or all history by typing **TÖRLÉS** |
| Emlékek | Edit the text, date or importance of a household note, delete it, summarize a completed day now or reset it for automatic processing |
| Család | Add, edit and delete family members and facts using the same store as the family tool |
| Hangok | Household voice profiles, deletion, recent recognition and audio playback, corrections, seven-day accuracy, unknown speaker groups and archive storage |
| Rajzok | The drawings a household asked to keep, with title, date and child if known. Delete one or all of them |
| Eszközök (HA) | Home control requests and results for the last seven calendar days by default |
| Táska | Bag tool calls and the latest 30 cloud jobs when configured |
| Napló | Redacted tail of `tmp/server.log`, 300 lines by default, with text and level filters and optional five-second refresh |
| Beállítások | Usage, cost and licences per TTS engine (legacy scope with the multi router). Below it read-only module names, prompt length, plugin and household settings, profiles, limits and usage with masked credentials and partially masked MAC addresses |

## Persistence and privacy

Paths are relative to `main/xiaozhi-server`. The add-on maps `data/` to persistent
`/config` and `tmp/` to temporary storage. Protect backups as family data.

* `data/history/YYYY-MM-DD.jsonl` contains one text record per turn. The server uses
  local calendar days, so set `TZ=Europe/Budapest`. A bounded background queue writes
  the final input, reply segments sent for playback, tools, flags and timing. It stores
  no audio. On interruption the last segment may have played only partly. Latencies
  are seconds between successive marks and total time to the first real Opus packet.
  Missing measurements are null. Tool duration is in milliseconds. Busy queues or
  storage failures can lose records and produce a warning.
* `data/history/archive/YYYY-MM-DD.jsonl.gz` holds days older than three days by
  default. Housekeeping runs at startup and hourly. The default retains every day.
  Deleting a turn rewrites its day, including compressed days.
* `data/memories.json` holds notes and successfully digested days per household.
  At startup and hourly the worker processes the oldest pending completed day per
  household. It gives the configured LLM the household's family context, up to about
  12,000 characters of recent user and robot text, and tool names. This may send
  family information to an external provider. Disable memories to stop automatic
  summaries and prompt injection. Model failures are retried on the next run.
  Up to eight short Hungarian notes per day are kept. How they fade, are condensed at
  night and are deleted: [docs/MEMORIES.md](docs/MEMORIES.md).
  Reset and re-summarization preserve what a person has touched. Deleting history leaves existing
  notes and family entries intact. Delete those separately if needed.
* `data/family.json` is the family tool's atomic store. Its existing override is
  `plugins.family_memory.file` or `FAMILY_MEMORY_FILE`. The limits are 24 members,
  eight facts per member, 40 characters per name and 120 per fact or relationship.
* `data/drawings/` holds one file per household with up to 50 kept board drawings: the
  draw operation, title, date and the child's name if it was certain. The file name is
  a hash, the household's name is inside. Removing a household from `households.yaml`
  leaves the file: **Minden rajz törlése** in **Rajzok** deletes it, also afterwards.
  A file with broken data is renamed to `*.damaged-*` and goes with the same button.
  One that cannot be opened (permissions, disk) stays untouched: the page says so, and
  nothing can be kept or deleted for that household until it can be read again.
* Local voice recognition is opt-in under `voiceprint_local` in `config.example.yaml`.
  The first start downloads the verified model unless the file is already installed or
  `model_url` is empty. Identification and clustering run locally. A short Hungarian
  speaker tag in the model input can disclose a name to the configured LLM.
  Enable the `voice_profile` and `family_memory` tools for spoken enrollment and
  introductions. Identification is a hint, never a form of authentication.
* `data/audio/YYYY-MM-DD/` holds FLAC recordings, including unrecognised turns.
  `data/voiceprint/` contains profiles, daily turn vectors, clusters and feedback.
  These are sensitive family data. No automatic audio expiry applies. Recording
  pauses below the free-space limit. History deletion removes corresponding recordings
  and turn vectors, including for compressed days. Separately saved profiles remain,
  but rebuilding a profile requires its original audio.
* **Hangminta törlése** removes the profile and its sample recordings. It clears the
  person's name from voice decisions and feedback, erases associated turn vectors
  and removes linked clusters. Other input audio, conversation history and the family
  entry remain. **Hangminta és felvételei törlése** also deletes recordings identified
  as that person with sure or probable confidence. A mistaken match can delete someone
  else's recording. Recordings still used by another profile are protected.
  Forgetting a family member also performs the standard voice deletion.
* Spoken forget requires recognition to be enabled because the server hides the
  voice tool when disabled. Stored profiles can still be deleted in **Hangok**.
  As in the base server, buffered speech at startup can reach the initial prompt
  before the enhanced prompt and its voice instructions are ready.
* In **Hangok**, review the last 50 turns and mark a result correct, select the actual
  family member to train on that turn, or mark the speaker unknown. The latest vote
  per turn counts for seven days. A missed identification means a known person was
  left unnamed. Group unknown voices on demand or daily after 24 hours of uptime.
  Assigning a group saves its most representative samples. Dismissing it excludes
  those turns from future grouping. To clear a household’s profiles type **TÖRLÉS**.
* `data/admin/llm_model.json` holds the language model chosen in **Robot**: one
  setting for the whole server, whichever robot is selected. The allow-list is `MODELS` in
  `core/utils/llm_select.py`. The choice replaces the model id of the selected LLM and VLLM
  entries if they name a Claude Sonnet with `type: openai`, and applies from the next
  conversation. Other entries and the web demo keep the config. Saving first sends a tiny
  request to the new model. Without an answer the old one stays. Delete the file and restart
  to return to the config.
* `data/admin/devices.json` is a coalesced snapshot. Live connection counts reset
  when the server restarts. `data/usage.json` and the configured households file
  supply read-only settings.
* Optional `data/taska.env` contains a `TASKA_TOKEN` assignment and optionally
  `TASKA_API=https://taska-api.istvan.io`. Restrict access to this file. The server
  uses the credential only for the HTTPS jobs request and returns selected fields.
  Without the file or token, the page displays “nincs beállítva”.

Redaction is best effort. Conversations and logs may contain private information in
ordinary speech. Review generated notes and keep these files out of version control.

## Server configuration

The server still constructs the selected legacy memory and intent providers at
startup. With `mem_local_short`, malformed YAML in `data/.memory.yaml` can prevent
startup as in the original server. Additional robots load their own memory only
when they connect. If admin services fail to initialize, OTA and WebSocket admission
continue without observation. Each store waits five seconds before another attempt.

All keys are optional. The defaults are shown below. An LLM override names an entry
in the server's `LLM` section. With no override, digests use `selected_module.LLM`.
History recording and memory processing have independent switches. Existing history
is still readable when recording is off. A positive `max_days` **permanently deletes**
days older than that age during housekeeping.

```yaml
admin:
  port: 8099
  taska_env: data/taska.env
history:
  enabled: true
  dir: data/history
  archive_after_days: 3
  max_days: 0
memories:
  enabled: true
  max_chars: 1500
  llm: null
```

## Local development

From `main/xiaozhi-server` with the usual dependencies and server config, run
`TZ=Europe/Budapest python app.py` and use `http://127.0.0.1:8099/`.
`AI_ROBOT_ADMIN_PORT` overrides the port. Match the ingress port to any change.
Ports 8000, 8003 and the configured public listeners are reserved.

For local Docker on a Mac only, publish **only to loopback** with
`-p 127.0.0.1:8099:8099` and add `-e AI_ROBOT_ADMIN_ALLOW_ANY=1` to the normal
container command if Docker remaps the peer address. This disables the peer check
and logs a warning. Never use it in the add-on or on a shared network.
