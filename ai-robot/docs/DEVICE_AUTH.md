# Robot device authentication

A robot’s Wi-Fi MAC is public. The household allowlist controls which identities may connect, and device authentication proves that the caller holds the 32-byte key assigned to that identity. This protects OTA token issuance and access to household data, robot tools, and Home Assistant over WebSocket.

## Protocol

The firmware sends `Device-Auth: v1 ts=<seconds> nonce=<nonce> sig=<signature>`. The signature is unpadded base64url of HMAC-SHA256 with the device key. The UTF-8 input is six lines with no final newline. The lines are `xiaozhi-devauth-v1`, the scope, the lowercase colon-separated Device-Id, the exact Client-Id header value, the decimal Unix timestamp, and the nonce.

- A provisioned robot sends `Device-Auth-Version: 1` on each OTA POST. The server treats the robot as capable if any instance of that header has the value `1`. On a 401 with `device_auth.challenge`, the robot retries once with scope `ota`, the challenge as the nonce, and the timestamp from the challenge. The challenge is still `<decimal Unix seconds>.<22 base64url characters>.<22 base64url characters>`. The proof timestamp must exactly match the prefix. The middle field contains an eight-byte big-endian monotonic millisecond stamp with a random process offset and eight random bytes. The MAC binds both IDs, the timestamp and that field using a key derived from the server key and a process secret. The single-use challenge expires after 120 monotonic seconds. Wall-clock corrections affect the timestamp and returned server time, but cannot shorten or extend the replay window. Success returns the usual OTA response, including server time, firmware information, and WebSocket configuration.
- The robot sets its clock from the OTA response and generates 16 random bytes for each WebSocket or departures proof. The nonce is unpadded base64url. Use scope `ws` or `http:/xiaozhi/departures/line` with the query excluded. The server accepts timestamps within 300 seconds and tracks used nonces per device across both endpoints for at least 600 wall-clock seconds after use. The shared WebSocket and departures replay cache retains used entries through the last wall-clock second in which the proof is valid. If the clock moves back after entries have expired, the server also rejects timestamps at or before the latest proof timestamp it has discarded from that cache.
- In `grace` and `enforce`, OTA, WebSocket, and departures share the same failure limiter for allowlisted and unknown Device-Ids. At ten failures within 300 seconds in the client IP or device-and-IP bucket, OTA and departures return 429 with `Retry-After` for failures. Before the limit, they return 401 for failures. WebSocket uses the same refusal in both cases. A fresh, valid proof bypasses the failure limiter and leaves its counts unchanged. Eligibility is checked separately. Replay rejections count as failures. Missing or invalid Device-Id or Client-Id headers on OTA boot and departures return 401 at any failure count without consulting or charging the limiter. WebSocket still counts these failures and sends the same refusal. At capacity, new failures evict the oldest entries. OTA authentication always issues an initial challenge when both IDs are valid and the request needs proof, even at the failure limit. Issuing that challenge is stateless and leaves the failure counts unchanged. The server issues a real challenge for a keyed ID regardless of allowlist state. An ID without a key gets an indistinguishable dummy challenge that remains unusable even after key import.

The socket peer determines the rate-limit bucket unless it belongs to a configured trusted proxy IP or CIDR and supplies exactly one valid `CF-Connecting-IP`. Robot listeners use `server.auth.device_auth.trusted_proxies`, falling back to `demo.trusted_proxies` when configured, then to `["127.0.0.1", "::1"]` for same-container cloudflared. **The proxy must overwrite any client-supplied header.** Trust only immediate peers you control on both listeners. Set the robot list to `[]` if direct clients can use those addresses or the proxy cannot guarantee replacement.

### Single-process deployment limits

The Pi keeps replay caches in one process. A restart invalidates outstanding OTA challenges even if the server key persists. If the device correctly signs a well-formed challenge whose MAC the current process cannot verify, the server returns 401 with a fresh challenge even at the failure limit. This leaves both failure buckets unchanged. A forged signature still counts as a failure. The robot must sign the replacement challenge to boot. WebSocket and departures nonces still live only in memory. A restart or another replica can allow reuse of a captured proof within the ±300 second timestamp window. Multiple replicas would need a shared, durable nonce store.

