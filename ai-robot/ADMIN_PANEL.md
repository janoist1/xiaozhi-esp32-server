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

## What you can do

| Tab | Contents |
| --- | --- |
| Áttekintés | Connected socket count, household, firmware, board, IP, OTA and connection times, daily turns, last latency, server version, optional `/opt/ai-robot/FORK_REF`, uptime and storage sizes |
| Előzmények | Search days, including archives, by text, device, household and tool. Inspect replies, tool details, latency and flags. Delete one turn, a whole day, or all history by typing **TÖRLÉS** |
| Emlékek | Edit the text, date or importance of a household note, delete it, summarize a completed day now or reset it for automatic processing |
| Család | Add, edit and delete family members and facts using the same store as the family tool |
| Eszközök (HA) | Home control requests and results for the last seven calendar days by default |
| Táska | Bag tool calls and the latest 30 cloud jobs when configured |
| Napló | Redacted tail of `tmp/server.log`, 300 lines by default, with text and level filters and optional five-second refresh |
| Beállítások | Read-only module names, prompt length, plugin and household settings, profiles, limits and usage with masked credentials and partially masked MAC addresses |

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
  Up to eight short Hungarian notes per day are kept. Higher importance and newer
  notes get space first. Older dates become less precise in the next conversation.
  Reset and re-summarization preserve manual edits. Deleting history leaves existing
  notes and family entries intact. Delete those separately if needed.
* `data/family.json` is the family tool's atomic store. Its existing override is
  `plugins.family_memory.file` or `FAMILY_MEMORY_FILE`. The limits are 24 members,
  eight facts per member, 40 characters per name and 120 per fact or relationship.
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
