# Try Mikrobi live and isolate devices

Design only · 2026-12-21 · server `feat/web-demo` at `d1aba69b` · site at `ffba530`.
Server paths below start at `main/xiaozhi-server/` unless marked repo root. Line numbers refer to these revisions. The deployment target is the single-process Pi 5 add-on, local allowlist, streaming Azure speech and an OpenAI-compatible gateway. The repo-root sample `ai-robot/config.example.yaml:21–40` selects REST ASR, `nomem` and `nointent` and defines streaming separately. Live settings were not inspected.


## 0. Lead decisions (override anything below that conflicts)

1. **Page URL is `/probald-ki`** (user decision). Files live under `public/site/probald-ki/`; the site Worker maps
   `/probald-ki` and `/probald-ki/` to `/site/probald-ki/index.html`. Every `/site/probald/` below means
   `/site/probald-ki/`.
2. **Ticket A is split.** **A1** (now): demo admission, mint endpoint, `DemoSession` pipeline, reserved demo namespace
   on robot paths, demo logging policy, tests, `ai-robot/tools/web_demo_e2e.py`. It must not change behaviour of the
   legacy robot path at all (only add early demo branches/rejections). **A2** (next, separate change): physical
   multi-device scope isolation (`device_scope`, `agent_policy`, scoped stores, admin `?scope=`), done after A1 is live.
3. **Uplink frame duration:** the demo server accepts `audio_params.frame_duration` of 20, 40 or 60 ms at 16 kHz mono
   Opus as declared in the demo hello (validate each packet decodes to exactly `16 * frame_duration` samples). The
   server echoes the accepted value. Downlink stays Opus 24 kHz mono 60 ms. This lets WebCodecs work without forcing 60 ms.
4. **Codec:** primary WebCodecs `AudioEncoder`/`AudioDecoder` (probe with `isConfigSupported` and a local round trip;
   prefer 60 ms, fall back to 20 ms). Fallback: vendored, self-hosted MIT/BSD builds (no build step, no CDN):
   `opus-recorder` 8.0.5 `encoderWorker.min.js` (libopus encoder, emits Ogg pages: parse pages into raw packets) and
   `opus-decoder` 0.7.12 `opus-decoder.min.js` (raw packet decoder). Both inline their wasm, so the fallback worker
   needs `'wasm-unsafe-eval'` in its own CSP only. No custom libopus build in this release.
5. **Latency:** the demo LLM reply (bounded, non-streaming is fine) is split into sentences and synthesized sentence by
   sentence; send `sentence_start` + audio for sentence 1 while sentence 2 synthesizes.
6. **Default `demo.enabled: false`**. Deploying the server leaves the demo off when the section or key is absent.
   Go-live requires an explicit `demo.enabled: true` and restart after approval. Check existing overrides before deployment.