In `grace` and `enforce`, robot WebSocket upgrades are accepted only on `server.auth.device_auth.ws_paths`, a list that defaults to `["/xiaozhi/v1/"]`. A trailing slash is optional. Active modes refuse the unsigned `from=mqtt_gateway` framing selector. Keep this list to equivalent robot routes. The existing firmware proof uses the `ws` scope for every configured path. The web demo uses its own admission checks.

### Boot admission

In `grace` and `enforce`, a provisioned r35b robot expects a 401 challenge followed by a 200 with `server_time` and `websocket`. It counts a 401 or 503 on the retry as a failed check and stops after three attempts.

1. The listener suppresses device and access logs by default. It checks both IDs, issues challenges and verifies proofs inline using the in-memory key store. None of these steps reads the body, loads the allowlist or waits for an executor.
2. After consuming a valid proof once, the handler reads the size-limited body. A reserved worker uses one allowlist snapshot for eligibility, privacy and read-failure classification. Without a scope registry it checks membership directly. It decides only from a snapshot that is still the loaded one, and rechecks an admitted scope against the current list. If the read failed, or the list changed in the meantime, it reads again within the budget. Only a verified, eligible public owner lifts log suppression and produces one INFO line, `device auth ok ota <redacted id>`.
3. Concurrent requests for the same normalized device ID share one eligibility deadline of 5 seconds, or less if the boot that started the lookup has less of its response budget left. It includes queue time and retries with short backoffs. Late joiners get only the remaining time. A joiner accepts an answer only if the list was read after its own request arrived. Otherwise it asks again, still within 5 seconds of its arrival, so it never inherits an answer that predates a revocation or an approval. The handler rejects late results. Each handler admits up to 32 distinct lookups, one job each, on workers reserved for eligibility. Firmware and OTA v1 store work runs on the separate verified pool, capped at 32 running or queued jobs, so a blocked store cannot refuse the next boot. Workers retain their slots until completion. A timeout before admission, persistent read failure or lack of capacity returns a fresh 401 challenge without charging the failure limiter. A loaded absence or revocation returns the same uncharged 401 immediately.
4. Verified boot has a 6.5-second response budget from request start, leaving headroom within r35b’s 8-second HTTP timeout. After admission, firmware and signed bootstrap lookups get only the remaining time. On timeout the handler logs a warning and returns 200 with `server_time`, WebSocket configuration and no offer. A late result is discarded, and firmware, store or eligibility work still queued at its cutoff never starts. The OTA v1 store gets the same cutoff minus a 0.1-second commit margin. It stops waiting for its lock at that point and rolls back if its final check finds the cutoff passed. Two writes can still finish after the response: a transaction that has already passed that check on slow storage, and the revocation of a signing key. Both hold the store lock, so a later admin action sees their result. The budget bounds waiting. Synchronous work on the event loop, such as writing log lines to stdout, is outside it and has the remaining 1.5 seconds before r35b gives up. The default executor, legacy pool and public OTA v1 queue cannot reject verified work. Separate workers record verified boot status in request order. Each device has at most one active write and one waiting update. A newer update replaces the waiting one. With OTA v1 enabled, the handler allocates the report order right after the proof and records every verified boot in the store. If that fails, times out or the pool is full, it logs a warning without the device ID, omits the offer and still returns the boot configuration.
5. Legacy requests in `off` or `grace`, including proof-less unkeyed robots in `grace`, use a separate bounded pool. Saturation there can return 503 with `Retry-After: 1` and `Cache-Control: no-store`.

Departures validates the IDs and verifies the proof or permitted legacy bearer before loading the allowlist off the event loop. It requires an allowlist entry and retains the scope and tool permission checks. There is no background eligibility refresh or eligibility expiration deadline.

### Follow-ups

- Deliberately open: writing log lines to stdout blocks the event loop, outside the boot budget. Setting `enqueue=True` on the stdout sink in `config/logger.py`, as the file sink does, would fix it, but it also changes logging on the voice turn path.
- Add replay-safe WebSocket recovery after server clock steps. The ±300-second wall-clock proof window can reject fresh proofs after a rollback.
- The synchronous scope check in `_route_message` remains on the turn path. Moving it off the event loop needs a separate snapshot design that preserves revocation checks.

## Rollout

Set `server.auth.device_auth.mode` to `"off"`, `grace`, or `enforce`. Omitting the `device_auth` block selects `"off"` and uses legacy authentication. YAML also accepts unquoted `off`, which parses as `false`. A present block with a missing or invalid mode selects `enforce` and logs one ERROR per server process. In `grace`, a keyed robot that advertises OTA support must prove possession. An invalid WebSocket or HTTP proof is refused. Requests without those proofs can use legacy authentication and generate a warning. A key marked `require: true` makes that device strict in `grace`. In `enforce`, OTA credential issuance, robot WebSocket sessions and departures require a provisioned key and proof. In `grace`, an unkeyed robot can still boot with its first proof-less OTA request before server import. An explicit OTA proof must verify. WebSocket and departures retain legacy authentication for unkeyed devices even if they already send proofs.

The OTA and vision GET status routes are public and expose service status and endpoint addresses. Firmware images contain no secrets because device credentials are provisioned separately into NVS. The OTA v1 device endpoints are proof-only.

### Legacy firmware downloads

With signed OTA v1 disabled, the server offers a legacy image only when both the reported and offered versions consist of dot-separated signed 32-bit integers (−2147483648 through 2147483647). Each segment accepts an optional single ASCII minus sign followed by one or more ASCII digits. Plus signs, whitespace and empty segments are invalid. The first differing integer must be higher in the offer. If the common prefix matches, the offer must have more segments (`2.6.0` beats `2.6`). A missing version or a suffix such as `2.6.0-r35b` leaves `firmware.url` empty.

In `grace` and `enforce`, the OTA POST includes a firmware update URL only after a successful device proof. The absolute `firmware.url` includes `exp` (Unix seconds) and `sig` (unpadded base64url HMAC-SHA256). The signing key is derived from `server.auth_key` with HMAC-SHA256 over `devauth-download`, and the signed message is `<filename>|<exp>`. Links expire after 15 minutes. `Ota::Upgrade` creates a fresh HTTP client and GETs the supplied URL without Device-Id or Client-Id headers, so the signature binds the filename and expiration. Anyone with the URL can use it until it expires. Treat its query string as a credential in proxy and firmware logs.

Firmware r35b logs the full signed firmware URL at INFO. This is acceptable because the URL expires after 15 minutes and authorizes only the signed filename.

The `/xiaozhi/ota/download/<filename>` endpoint returns the same 404 for unsigned, expired, malformed, or invalid links and for unavailable files. In `off`, the firmware URL and public download behavior follow the legacy path.

Deploy in `off`, switch to `grace`, provision the current robot, and check for successful proofs on OTA, WebSocket, and departures. Enable `require` for that device and verify it again. Switch to `enforce` when every allowed robot is provisioned. The household allowlist remains in use throughout.

Active modes require standalone configuration and POSIX key-file protections. In manager mode or on unsupported platforms such as native Windows, startup logs an ERROR and the Python server refuses robot access. The separate Java OTA issuer still produces legacy tokens. The Python server rejects those tokens in either active mode.

## Provisioning and lifecycle