7. **Language rule:** everything in git is English (code, comments, commits, docs). User-facing text (page copy, UI
   labels, demo prompt and Mikrobi's speech) is Hungarian.

## 1. Architecture

Serve **`https://mikrobi.istvan.io/site/probald/`**. Give each wake a one-use ticket and a fresh xiaozhi v1 conversation. Route it before constructing any robot connection. A small demo handler owns its audio, dialogue and deadlines. Its only dependencies are a budget lease, a public prompt and three narrowly configured provider adapters.

```text
mikrobi.istvan.io
  browser GET /site/probald/ ----> site Worker ----> static assets
  browser POST /xiaozhi/demo/session --+
  robot   POST /xiaozhi/ota/ ----------+-- bypass Worker --> unchanged tunnel
  both    WSS  /xiaozhi/v1/ -----------+                        |
  robot   POST /mcp/vision/explain ----+              ^/xiaozhi/v1 -> :8000
                                                       everything else -> :8003
  :8003 demo mint ----> DemoAdmission <---- :8000 ?demo=1 + authenticated hello
                              |                         |
                       daily totals only          DemoSession -> STT / LLM / TTS
  :8003 robot APIs --> robot scope registry <-- :8000 existing robot authentication
                              |
                   robot services and stores <---- :8099 HA ingress only
```

Keep both no-Worker zone routes, the catch-all site Worker, tunnel rules, ports, firmware and robot URLs unchanged. The demo has no household, robot service handle, admin route or device tools. Robot connections never acquire a demo slot, budget, provider pool permit or admission lock.

## 2. State audit

In this table `U` = `core/utils/`, `H` = `core/handle/`, `P` = `core/providers/`, `T` = `core/providers/tools/`, `V` = `core/voiceid/`, `A` = `core/admin/`, `F` = `plugins_func/functions/`. **Scope** means the authenticated physical device, household and profile tuple in section 3. **Legacy** means exactly the existing robot's tuple. **Session** means one socket, even for simultaneous sockets with the same device ID. All fixes below preserve legacy paths.

| Component | File and function, line | Current keying | Parallel risk | Fix |
|---|---|---|---|---|
| Allowlist and profiles | `core/households.py:37 normalize, :71 _data, :89 is_known, :95 device_info, :110 private_config` | Process cache by file and mtime. Trim, lowercase, replace hyphens with colons. Device → household or `default` → profile plus device module overrides | Absent configuration accepts all. A configured but unreadable file denies all. Profiles select LLM/ASR/TTS/VLLM only. Re-reading mid-turn can change household | Reserve demo namespace before normalization. Pin one validated scope and config snapshot per admission |
| Activation and WS | `core/api/ota_handler.py:149 handle_post`, `core/websocket_server.py:93 _handle_connection, :221 _handle_auth`, `core/auth.py:36 generate_token, :52 verify_token` | Caller supplies device and client. Optional signed bearer. `OTAHandler._refresh_bin_cache_if_needed:72` indexes `data/bin` by model/version | A client ID is no tenant boundary. A robot token outlives a tab. OTA updates admin state | Separate credential types and dispatch. Leave firmware index and downloads robot-only in the client flow |
| Startup and routing | `core/connection.py:98 __init__, :228 handle_connection, :385 _route_message, :970 _initialize_private_config_async` | UUID session, sentence ID, copied config, dialogue, queues and 5-worker pool per socket. Shared `common_config`. Hello allowed early | Binding event set before local resolution. Profile errors can fall back to defaults. Early MCP side effects | Resolve scope before hello. No fallback for new scopes. Do not construct this class for demo |
| Provider ownership | `core/websocket_server.py:49 __init__, :169 update_config`, `core/connection.py:923 _initialize_asr, :1167 _initialize_memory, :1210 _initialize_intent` | Server passes shared VAD/ASR/LLM/memory/intent. Remote ASR and TTS normally per socket. Memory sets role and LLM, intent can set LLM | Last initialization can redirect another socket's memory or quota meter | Fresh mutable providers per session, including private overrides. Share only immutable weights or demonstrably stateless transports |
| Gateway and LLM | `P/llm/openai/openai.py:132 response, :179 response_with_functions`, `U/llm_guard.py:31 harden_llm_client` | Shared client, request-local message list. `session_id` argument gives no gateway isolation. Function stream can log usage | Shared gateway context, retry cost or private tools if options leak. Logged usage cannot enforce a quota | Separate stateless demo client, positive request field list, no server-side history or tools, debit before calling |
| Audio and timing | `core/connection.py:435 _enqueue_pcm_uplink, :667 _decode_opus_packet`, `P/vad/silero.py:68 is_vad`, `U/asr.py:238 cached_local_instance`, `U/turn_timing.py:27 mark` | Decoder, VAD tensors, AEC, pre-roll and timing per connection. Local models cached by settings. Pending PCM 15 s, subsequent queue unbounded | Queue growth and late results, model wrapper may be mutable | Carry session/turn generation through callbacks, release on close. Bound demo queues and never share decoder or recognizer |
| Prompt and context | `core/connection.py:741 _initialize_components, :813 _init_prompt_enhancement, :839 _inject_tool_call_fewshot`, `U/prompt_manager.py:108 get_quick_prompt, :213 update_context_info, :251 build_enhanced_prompt` | Line 761 omits device. Lookup `device_prompt:None`, no write without ID (`:123`). Template by path, enhanced prompt by device, emoji and input hash for 300 s | First turn can use the shared base before enhancement. Cached output can retain stale dynamic context | Bypass quick cache without a scope. Skip rendered caches for new scopes. Demo uses a literal from its own file from the first request |
| Secondary context | `U/cache/manager.py:216 cache_manager`, `U/context_provider.py:15 fetch_all`, `U/dialogue.py:112 get_llm_dialogue_with_memory`, `P/intent/intent_llm/intent_llm.py:143 detect_intent` | IP/location/weather by address or place, context by device, speakers from config, intent by device + text | Shared IP or cached intent reuses private data or old permissions | Disable these lookups on demo. Namespace private caches, keep intent results session-local, recheck policy on execution |
| Short and external memory | `P/memory/base.py:26 init_memory`, `P/memory/mem_local_short/mem_local_short.py:113 load_memory, :126 save_memory_to_file`, `core/connection.py:314 _save_and_close` | `data/.memory.yaml` by device role, read/modify/write. External memory uses role ID. Detached close work | Shared object, lost updates, wrong role, late writes | Serialize scoped file updates, scoped external role or disable. Capture owner on close. Demo has no save or query |
| Family and digests | `F/family_core.py:297 configured_store`, `F/family_memory.py:59 household_of, :70 prompt_block, :95 family_memory`, `U/memory_digest.py:108 __init__, :181 digest` | Store singleton by file. `data/family.json` and `data/memories.json` keyed by household, including `default`. Shared digest provider | Two devices in one home see the same people, notes and processed days | Separate files, history source, callbacks and digest worker per scope. No default household for a demo |
| Observation and history | `U/turn_record.py:36 begin, :97 finish, :149 memories`, `U/history_store.py:48 __init__, :75 _write_loop, :109 _write` | Global `services`. Turn on connection by sentence. Day files `data/history/*.jsonl` and `archive/*.jsonl.gz` with session/device/home, text, tools and audio links | Housekeeping, day deletes and digests span clients. Disabling history still updates devices and can discover legacy voice files | Resolve services from pinned scope. Root every operation including deletion/reconcile there. Demo bypasses observers entirely |
| Local voice ID | `V/__init__.py:23 get_service, :33 household, :118 feed, :169 finish`, `V/service.py:41 recognize, :62 record`, `F/voice_profile.py:25 voice_profile`, `V/enrollment.py:165 start`, `V/store.py:38 Profiles` | Tracker, carry and enrollment per connection. One service, `data/voiceprint/profiles.json` by home/person | Identification, adaptation, rename or forget can affect another device | Scoped service, centroids, generations and family callbacks. No demo tracker, model access, tags or enrollment |
| Recordings and review | `V/archive.py:65 enqueue, :93 _flac, :292 delete`, `V/cluster.py:52 run`, `A/voices.py:95 feedback`, `A/server.py:81 sound` | `data/audio/<day>/*.flac`, `voiceprint/turns/<day>.jsonl` under `data/`, feedback, clusters and dismissed IDs under same voice root | Even unrecognized turns may be recorded. Relative audio path alone selects a file within the service | Scope all roots, review and purge jobs. No public playback. Never enqueue demo frames |
| Other audio sinks | `P/asr/base.py:105 handle_voice_stop, :305 speech_to_text_wrapper`, `U/voiceprint_provider.py:112 _check_server_health, :171 identify_speaker_detail`, `P/asr/azure.py:107 _recognize`, `U/barge_in_record.py:98 write` | Optional remote ID and shared health cache, temporary and session WAVs, normalized WAV, `data/audio/bargein` FLAC and metadata | Turning off local matching alone still permits files and external audio | New robot paths scoped, remote speaker service off by default. Demo uses only memory streams, no playback-time capture |
| Recognition hints | `P/asr/azure_stream.py:49 DEFAULT_PHRASES, :212 __init__, :264 _phrases_for_turn, :478 _deliver`, `P/asr/phrases.py:102 extract_prompt_phrases` | Built-in private names appended even to empty config. LRU holds 128 prompts. Hints include tools, dialogue and learned entries | Household data can enter STT before the LLM runs. Transcript logging and REST retry precede metering | Keep private defaults legacy-only. Demo has no grammar, corrections, retry, extraction or learning |
| Phrase learning | `U/phrase_learning.py:227 learn, :262 ranked, :276 _store, :478 record_turn` | One `data/learned_phrases.json` by phrase. Device gets a 1.5× boost, no filter. Previous turn by device | Cross-teaching and interleaved confirmations | Store and blocklist per scope, previous turn per session, discard on disconnect |
| Story and synthesis | `U/story_mode.py:49 overrides, :62 set_overrides, :100 on_user_turn, :141 adjust`, `F/story_tempo.py:35 story_tempo`, `P/tts/azure.py:69 _install_emotion_hook, :133 _ssml` | Active story and offset on connection. Global `_override` and `data/admin/story.json`. Global send hook reads connection emotions | Admin tempo affects every home. Text-keyed emotions can become stale | Scope overrides and admin writes, keep offsets and emotions per turn. Demo plain SSML only |
| Tool selection | `T/unified_tool_handler.py:57 _initialize, :139 handle_llm_function_call`, `T/unified_tool_manager.py:30 get_all_tools, :76 execute_tool`, `T/server_plugins/plugin_executor.py:25 execute, :101 get_tools` | Five executors per connection. Global registry/descriptions and 8-worker plugin pool. Exit, lunar and story tools added automatically | Last name wins, descriptions mutate globally. Empty configured list still exposes tools | Copy schemas, filter by source and raw name before discovery and dispatch. Never instantiate executors for demo |
| Bag, IoT and vision | `T/device_mcp/mcp_client.py:61 add_tool`, `T/device_mcp/mcp_handler.py:36 handle_mcp_message, :153 send_mcp_initialize_message, :211 call_mcp_tool`, `T/device_iot/iot_handler.py:15 handleIotDescriptors`, `A/diagnostics.py:95 jobs` | Per-socket MCP tools, aliases and futures. Device `self.bag.*`, camera and tuning. Admin uses one bag account. MCP initialize issues vision token | A feature flag alone requests privileged initialization. Fake catalogs can shadow tools | Scope devices and aliases. Gate vision issuance and calls. No bag account fallback. Demo only acknowledges an empty catalog |
| Other MCP | `T/server_mcp/mcp_manager.py:42 load_config, :158 execute_tool`, `T/mcp_endpoint/mcp_endpoint_executor.py:40 _is_disabled, :45 execute` | `data/.mcp_server_settings.json` and configured endpoint. Source-specific disabled lists, optional speaker metadata | No universal profile allowlist. Even initialization opens connections | No discovery, endpoint, shared MCP or speaker forwarding for demo or unprovisioned robots |
| Home Assistant | `F/home_control.py:49 household_setup, :59 tool_description, :85 run`, `F/home_control_core.py:96 resolve_token`, `F/hass_init.py:39 append_devices_to_prompt` | Household entity allowlist and URL, cached token file with global fallback. Separate upstream HA prompt path | Schema, prompt or fallback credentials expose the home | Explicit scoped binding and action/entity validation. Gate both HA paths before lookup |
| Departures | `F/get_departures.py:57 _lookup_board, :92 _load_board`, `F/departures_core.py:66 resolve_token, :191 BoardCache`, `core/api/departures_line_handler.py:28 handle_get` | Global token reader, global fallback, cache by URL + token digest, 20 s fresh/90 s stale. HTTP checks robot bearer and known device | Fallback exposes home stops through tool, screen or announcement | Scope cache and require explicit display binding for new robots. Deny all three entry points for demo |
| Wake and proactive work | `H/helloHandle.py:93 checkWakeupWords, :165 wakeupWordsResponse`, `U/wakeup_word.py:88 get_wakeup_response`, `H/textHandler/listenMessageHandler.py:118 _proactive, :146 handle`, `U/follow_up.py:68 check`, `core/thinking_filler.py:53 arm` | `data/.wakeup_words.yaml` and generated assets by voice. Follow-up and filler on connection. Detect text can invoke departures, device calls, wake or chat directly | Shared greeting, unsolicited TTS or bypass of tool gate | Scope generated assets, cancel tasks by turn. Demo rejects detect text and has no wake, call, follow-up, filler or scheduler |
| Playback and generated audio | `P/tts/base.py:127 _new_encoder, :336 open_audio_channels`, `H/sendAudioHandle.py:287 send_tts_message`, `U/spoken_history.py:23 spoken`, `U/audioRateController.py:95 check_queue` | Encoder, rate controller, queues, spoken text and sentence map per connection. Shared send hook invokes observers | Reusing TTS binds another socket. Sending a caption can persist a turn | Keep per-session state. Use a separate demo writer with bounded pacing and no observers |
| Direct commands and timers | `H/receiveAudioHandle.py:22 handleAudioMessage, :125 no_voice_close_connect`, `H/intentHandler.py:111 process_intent_result`, `core/connection.py:1268 chat, :2105 _check_timeout`, `F/call_device.py:52 call_device` | Audio-driven silence close plus socket timer. Intent, direct answers, model tool calls and phonebook access have separate entry paths | Generic chat can trigger action, announcement or LLM farewell outside a tool catalog | Gate real callers before effects. Dedicated demo timers and text-only completion |
| Other caches | `U/util.py:125 get_ip_info, :309 audio_to_data`, `F/play_music.py:98 initialize_music_handler`, `config/config_loader.py:26 load_config` | Global main config, audio by file/mtime/format/rate, first music directory wins | Stale/private assets or defaults carried over | Share only read-only public assets and weights. Scope private paths and projections. No music, IP enrichment or asset cache for demo |
| Admin and live sockets | `A/server.py:19 create_app, :123 tuning, :147 story, :181 serve`, `A/diagnostics.py:34 settings, :62 log_tail`, `A/audio.py:120 _target`, `A/services.py:38 _hourly`, `U/device_status.py:82 _update`, `U/turn_record.py:116 connected, :122 live_connection` | Global settings and usage views, `data/admin/devices.json` by normalized device, `_live` last socket by lowercased ID | Wrong tuning target, shared jobs and broad deletion | Admin resolves scope first, then session. Reject ambiguous targets. Demo never registers or appears in admin |
| Limits | `core/households.py:160 record, :180 over_limit, :198 MeteredLLM, :226 meter_asr`, `U/output_counter.py:26 add_device_output`, `H/receiveAudioHandle.py:52 startToChat` | `data/usage.json` day/month device and household, gates read household separately from increment. Output by raw device/day in RAM | Races, streaming spend before stop, private ASR override may skip wrapper. No public mint limit | Atomic scope reservations for new devices and isolated demo ledger before provider work |
| Logs, reports and control | `config/logger.py:16 _StdlibLogBridge, :83 setup_logging`, `H/textHandle.py:11 message_registry`, `H/textMessageProcessor.py:17 process_message`, `H/reportHandle.py:25 report`, `config/manage_api_client.py:31 ManageApiClient`, `H/textHandler/serverMessageHandler.py:18 handle` | Shared stdout and `tmp/server.log`, raw messages, optional manager singleton, WAV/text/tool reports by device/session. Manager mode allows control | Redaction does not remove conversation text. Debug/error paths can log full payloads | Scope or suppress private logs, manager disabled outside legacy deployment. Demo never enters text dispatcher, reporting, restart or config update |

## 3. Server contract

### Physical devices and compatibility

1. In `core/device_scope.py` define immutable `RobotScope`, `ScopeRegistry.resolve_robot`, `services_for` and `project_config`. Before adding hardware, atomically pin the **sole existing allowlist entry** to `data/admin/legacy-owner.json`. Use the normalized ID, household and named profile from trusted config, never the first caller. Use stable default labels for the text list. Preserve all file overrides, keys and behavior for that tuple. No store migration. Back up the marker with the stores. Multiple candidates at initial bootstrap, corruption or conflicting ownership require offline owner selection. Never reassign on reload or removal.
2. Keep `OTAHandler.handle_post` and `WebSocketServer._handle_auth` verification on original wire strings. For storage normalize only verified IDs. Resolve one validated allowlist snapshot for mapping and policy, reject conflicting normalized entries and invalid new profiles. Pin it to the connection including `common_config`. Invalidate changed assignments before privileged work. Client ID, session ID and IP never select a store.
3. For each additional physical tuple use `data/devices/<scope>/`, with `<scope>` the full lowercase SHA-256 hex of a canonical JSON array of normalized device, household and profile name. Use that root for the **same relative store layout** as under `data/`, and `tmp/devices/<scope>/` for scratch. Reject symlinks below trusted roots and path escapes. Serialize updates per scoped file, even across sockets. Use `(scope,session_id,sentence_id)` for transient work. Allow parallel conversations. For ambiguous tuning targets return 409 and require a live `session_id`.
4. Give each scope one `core/admin/services.py:Services` instance with resolved paths for status, stores, voice callbacks and maintenance. Bind it at OTA, connection creation and background submission, including `turn_record.finish/disconnected/memories`, `voiceid.get_service(conn)`, enrollment and digest. `HistoryStore.__init__` probes only its own voice root. Scope `story_mode.overrides/set_overrides`, phrase stores, wake files, usage and live registry. Never swap globals. Keep HA peer checks and the `X-Robi-Admin` write guard. On :8099 add ingress-only `GET /api/scopes` and `?scope=<key>` for all operations. Omission selects legacy. Reject unknown keys, mismatched household/device fields and paths outside the scoped archive.
5. Pass scope to `core/connection.py:ConnectionHandler` before initialization. Construct mutable memory, intent, remote ASR and TTS per connection. Capture scope for late saves. New robots use `households.device_info` for module choices, `prompts/isolated-robot-hu.txt` and empty stores. Resolve paths before constructors. Exclude legacy phrases, speakers, account defaults and context. Disable reports, voice capture, remote memory, shared MCP, media, HA, bag and departures until explicitly provisioned. Require grants plus existing entity allowlists and explicit token selectors for HA. For new scopes, apply meters after overrides and lock check/reservation before spending. Preserve legacy `data/usage.json` and metering behavior.
6. `core/agent_policy.py:AgentPolicy.allows(source,raw_name)` preserves legacy grants. New hardware starts with available local `handle_exit_intent` and `story_tempo` only. Demo gets a fixed empty set. Gate `UnifiedToolHandler._initialize` before connecting, `ToolManager.get_all_tools` before caching and `execute_tool` before dispatch. Copy registry schemas before customization. Recheck each call including batches, intent, direct MCP, IoT, vision issuance, detect commands and HTTP integrations. Resolve raw names and reject ambiguous aliases on new scopes. Never disclose denied schemas or display denied calls.

### Public profile and wiring

- In `app.py:main` (48–82) create one demo admission service and the robot scope registry. Inject both into `SimpleHttpServer` and `WebSocketServer`, only the robot registry into `serve_admin`. Close workers on shutdown. No objects in deep-copied config. `core/http_server.py:SimpleHttpServer.start` adds one POST route on :8003 and a route-specific JSON error handler. No new port, CORS middleware, manager API, tunnel or add-on edit.
- `core/demo/config.py:DemoSettings.from_config` projects only Azure region and credential from selected speech entries or existing environment fallback, plus gateway `base_url`, `model_name` and authentication. Use Hungarian and the selected public TTS voice, prosody and timbre settings. Never project `private_voice`. Independent clients, no cookies, retries, redirects, shared conversation keys or inherited options. Fail closed for demo alone on missing providers, bad storage/config, disabled allowlist or bearer auth, or enabled `server.vision_test_client`.
- `core/demo/session.py:DemoSession.run` accepts only the section 4 sequence. States are `HELLO → MCP → READY → LISTENING → PROCESSING → SPEAKING → READY` or terminal `CLOSING`. Reject duplicate JSON keys, unknown types and out-of-state transitions before side effects. It has no reference to `ConnectionHandler`, common config, device registry, manager, files or tool executors.
- `core/demo/providers.py` exposes `recognize`, `complete` and `synthesize`. Use a fresh Azure SDK push stream per turn without phrase hints, learning, disk logging or REST retry. Send a single stateless `POST /chat/completions` relative to the gateway API root with `stream: true`, `stream_options.include_usage: true` and `max_tokens` set to `output_tokens`. No tools, functions, retrieval, remote thread, speaker or previous-response ID. Limit the entire SSE response to 64 KiB.
- Send the emotion on the first non-whitespace character. Start speech as soon as the first sentence is ready. Split long sentences at a comma or space near 120 characters. At `reply_chars` or `finish_reason="length"`, close the stream, retain finished sentences and discard the unfinished tail. On tool or function output, tool markup or non-text content, close the stream and use the fixed fallback if speech has not started. Otherwise end the turn. Escape text for Azure SSML and stream raw mono PCM in memory. Use session-owned `opuslib_next` codecs and bypass recording and reporting.
- Use only the public persona in `prompts/demo-hu.txt`. On each turn append a fresh `<context>` block with Europe/Budapest time, date, Hungarian weekday and the fixed location Hungary. Count the block in `input_bytes`. Store only the last three complete exchanges of user text and spoken answers in tab-local RAM, dropping oldest pairs to fit the input cap. Treat all STT as user text, including JSON-looking speech.

### Jokes and riddles

After the sleep check, `core/demo/humor_route.py` uses the shared rules in `core/utils/humor.py`. Direct requests such as “Mondasz egy találós kérdést?”, “Mesélsz egy viccet?” and “Találós kérdést tudsz feltenni?” start an activity. Quotes, negations and passing mentions go to chat.

During a riddle, repeating the clue or saying “Fejtsd meg!” repeats the question and preserves the hint and guess counts. “Tippet kérek!” asks for a hint. An exact normalized answer or alias solves the riddle, also with filler words around it (“Könnyű, katica!”), but not when negated, in a list or inside a longer question. A wrong guess invites another try or an explicit “Feladom” and offers a hint if one remains. The game and its pending offer expire after 180 seconds without a move on the session clock. Any other unclear reply, such as a misheard guess, gets a fixed local prompt to try again and keeps the game. After two in a row, or “Nem tudom, mi az”, the server offers a hint, and “Nem tudom” accepts it. “Várj” keeps the game too. None of these turns reach the model. Commands, everyday topics and questions such as “Ki vagy?” clear the game and go to chat.

The server remembers a hint, joke or riddle offer for one reply. A short “igen” accepts it, including when the fixed fallback asks “Kérsz egy találós kérdést?” A refusal gets a short acknowledgement and leaves any riddle open for another guess. After “Feladod?”, a bare “igen” prompts the visitor to say “Feladom” explicitly. The model names the exact request to say when suggesting humor. Its output never sets a pending offer.

The demo uses the age-four catalog because it cannot verify a visitor's age. The socket keeps recent catalog IDs, the game and the pending offer in memory. Only the visitor's words and spoken replies enter dialogue. Each local reply counts toward the session limit and daily `llm_turns` cap. Settlement charges actual STT and TTS usage and refunds all reserved tokens. The gateway stays stateless and tool-less. Client MCP calls remain forbidden.

### Configuration

Code defaults in `DemoSettings`, documented as an optional block in repo-root `ai-robot/config.example.yaml`. **Disabled by default**. Only a boolean `true` enables the demo. No Home Assistant settings change. Treat zero or invalid positive limits as unavailable, never unlimited.

```yaml
demo:
  enabled: false
  origin: https://mikrobi.istvan.io
  llm: null  # Selected profile, named entry under LLM, or dedicated mapping below
  azure: null  # Selected speech settings unless overridden
  model_name: null  # Optional model override on that gateway
  voice: null  # Inherit the selected Azure voice, or set a public Neural voice
  max_sessions: 3
  ticket_s: 10
  hello_s: 2
  max_pending_hellos: 6
  max_pending_hellos_per_ip: 3
  max_mints: 6
  body_timeout_s: 3
  session_s: 240
  idle_s: 45  # Socket inactivity
  listen_idle_s: 10  # Silence after auto listen start
  goodbye_grace_s: 5
  utterance_s: 15
  max_turns: 12
  auto_vad: true
  mint_per_ip: 20
  mint_window_s: 600
  trusted_proxies: []
  turnstile:
    enabled: false
    site_key: null
    secret_env: DEMO_TURNSTILE_SECRET
  input_bytes: 9216
  output_tokens: 220
  reply_chars: 360
  daily:
    timezone: Europe/Budapest
    stt_seconds: 900
    tts_chars: 16000
    llm_tokens: 1500000
    llm_turns: 120
```

`enabled:false` returns 404 for mint and rejects demo upgrades. On disable or shutdown cancel active demos and release leases. No new tasks when disabled. Reserve the demo namespace even then. All tunable demo limits live here. Protocol sizes below are fixed validation bounds.

When `selected_module.TTS` points to a `type: multi` entry, the demo checks `default` first (or the first configured engine if no default matches), then `fallback` in order. It uses the first Azure engine's `api_key`, `region`, `voice`, `rate`, `pitch` and `robot_fx`, with the same validation and defaults as a plain Azure entry. If that voice has its own `rate`, `pitch` or `robot_fx` in `voices`, those apply. The demo reads the configured public voice and falls back to `hu-HU-NoemiNeural` when no `voice` is set. If the chain has no Azure engine, set both `demo.azure` and `demo.voice`.

### Deployment checks

- If the enabled demo's settings fail validation or admission fails to start, mint returns 503 and startup emits one warning or error with the affected configuration or component. The robot listeners continue starting.
- The base server requirements and the add-on image pin `azure-cognitiveservices-speech==1.53.2`. Rebuild the base image for requirements changes. Even with robot REST ASR, the demo needs the SDK. An enabled demo that cannot load it logs one startup error, starts no sweeper and returns 503. Check the target architecture and native libraries before enabling.
- Replace the old `trusted_proxy_cidrs` setting with `demo.trusted_proxies`. Configure it with the actual immediate TCP peers for **both** HTTP and WebSocket ingress. For a verified loopback-only cloudflared connection, use `["127.0.0.1"]` or the observed IPv6 loopback address. In Docker, verify whether the server sees the tunnel container or bridge gateway, then use that IP or the narrowest dedicated proxy CIDR. Every host in a trusted network can supply the header. Leave the list empty if the proxy does not overwrite client-supplied values. In that case all visitors behind one proxy share its source limits.
- Apply upgrade rate limits at the edge. Origin validation is a browser check. Connections still waiting to send their first frame can fill the aggregate read limit across multiple source IPs.
- The demo inherits **shared** Azure and gateway quotas unless configured separately. Prefer dedicated resources with provider-side concurrency, generation and spend limits. The local token debit is an estimate when a stream ends before usage arrives. It cannot guarantee a bill or protect robot capacity upstream.

For dedicated providers, replace the `llm` and `azure` entries inside `demo` with these mappings. A named `llm` entry remains supported. `demo.azure` takes precedence for both speech directions. `demo.voice` takes precedence for the voice, and prosody and timbre still come from the selected TTS entry or Azure engine when available.

```yaml
  llm:
    base_url_env: DEMO_LLM_BASE_URL
    api_key_env: DEMO_LLM_API_KEY
    model_name: <DEMO_MODEL>
  azure:
    api_key_env: DEMO_AZURE_SPEECH_KEY
    region_env: DEMO_AZURE_SPEECH_REGION
    # Optional full endpoints in place of regional routing
    # asr_endpoint_env: DEMO_AZURE_ASR_ENDPOINT  # wss://
    # tts_endpoint_env: DEMO_AZURE_TTS_ENDPOINT  # https://
```

Fields ending in `_env` name environment variables. Alternatively supply the corresponding field without `_env` in private configuration. Use only one form per field. Missing or invalid explicit overrides leave the demo unavailable. Never commit or log credentials or endpoint values.

### Mint and admission

`core/api/demo_handler.py:DemoHandler.handle_post` accepts `POST /xiaozhi/demo/session`, `Content-Type: application/json`, exact `Origin` equal to the configured HTTPS origin. No cookies needed. Reject cross-site Fetch Metadata, duplicate keys, identity headers, query fields, extra JSON keys, compressed bodies and bodies over 4 KiB. Limit the whole body read to 3 s. Admit at most six concurrent requests across body read, verification and mint. No CORS headers or preflight support. Return UTF-8 JSON with `Cache-Control: no-store` and `Referrer-Policy: no-referrer` on every outcome.

Normal request and 201 response follow. Angle-bracket values denote runtime substitutions. Numeric durations are seconds.

```json
{}
```

```json
{
  "status": "ok",
  "device_id": "<demo-device-id>",
  "client_id": "<demo-client-id>",
  "websocket": {"url": "wss://mikrobi.istvan.io/xiaozhi/v1/?demo=1", "token": "<one-use-ticket>"},
  "expires_at": "<UTC RFC3339 ticket deadline>",
  "expires_in": 10,
  "limits": {"session_s": 240, "idle_s": 45, "listen_idle_s": 10, "utterance_s": 15, "max_turns": 12, "auto_vad": true}
}
```

```json
{"status":"busy","reason":"full","retry_after_s":15}
```

| HTTP | `status` and `reason` | Handling |
|---|---|---|
| 400 / 413 / 415 / 405 | `error` with `invalid_request` / `too_large` / `media_type` / `method` | No reservation |
| 403 | `error` with `origin`, `challenge_required` or `challenge_failed` | Only `challenge_required` also supplies public `site_key` |
| 404 | `error` with `disabled` | Hide start action |
| 408 | `error` with `timeout` | Body deadline expired |
| 429 | `busy` with `rate_limited` | Wait for the rolling window or the outstanding ticket to expire |
| 503 | `busy` with `full`, `budget` or `unavailable` | Retry in 1 s for request saturation or 15 s for full capacity, at local midnight for budget, or in 60 s for unavailable |

All busy replies include integer `retry_after_s` and matching `Retry-After`, rounded up to at least 1. No queue, automatic retries, internal counts or provider errors. Build the WSS URL from the configured origin only.

1. `DemoAdmission.check_rate` keeps a RAM-only rolling deque per process-salted digest of canonical IP. Use a single valid [CF-Connecting-IP](https://developers.cloudflare.com/fundamentals/reference/http-headers/) only from a peer in `trusted_proxies`. Otherwise use the TCP peer. Ignore X-Forwarded-For. Expire empty buckets, refuse new ones beyond 4,096. Count admitted POSTs including challenges before verification.
2. With Turnstile on, `{"turnstile_token":"<widget-response>"}` replaces `{}`. Before allocating a slot, POST to [Siteverify](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/) with the configured environment secret and response. Require success, expected hostname and action `mikrobi_demo`. Bound to 3 s and six concurrent checks. Reject invalid or reused responses. Missing configuration or verifier outage fails closed. Never log inputs. Recheck capacity and budget atomically after verification.
3. `core/demo/admission.py:DemoAdmission.mint` generates independent `demo-` + 32 lowercase random hex digits and `demo-client-` + 32 random hex digits, and an opaque `d1_` + unpadded base64url of 32 random bytes. Use the OS CSPRNG. Regenerate on collision. Only this registry can resolve a `demo` profile. Reject reserved device prefixes in robot configuration and never consult a robot household for demo identity. Keep one unclaimed ticket per source for at most 10 s by default. Store the ticket digest, source digest, IDs, expiry and budget reservation in RAM. Clear the lease source digest on claim. Pending + active + closing ≤ `max_sessions`. No file registration, token refresh, IP identity, or client choice of IDs. Mint only on wake, including after a reload.
4. **Existing behavior** at `core/websocket_server.py:93–123` copies `device-id`, `client-id` and `authorization` from the query only if the device header is absent. `_handle_auth` expects `Bearer ` plus the token when enabled. `AuthManager` signs the exact client, device and timestamp with HMAC-SHA256, checks age on connect only and defaults to 30 days. The `allowed_devices` exemption applies only without the file allowlist. Preserve this robot path.
5. **Demo wire choice** uses a fixed `?demo=1` selector and the credential in the first `hello` over WSS, avoiding bearer URLs in access logs per [OWASP WebSocket guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html). The selector grants nothing. A frame must never select or upgrade a profile. `WebSocketServer._http_response` checks exact path, query and origin. Reject mixed identity headers, duplicates and the MQTT flag. Reject malformed or disabled demo upgrades before fallback. `_handle_connection` branches before header copying, logging, robot auth, construction and robot `finally`. Allow six general waits for the first frame and one additional read per live unclaimed ticket. Limit all unvalidated waits to three per source IP by default, using the same proxy trust rules as mint. Require a single ≤4 KiB text hello within 2 s. After checking ticket format, registry presence and expiry, reserve the handshake by ticket digest. Validate the rest of the hello and consume the ticket only on a successful claim. Visitors sharing a source IP can use distinct tickets. Allocate providers only after verification and enforce transport bounds using per-demo connection limits.
6. `DemoAdmission.claim` runs without yielding on the event loop and validates the ticket digest, both IDs, unused status and monotonic deadline. Consume and transition pending → active once, create a separate UUID session and start its clock. Reject mismatches with WS 4401, invalid protocol 4400, denied capability 4403, overload 4429. No fallback to robot handling. Reserve `demo-` and `demo:` on identity fields. Match only `d1_` followed by exactly 43 URL-safe base64 characters in authorization fields on robot OTA, WS, vision and departures **before** any skip/test-client path. Reject mixed markers irrespective of header/query precedence. On robot-only paths return OTA 403, departures/vision 401 and WS auth failure for demo credentials. Never call `AuthManager.generate_token` or vision `AuthToken.generate_token` for a demo.

### Limits, accounting and cleanup

- `core/demo/budget.py:DailyBudget.reserve/settle` runs off the event loop through `asyncio.to_thread` with one serialized writer and SQLite transactions in `data/demo/usage.sqlite3`. One row per Budapest calendar day, integer totals only. Under the demo admission lock, test **spent + held + requested ≤ limit in every dimension**, debit worst case durably before returning success, then refund unused units once. No provider or network calls under the lock. A crash retains outstanding debits, never resets spend. Keep today and yesterday. Attribute each reservation to its local start day, settle against that row across midnight, re-reserve unused first turns on day change. Use timezone-aware next midnight, including DST. Storage errors stop new demo spending.
- Mint reserves the first turn and one fixed goodbye. Each subsequent accepted `listen/start` reserves another turn. Per turn reserve `utterance_s × 1000` STT ms, `reply_chars` TTS characters, one completion and `input_bytes + 256 + output_tokens` token units (9,692 by default, including system, context, history and framing). Reserve the goodbye text separately by length. Reject oversized input after trimming history, never truncate the system prompt. Count accepted starts including silence against the 12-turn limit. Charge actual decoded samples sent to STT, including silence, at the negotiated frame duration. Count Unicode characters submitted for synthesis including fixed replies. Count every submitted completion, even if canceled. Settle from gateway prompt + completion usage when available. Refund all unsent operations, including expired tickets. After dispatch, missing usage, timeout or uncertain delivery retains that operation's full debit. No automatic provider retries.
- The budget caps service units. Token reservations are conservative estimates unless the gateway guarantees a bound. They cannot guarantee an invoice amount. Require bounded completions and verify framing assumptions on the chosen gateway. Record reported overages in full and suspend further admissions that day on a bound violation. The independent turn ceiling remains enforceable without token reporting. If settled spend leaves less than a full turn plus goodbye at mint, return `busy/budget`. If a later reservation fails, end with the reserved goodbye. If only temporary holds block mint, use `full` and retry in 15 s.
- Use independent monotonic timers. The socket idle limit is 45 s waiting for a start or further input. Manual mode still requires a packet or stop within 2 s. Auto mode also has a 10 s no-speech deadline. Seal on the earlier of `floor(utterance_s × 1000 / frame_duration)` frames or 15 s elapsed. Decode exactly `16 × frame_duration` mono samples per packet.
- Bound audio to real time plus four packets of jitter. Only the first auto start may additionally send up to 3 s of buffered wake audio. Bound the recognition pipe buffer with room for ten packets, initial wake audio and one second of SDK startup. Limit each packet to 1,275 bytes, each control to 4 KiB and controls to ten per second. Reject invalid or out-of-state input and overload. Serialize stop behind accepted frames.
- One active turn per socket. Allow 3 s for STT finalization, 8 s for the first text token and 20 s for the entire completion. Require the first audio within 5 s of the first sentence. Cap playback at 30 s per turn (`PLAYBACK_LIMIT_S`). Lazily start `max_sessions` isolated `core.demo.speech_worker` processes when the first verified visitor reaches the media phase. Workers load the Speech SDK before reporting readiness. Each worker handles one turn and is replaced after use, failure or timeout. Pass credentials, audio and results through anonymous pipes with async I/O. Run process creation, termination and reaping in worker threads. Clean up the process and release its permit even if a native SDK call hangs. Shutdown reaps the entire pool. On saturation shed demo work. Verify shared provider headroom before promotion. Local admission cannot reserve external provider capacity for the robot.
- At 240 s stop input and cancel unfinished generation. End idle sessions and sessions after the twelfth reply the same way. Drain or end the current TTS sequence, then send the fixed goodbye in section 4 with at most 5 s total grace. No LLM. If synthesis fails, send the fixed caption and close. A deliberate Stop or transport loss releases immediately without new speech.
- `DemoAdmission.sweep` prunes unclaimed tickets and rate entries every second. Mint also expires stale tickets. Rejected hello releases only its pre-auth slot. `DemoSession.close` is idempotent on disconnect, failure and shutdown. Invalidate callbacks, cancel and await owned tasks, stop SDK streams, close transports/codecs, drop PCM, dialogue and token references, settle once and release the lease in `finally`.
- Keep `mint/denied/started/ended` counts by fixed outcome and daily spend only. Suppress demo aiohttp access logs, WS frame/handshake logs, SDK tracing, HTTP client payload logs and exception bodies **before** the stdlib bridge, including rejected requests. No IDs, addresses, headers, close text, transcripts, prompts, audio, traces, analytics or per-session files. Keep legacy logs in place. Route new robot diagnostics by scope, suppress unscoped payloads in worker threads. Require stateless gateway calls without shared conversation, tools, request-body logging or retained recordings. Confirm external processing/retention separately before publication.
- Scale by replacing the `mint/claim/reserve/settle/release` backend with atomic shared leases and counters before running multiple processes. Use expiring owner leases and unique settlement IDs. HTTP and WS may land on different replicas. Keep media and dialogue on the accepting socket only. Raising the configured cap must follow Pi and provider load checks.

## 4. Browser protocol

### Contract v2 — wake, conversation and sleep

The protocol still uses hello version 1. The client starts `off`. **Bekapcsolás** enables `sleep` with local wake detection only. The sleeping page sends no audio, mints no ticket and occupies no slot. “Mikrobi” or “Figyelj, Robi” wakes it. Tapping the face or **Ébreszd fel** does the same thing, including when the wake detector is unavailable.

On wake, play the two short wake tones, enter `connecting` and mint once. Hold at most 3 s of audio captured after the wake word in local memory. After hello and MCP, start `listening`, send that buffer first, then stream live audio. The server ends each turn. The tab goes through `thinking` and `speaking`, waits for playback to drain, then starts listening again on the same socket. There is no barge-in. The server never opens the mic itself.

A normal close returns the page to `sleep`. Treat `idle` like `sleep`. For `budget`, show the daily-limit notice and stop wake detection. A full mint shows a brief busy notice and returns to sleep. Honor the retry delay. Admission allows 20 requests per IP over 600 s, with three total slots, 240 s per session and twelve turns by default.

### Wire sequence

Text messages are UTF-8 JSON objects. Binary messages contain one raw Opus packet each. Directions below are **C** for tab and **S** for server. `<sid>` is the UUID from the server hello. Examples use the shapes read in the server. `auth`, the restricted MCP exchange, error closes and server stop notification are demo-specific. Each line in a JSON Lines block is a separate WS message.

**1. C → S** connects to the returned URL then sends the following first frame. `auth` is the only extension to this hello. The physical device keeps its existing authentication and hello. Never echo credentials.

```json
{"type":"hello","version":1,"transport":"websocket","features":{"mcp":true,"emoji":true},"audio_params":{"format":"opus","sample_rate":16000,"channels":1,"frame_duration":60},"auth":{"device_id":"<demo-device-id>","client_id":"<demo-client-id>","authorization":"Bearer <one-use-ticket>"}}
```

**2. S → C** returns the following acknowledgement. `core/connection.py:273–276` adds `session_id` to `config.yaml:91–100 xiaozhi`. `H/helloHandle.py:55 handleHelloMessage` permits a PCM switch for existing clients and otherwise keeps the configured output rate. Demo fixes Opus at these rates and rejects unsupported formats, versions, features, extra auth fields or a second hello.

```json
{"type":"hello","version":1,"transport":"websocket","audio_params":{"format":"opus","sample_rate":24000,"channels":1,"frame_duration":60},"session_id":"<sid>"}
```

**3. S → C then C → S** exchange MCP. The robot schedules initialize and list concurrently after hello. `T/device_mcp/mcp_handler.py:19 send_mcp_message, :188 send_mcp_tools_list_request` wraps JSON-RPC without `session_id` and normally includes `roots`, `sampling` and `vision:{url,token}`. The last uses a separate one-hour `core/utils/auth.py:79 generate_token` credential. Demo builds the following two requests itself, in order, and accepts only the corresponding empty responses once within 5 s. No paging, catalog registration, initialized notification or calls. Enable talk after queueing both responses in order.

```jsonl
{"type":"mcp","payload":{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"XiaozhiClient","version":"1.0.0"}}}}
{"type":"mcp","payload":{"jsonrpc":"2.0","id":2,"method":"tools/list"}}
```

```jsonl
{"type":"mcp","payload":{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"MikrobiWeb","version":"1.0.0"}}}}
{"type":"mcp","payload":{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}}
```

**4. C → S** sends a start after MCP or after the last reply has drained, followed by continuous binary packets including silence.

```json
{"type":"listen","state":"start","mode":"auto","session_id":"<sid>"}
```

Uplink is 16 kHz mono Opus in the negotiated 20, 40 or 60 ms frames. Downlink is always 24 kHz mono Opus in 60 ms packets (1,440 samples, 2,880 PCM bytes). Pad a final partial frame with zeros. No Ogg, WebM, WAV, base64, RTP or MQTT prefix.

**S → C** sends the following stop before `stt` at turn end or at the hard utterance limit. Gate the mic immediately on stop, `stt` or `tts/start`. Auto mode requires no acknowledgement. The server discards a bounded tail of in-flight audio for up to one second. A new start during processing or speech is a protocol error.

```json
{"type":"listen","state":"stop","session_id":"<sid>"}
```

- `core/demo/turns.py` ports the public rules from `P/asr/turn_end.py` and `P/asr/azure_stream.py:_watch`. The per-turn Silero detector uses the robot's 0.5/0.2 hysteresis and three of five 32 ms windows. An Azure partial or final can also establish speech. The demo keeps its own fixed waits, listed below, not the robot's `WAITS` by situation, with no learned phrases or cross-session adaptation.
- After speech, wait 450 ms for a quick command or short question/exclamation, 800 ms for a complete sentence, 1,800 ms for an unfinished phrase, 2,000 ms for a name or greeting addressed to Mikrobi, or 1,200 ms if recognition is still empty. Allow 150 ms for text coverage, 450 ms of stability, and at most 2,500 ms of silence for lagging results. Azure segments at 600 ms. On seal, allow 400 ms for a final before using the latest partial.
- Without speech, even a continuous stream of silent frames reaches `listen_idle_s` and causes stop then close 1000 `sleep`. The demo chooses 10 s within its 15 s utterance cap. The robot's `H/receiveAudioHandle.py:no_voice_close_connect` has a 120 s server fallback. The example disables `end_prompt`, so silence ends quietly here too.
- Compatibility clients can still send `"mode":"manual"` and end the turn with a client stop. Only manual clients acknowledge a server hard-limit stop with a stop within one second. Setting `auto_vad: false` disables the new auto flow.

Robot-only example `{"type":"listen","state":"detect","text":"Mikrobi"}` reaches wake/chat or special `[proactive]` and `[device_call]` branches at lines 183–260. **Reject all detect frames on demo** with 4403. Plain text, IoT, server commands, abort, ping JSON and unrelated MCP also have no demo handlers.

**5. S → C** replies after final STT. `H/sendAudioHandle.py:330 send_stt_message` trims edge punctuation and sends `tts/start` immediately, before the first sound. `U/textUtils.py:84 get_emotion` and `P/tts/azure.py:69` send emotions, sometimes per segment. `H/sendAudioHandle.py:23 sendAudioMessage, :287 send_tts_message` sends captions and drains audio before stop.

```jsonl
{"type":"stt","text":"Mondj egy találós kérdést","session_id":"<sid>"}
{"type":"tts","state":"start","session_id":"<sid>"}
{"type":"llm","text":"🤔","emotion":"thinking","session_id":"<sid>"}
{"type":"tts","state":"sentence_start","text":"Fekete frakk, fehér ing, jégen totyog, vízbe ugrik.","session_id":"<sid>"}
{"type":"tts","state":"sentence_start","text":"Melyik madár repül a víz alatt?","session_id":"<sid>"}
```

Send the corresponding binary packets after each `sentence_start`, repeat emotion/caption/audio as needed, then `{"type":"tts","state":"stop","session_id":"<sid>"}`. `llm.text` carries an emoji. Demo defaults to happy and strips a recognized leading emotion from synthesis. On empty input send `{"type":"llm","text":"","emotion":"dont_understand","session_id":"<sid>"}` as in `P/asr/azure_stream.py:554 _send_not_understood` and return to ready without a completion. After this signal or a fully drained reply the client sends another auto start without a new hello. Reject a mismatched session ID. Provider failure closes 1011 with fixed reason `unavailable`.

**6. Goodbye.** Match standalone final STT requests using the accent-insensitive rules of `core/utils/exit_phrases.py`, `H/intentHandler.py` and robot prompt rule 4. A first “szia” or “csá” is a greeting. A later one, “aludj”, “mondom, hogy ne figyelj” and other clear exits receive the robot's short fixed farewell without a completion. For other conversational endings the model can append the exact terminal marker `[[ALVÁS]]` to its goodbye. Remove it across stream boundaries before captions, speech or history. Either spoken path sends one farewell, then `tts/stop` and close 1000 `sleep`.

For session limits there is no `goodbye` type in `H/textMessageType.py`. Follow `H/intentHandler.py:23 handle_user_intent` and `H/sendAudioHandle.py:23 sendAudioMessage` with a final TTS exchange. Send audio between caption and stop, then WS close 1000 with reason `time`, `idle`, `turns` or `budget`. The tab drains already received audio on this normal close.

```jsonl
{"type":"tts","state":"start","session_id":"<sid>"}
{"type":"tts","state":"sentence_start","text":"Köszönöm a beszélgetést! Szia!","session_id":"<sid>"}
{"type":"tts","state":"stop","session_id":"<sid>"}
```

## 5. Website client

### Route and headers

Use `public/site/probald/index.html`. The existing `src/worker.js:16–34 fetch` and [Static Assets directory handling](https://developers.cloudflare.com/workers/static-assets/routing/advanced/html-handling/) already serve `/site/probald/`. Keep `run_worker_first`, the GET/HEAD test, 405s and origin pass-through. Add **Próbáld ki élőben** beside the hero links (`public/index.html:61`) and in `#beszelgetes` (`:309`). The homepage stays passive. Load only local assets on the demo page.

`src/worker.js:8–13` currently denies the microphone and relies on `default-src` for connections and scripts. Apply this exact diff to the copied headers only on the canonical demo document, including HEAD and revalidation. Use pathname irrespective of tracking queries.

```diff
- Permissions-Policy: camera=(), microphone=(), geolocation=()
+ Permissions-Policy: camera=(), microphone=(self), geolocation=()
- Content-Security-Policy: default-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'
+ Content-Security-Policy: default-src 'self'; script-src 'self'; worker-src 'self'; connect-src 'self' wss://mikrobi.istvan.io; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'
```

On **`/site/probald/codec-worker.js` only**, append `; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'` to the original CSP. Serve `opus.wasm` as `application/wasm`. Use an external same-origin dedicated worker with its [own response CSP](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy#csp_in_workers). This limits [Wasm compilation](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/script-src#unsafe_webassembly_execution) to that worker. [Explicit WSS](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/connect-src) covers browsers where self misses WebSockets. No blob workers, inline script, general eval, CDN or broad microphone grant.

Turnstile is off. Its [widget must load directly](https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/) from Cloudflare. Enabling it requires an explicit site exception to the self-hosted-only rule. For that opt-in release only, extend demo `script-src` with `https://challenges.cloudflare.com` and add `frame-src https://challenges.cloudflare.com` per [Cloudflare CSP guidance](https://developers.cloudflare.com/turnstile/reference/content-security-policy/). Load `/turnstile/v0/api.js` from that host only on `challenge_required`, render with the returned site key and configured action, then resubmit once. No pre-clearance. Without the matching site release, fail closed with the unavailable message.

### Codec decision

**Prefer self-hosted libopus Wasm** for deterministic packet duration and a single mobile path. Vendor [libopus 1.6.1](https://opus-codec.org/downloads/) with upstream [BSD-3-Clause notice](https://opus-codec.org/license/), checksum, source and reproducible one-time build recipe. Export only mono encode/decode, packet inspection, reset and allocation. No threads, dynamic code generation, model extras or runtime downloads. Target ≤350 KiB compressed, measure in ticket B. Ship the reviewed binary and thin wrapper as static assets. The site still has no build step.

| Platform | Native fallback expectation |
|---|---|
| Chrome and Edge | Audio interfaces from 94, Opus configuration from Chromium 110. Probe exact 60 ms output |
| Firefox | Desktop interfaces and Opus options from 130. Plan for Wasm on Android |
| macOS Safari and iOS Safari | Audio interfaces from 26. Earlier WebKit needs Wasm. Probe on 26+ too |

These are API floors from MDN [encoder data](https://github.com/mdn/browser-compat-data/blob/main/api/AudioEncoder.json) and [decoder data](https://github.com/mdn/browser-compat-data/blob/main/api/AudioDecoder.json). Verify them on actual devices. [WebCodecs Opus](https://www.w3.org/TR/webcodecs-opus-codec-registration/) defaults to 20 ms. If Wasm fails, require both `isConfigSupported` checks and a local encode/decode smoke test before mint. Configure `codec:"opus"`, mono, 16,000 Hz, 24 kbps, `opus:{format:"opus",frameDuration:60000}`. Verify one raw 60 ms packet per input and a known 24 kHz test packet decoded to 60 ms. Use `EncodedAudioChunk` type `key`, no description, timestamps advancing 60,000 µs, actual returned `AudioData.sampleRate`, and close every data object. Reject silent substitution of 20 ms frames. No mid-session switch. If neither works, show “Ezen a böngészőn most nem működik a hang.”

### Interaction and audio

1. Show “Mikrobi webes bemutatója” and “A hangodat a válaszhoz online dolgozzuk fel. Ne mondj nevet, címet vagy más személyes adatot!” before **Bekapcsolás**. On the gesture, immediately create/resume `AudioContext` and play a silent buffer for iOS [audio unlock](https://developer.mozilla.org/en-US/docs/Web/API/Web_Audio_API/Best_practices#autoplay_policy). Request `getUserMedia` with `video:false` and `audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}`. Initialize the local wake detector, worklet and codec. Keep sleep audio local. On interruption require another gesture. Wake lock optional, visible active page only.
2. On wake, fetch with credentials omitted, validate the fixed WSS host/path/query, set `binaryType="arraybuffer"`, handshake and forget the ticket. Keep everything in RAM. Show remaining `mm:ss` from a monotonic clock starting at hello, use returned limits, and let the server close authoritatively. Disable duplicate starts.
3. Follow contract v2 for wake and auto listening. Show **Figyelek** when ready. `capture-worklet.js` downmixes and low-pass resamples from the actual context rate including 44.1/48 kHz, retaining phase across blocks. Transfer signed PCM at the negotiated duration to `codec-worker.js`. No mic monitor. Send one packet per message.
4. Gate input on server stop and show **Gondolkodom**. Keep the mic closed through synthesis and playback. Prebuffer two downlink packets and schedule gaplessly on the audio clock using the actual sample duration. Resume only after `tts/stop`, decoder flush and final source end, or an empty-turn signal.
5. Use `stt.text` for **Te**, append `tts/sentence_start.text` under **Mikrobi** via `textContent` and a polite live region. Load unchanged `/site/eyes-engine.js` before page JS. Follow `public/site/app.js:35,135` and `eyes-engine.js:670,726` with `frame(id,t,p,live,opts,prev)` and SVG `shapes/texts`. Map ready/recording/waiting/audible to `idle/listening/thinking/speaking`. Allow only engine `emo` states, mapping `thinking` → `thinkingEmo`. Handle `dont_understand` separately as `dontUnderstand`. Set `live.talkOn` only while audible. Use static poses for reduced motion, pause offscreen, no filters or blending on eyes or ancestors. Keep visible focus and a 360 px layout.
6. **Leállítás**, page hide, navigation and errors stop tracks, queued playback, workers, WS, context and wake lock. Clear captions and buffers. Show “Engedélyezd a mikrofont a beszélgetéshez.” on denial, “Most minden hely foglalt. Próbáld meg kicsit később!” on full/rate limit, “Mára elfogyott a beszélgetési idő. Gyere vissza holnap!” on budget, “Megszakadt a kapcsolat. Próbáld újra!” on network loss and “A bemutató most nem elérhető.” when unavailable. Honor retry delay. A new wake starts a fresh session.

## 6. Security, privacy and verification

### Release checklist

- [ ] **Authority.** Only a live, bound lease constructs a demo. Reject reserved aliases and cross-use at OTA, WS, vision and departures. Test with robot auth exemptions toggled. Invalid demo traffic never falls through. `core/api/vision_handler.py:32 _verify_auth_token` must reject demo markers before its optional test bypass. No credential in URLs, storage or logs.
- [ ] **Household context.** Seed distinct synthetic canaries in backstory, base and quick prompts, family, digests, short memory, voice names, greetings, hints, corrections, coordinates, stops and tool schemas. Inspect every STT setting, LLM request, TTS input, caption, error, and concurrent tab. Require zero matches, including during startup, reload and failures.
- [ ] **Private actions.** Make HA, family, voice enrollment, bag, camera, IoT, remote MCP, departures, device-call, story overrides, admin and proactive entry points fail the test if invoked. Exercise detect text, forged tools/list, tools/call, alias collisions, nested tool batches, LLM function output and spoken requests. Assert no schema, vision capability, side effect or outbound request except the three provider calls and optional verification.
- [ ] **Storage.** Watch writes with real recording features enabled in a synthetic fixture. Require zero demo history, WAV/FLAC, vectors, learning, reports, settings, admin status, robot spend and captured log events. Check temp directories, stderr, callbacks after cancellation, no-match and provider errors. Only anonymous ledger totals may change.
- [ ] **Boundary of the guarantee.** The server must supply no household or other visitor data. Visitors can still speak personal information. Verify gateway statelessness, provider retention, child-appropriate responses and the notice before launch. The unchanged `OTAHandler.handle_post:162–178,299–305` authenticates an allowlisted **identifier** at provisioning, without a device-held proof. Someone independently knowing a real MAC could request real OTA credentials. Demo tickets confer no such authority. Stronger physical provisioning requires a separate compatibility decision.

### Tests to add

Use `tests.ai_robot_paths.load_module` with new flat `_MAP` entries, unique aliases, `patch.dict(sys.modules, …)` stubs as in `tests/test_proactive.py`, fake clocks, temporary roots and no network. No `sys.path` edits. Run targeted modules with `python -m unittest` from the server directory in a clean fixture. Avoid importing the live app or loading deployment config.

| Under `main/xiaozhi-server/tests/` | Required assertions |
|---|---|
| `test_device_scope.py` | Pin once, restart, removal, normalization, two profiles on one device, two devices in one home, simultaneous sockets, reload, late saves, target ambiguity, scoped purge and unchanged legacy paths |
| `test_demo_admission.py` | Mint schema, challenge and trusted-IP cases, 50 racing mints yield at most three leases, single winner on replay, wrong IDs, TTL, full/disabled, stale leases, WS origin and robot route parity |
| `test_demo_budget.py` | Race the last units, missing usage, failures, duplicate settlement, disk failure, restart, midnight/DST, long silence, forced limits, goodbye reserve and zero leaked slots |
| `test_demo_protocol.py` | Hello/MCP transcripts, raw packet duration and rate, wake buffering, auto and manual stop, continuous turns, flood/oversize, forbidden messages, empty recognition, exit phrases, marker stripping and silent sleep |
| `test_demo_privacy.py` | All checklist canaries, forbidden-call spies, file/log capture, startup caches primed by robot, provider failures, no tool execution even if model returns a call |
| `test_demo_speech.py` | Real subprocesses with a fake Speech SDK, spawn-to-ready timing, off-loop lifecycle, startup and recognition timeouts, worker replacement and shutdown |
| `test_robot_compat.py` | Fixed-clock OTA and WS fixtures with demo off/on/full, same firmware URLs, token verification, robot hello, vision handshake, prompt, effective tools, audio, story, family, HA, bag and voice behavior |

The offline `test_demo_e2e.py` pairs the client with in-memory demo sockets for the manual and multi-turn auto flows.

**End-to-end plan** for repo-root `ai-robot/tools/web_demo_e2e.py`. Use `aiohttp`, `websockets`, `wave` and `opuslib_next` against an isolated test server with fake providers, generated test auth, synthetic allowlisted hardware and disposable stores. No production MACs or child recordings.

1. Capture the baseline from the unmodified revision with deterministic time and provider fixtures. Repeat on the candidate. Compare response shapes and values, verify tokens in memory, normalize only nondeterministic IDs and times. Never emit credentials.
2. Mint and claim each of three sessions in order with the configured Origin, then run them concurrently. Assert distinct device/client/session IDs, a fourth `503 busy/full` and a successful concurrent robot OTA + bearer WS, normal tool list and one complete robot turn.
3. On each socket send the exact handshake, encode a distinct non-personal 16 kHz mono S16 WAV in paced packets and stream silence until server stop in auto mode. Decode 1,440-sample replies, verify matching captions/emotions and no cross-tab markers. Force a private model call, assert safe substitution and zero invocations. Send a forged MCP `tools/call` for `home_control` on one connection and expect 4403. The others must continue.
4. Test replay, immediate replacement, idle, four-minute timeout with goodbye, abrupt loss and exhausted budget. Snapshot stores against a robot-only control run, inspect anonymous totals, zero active slots and success of another robot turn. Repeat with optional staging speech providers only after privacy checks. Report pass/fail and aggregate timings only.

## 7. Two implementation tickets

Freeze the JSON examples, order, close reasons, limits and failure codes in sections 3–4 as the shared contract. A tests with a Python client. B tests with deterministic fetch, WS and audio doubles. Neither needs the other repository to start.

### A — Server isolation and public admission

File list relative to the server directory, using the prefixes in section 2. Braces enumerate individual files. Function targets are in the audit and section 3.

| Work | Files |
|---|---|
| Add policy, admission and media | `core/{device_scope,agent_policy}.py`, `core/demo/{__init__,config,admission,budget,turns,session,providers,speech_worker}.py`, `core/api/demo_handler.py`, `prompts/{demo-hu,isolated-robot-hu}.txt` |
| Wire listeners, reject cross-use, pin scope | `app.py`, `core/{http_server,websocket_server,households,connection,thinking_filler}.py`, `core/api/{ota_handler,vision_handler,departures_line_handler}.py`, `config/logger.py` |
| Bind observers and physical stores | `A/{server,services,audio,diagnostics,voices}.py`, `A/static/{index.html,app.js}`, `U/{turn_record,history_store,memory_digest,device_status,output_counter,story_mode,phrase_learning,prompt_manager,wakeup_word,barge_in_record}.py`, `V/{__init__,enrollment,service}.py`, `P/memory/mem_local_short/mem_local_short.py` |
| Pin provider state, prevent inherited hints and gate tools | `P/asr/{azure_stream,phrases}.py`, `P/intent/intent_llm/intent_llm.py`, `P/tts/azure.py`, `H/{helloHandle,intentHandler,receiveAudioHandle,sendAudioHandle}.py`, `H/textHandler/{listenMessageHandler,iotMessageHandler,mcpMessageHandler}.py`, `T/{unified_tool_handler,unified_tool_manager}.py`, `T/server_plugins/plugin_executor.py`, `T/device_mcp/{mcp_client,mcp_handler}.py`, `F/{family_memory,voice_profile,home_control,home_control_core,get_departures,departures_core}.py` |
| Tests and docs | `tests/ai_robot_paths.py`, the six test files in section 6, repo-root `ai-robot/{config.example.yaml,ADMIN_PANEL.md,tools/web_demo_e2e.py}` |

**Done when** the six suites, existing ai-robot regressions and concurrent E2E pass. With explicit demo opt-in, three tabs converse while the legacy robot completes the same OTA, WS, private tool and recording flows. Demonstrate two isolated real scopes, restart persistence, bounded queues, cleanup and disabled/full/budget behavior. No firmware, allowlist, tunnel, add-on or live data migration.

### B — Static website and audio client

All files relative to `/Users/i/Dev/mikrobi-site`.

| Work | Files |
|---|---|
| Links and demo-only headers | `public/index.html`, `src/worker.js` |
| Add page, controls, captions, eyes and wire handling | `public/site/probald/{index.html,demo.css,demo.js,protocol.js,eyes.js}` |
| Add capture, playback and codecs | `public/site/probald/{audio.js,capture-worklet.js,codec-worker.js,opus.js,vendor/opus.wasm,vendor/COPYING.txt}` |
| Checks and provenance | `scripts/check.mjs`, new `scripts/check-demo.mjs`, `README.md` |

Update `scripts/check.mjs:18–53,86–109` to resolve the directory index in link checks and fake ASSETS, check both pages, import demo checks and verify MIME, CSP, microphone scope and origin pass-through. The current privacy scanner forbids endpoint strings across all public files. Permit **only** the exact mint and WS path constants in `protocol.js`, remove just those literals before the existing scan and fail on other occurrences. Pin and verify the Wasm digest and license text. Keep private-term checks, homepage/gallery regressions and all 52 eye-state checks. Document permission timing and the offline vendor recipe. Leave `eyes-engine.js` and `wrangler.jsonc` untouched.

**Done when** `npm run check` passes without installation or build, wire fixtures and codec round trips pass, and the release device matrix covers desktop Chrome/Edge/Firefox/Safari, Android Chrome and iOS Safari. Verify permissions, 360 px, Space, canceled gestures, interruptions, reduced motion, half-duplex playback, captions, retry states, countdown and cleanup. Publish the link only after A passes staging and provider privacy checks.

## 8. Product owner decisions

- Is the proposed four-minute, 12-turn experience and daily allowance appropriate for the first promotion? Start with these ceilings and review anonymous totals before raising them.
- Can the public notice and provider retention terms be approved for children? Keep Turnstile off unless abuse justifies its external widget and the site exception.

## Running the offline and client checks

Run the offline tests from `main/xiaozhi-server`. They use synthetic inputs, fake providers and temporary SQLite files. The unittest command avoids the general pytest configuration loader.

```sh
python -m unittest tests.test_demo_admission tests.test_demo_budget tests.test_demo_protocol tests.test_demo_humor tests.test_demo_privacy tests.test_demo_speech tests.test_demo_e2e tests.test_device_auth_keys tests.test_robot_compat
```

For the separate client check, use an isolated staging server with `demo.enabled: true`, a three-slot cap, Turnstile off and fake providers. Install `aiohttp`, `websockets` 14.2 and `opuslib_next` with libopus in the client environment. From the repository root, supply a short, synthetic 16 kHz mono signed 16-bit PCM WAV. The example uses a placeholder host.

```sh
python ai-robot/tools/web_demo_e2e.py https://demo.example.invalid synthetic.wav --frame-ms 20
```

The client opens three sessions, checks the fourth mint, prints captions and checks a forged call is denied. Use `--frame-ms 40` or `60` for the other uplink durations. For separate HTTP and WS listeners, set `--origin` to the configured HTTPS origin and `--ws-base` to the staging socket base URL. Use `-n` and `--cap` for other limits. Only `--save reply.wav` writes the first decoded answer on the client. Never use personal recordings.

To check contract v2, pass a question, optionally a follow-up and a final clip saying “aludj”. The client sends trailing Opus silence until server stop, verifies the order of captions and audio, then verifies close 1000 `sleep`. For a multi-turn sleep run with multiple tabs, one tab tests forged-call rejection after turn one while the others continue.

```sh
python ai-robot/tools/web_demo_e2e.py --mode auto https://demo.example.invalid question.wav follow-up.wav aludj.wav
```

A single WAV defaults to a normal reply. Use `--expect-sleep` for a single farewell or `--no-expect-sleep` for multiple questions without a farewell. Manual mode remains the default for the original compatibility check.