- **Current robot.** From the server application directory, use `python -m core.device_keys add <id> --out <private-file>`. Use a protected serial provisioning script to read the file and send `devauth set <base64url-key>` over USB Serial/JTAG with local echo and session logging disabled. The firmware stores the decoded bytes in the NVS blob `devauth/key`. Compare the eight-character fingerprint from `devauth status` with `python -m core.device_keys list`, then remove the transfer file.
- **Manufacturing.** Generate a unique 32-byte secret per robot with the station’s OS random generator. Write it into `devauth/key` over the provisioning console or flash a per-device NVS partition image. Transfer its unpadded base64url encoding securely and feed it to `python -m core.device_keys import <id> --require` over stdin. Add the Wi-Fi MAC to the household allowlist. Keep keys out of terminal output and manufacturing logs and remove temporary files and images after verification.
- **Server storage.** The default is `data/device_keys.yaml`. Mount persistent storage at runtime on the Pi. If `server.auth.device_keys_file` overrides the path, pass `--file <path>` before the CLI subcommand. The CLI writes the store atomically with mode 0600. The server loads it before serving and checks for changes in a worker every two seconds by default. Requests use the latest validated snapshot. `server.auth.device_auth.require_store` defaults to `true` in `enforce` and `false` in `grace`. Set it to `true` in `grace` when the deployment depends on a mounted store for required devices. With this setting, a missing file at cold start blocks robot access until a valid store loads, just like an unreadable, malformed or insecure file. When the setting is `false`, a missing file at cold start is treated as an empty store. Later failures, including deletion, retain the last good keys and `require` flags. The server logs an ERROR once per failed modification time or once while metadata is unavailable. Use `python -m core.device_keys require <id> on` to enable strict authentication per device.
- **Rotate or revoke.** Provision a fresh key in NVS and import the replacement into the store. Import preserves an existing `require: true` setting. Verify the new fingerprint and reconnect the robot. To revoke access, remove the device from the household allowlist and run `python -m core.device_keys revoke <id>`. Removing the allowlist entry also prevents legacy access in `grace`. Close any existing WebSocket sessions for immediate revocation.

The web demo reserves `demo-*` identities. Those identities cannot be added to the robot key store. The one-hour vision JWT travels over the authenticated robot WebSocket. When the socket proves possession, the JWT records the fingerprint of the key that verified the proof. In `enforce` and for required devices in `grace`, vision requires that fingerprint to match the current key and checks the current allowlist on every request. This rejects JWTs from legacy sessions and from sessions established before a key rotation. Reconnect with the current device key to get a usable vision JWT. In `grace`, the process remembers revoked required IDs for vision until reprovisioning or restart. Always remove the allowlist entry as part of revocation. MQTT gateway authentication is outside this rollout and `mqtt_gateway` stays null in this deployment.

## Post-deploy probe

1. Use a dedicated test device ID in `households.yaml`. Assign it to an isolated guest or test household with no grants. Keep the existing legacy owner pinned. For example, merge these entries into the allowlist and use a locally administered MAC that is unused in your deployment.

   ```yaml
   households:
     probe-test: {}
   devices:
     "02:00:00:00:00:01":
       household: probe-test
   ```

2. From the server application directory inside the container, provision the test ID with `python -m core.device_keys add <id> --out /config/probe.key`, replacing `<id>` with the test ID. Allow the server's key-store poll to pick up the entry. The CLI writes the transfer file with mode 0600.

3. Run the probe inside the container. Use the actual HTTP and WebSocket listener ports and the configured robot path. The probe prints `ota challenge HTTP 401`, `ota retry HTTP 200`, and `ws ok` on success and exits with a nonzero status on failure.

   ```sh
   python tools/devauth_probe.py \
     --base http://127.0.0.1:8003 \
     --ws-url ws://127.0.0.1:8000/xiaozhi/v1/ \
     --device-id 02:00:00:00:00:01 --client-id deploy-probe \
     --key-file /config/probe.key
   ```

4. After the check, remove the test device's allowlist entry, run `python -m core.device_keys revoke <id>`, and delete `/config/probe.key`. Remove the test household if it has no other devices.

## Firmware test vector

The public test key is the bytes `00 01 … 1f`, encoded as `AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8`. Its fingerprint is `630dcd29`.

```text
xiaozhi-devauth-v1
ws
aa:bb:cc:dd:ee:ff
Robot-Client
1797854400
AAECAwQFBgcICQoLDA0ODw
```

Expected signature `kNTMtk2DHq8vNJ33vXMUavRf4iQmLnI8EVqrZccMX9E`.
