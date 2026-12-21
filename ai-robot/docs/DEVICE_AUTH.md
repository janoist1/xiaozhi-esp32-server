# Robot device authentication

A robot’s Wi-Fi MAC is public. The household allowlist controls which identities may connect, and device authentication proves that the caller holds the 32-byte key assigned to that identity. This protects OTA token issuance and access to household data, robot tools, and Home Assistant over WebSocket.

## Protocol

The firmware sends `Device-Auth: v1 ts=<seconds> nonce=<nonce> sig=<signature>`. The signature is unpadded base64url of HMAC-SHA256 with the device key. The UTF-8 input is six lines with no final newline. The lines are `xiaozhi-devauth-v1`, the scope, the lowercase colon-separated Device-Id, the exact Client-Id header value, the decimal Unix timestamp, and the nonce.

- A provisioned robot sends `Device-Auth-Version: 1` on each OTA POST. The server treats the robot as capable if any instance of that header has the value `1`. On a 401 with `device_auth.challenge`, the robot retries once with scope `ota`, the challenge as the nonce, and the timestamp from the challenge. The server binds the challenge to both IDs. It accepts it once, for up to 120 seconds, with a five-second future tolerance. Success returns the usual OTA response, including server time, firmware information, and WebSocket configuration.
- The robot sets its clock from the OTA response and generates 16 random bytes for each WebSocket or departures proof. The nonce is unpadded base64url. Use scope `ws` or `http:/xiaozhi/departures/line` with the query excluded. The server accepts timestamps within 300 seconds and tracks used nonces per device across both endpoints for at least 600 wall-clock seconds after use. Both bounded replay caches retain used entries through the last wall-clock second in which the proof is valid. If the clock moves back after entries have expired, the server also rejects timestamps at or before the latest proof timestamp it has discarded from that cache.
- Ten failed proofs within 300 seconds block that client IP (and that device from that IP) for 300 seconds. There is no device-wide block, because the MAC is public and anyone could otherwise lock the robot out. At capacity, new failures evict the oldest entries. OTA and departures return 429 with `Retry-After`. The initial OTA challenge request does not count as a failure. In active modes, refused robot IDs receive the same 401 as a failed proof. OTA issues a dummy challenge for an ineligible ID that cannot grant access, even if the device is later provisioned.

The socket peer determines the rate-limit bucket unless it belongs to a configured trusted proxy IP or CIDR and supplies exactly one valid `CF-Connecting-IP`. Robot listeners use `server.auth.device_auth.trusted_proxies`, falling back to `demo.trusted_proxies` when configured, then to `["127.0.0.1", "::1"]` for same-container cloudflared. **The proxy must overwrite any client-supplied header.** Trust only immediate peers you control on both listeners. Set the robot list to `[]` if direct clients can use those addresses or the proxy cannot guarantee replacement.

### Single-process deployment limits

The Pi accepts two constraints. Replay caches live in memory in one process. A restart clears them, and another replica would have independent caches. A captured WebSocket or departures proof can then be replayed while its timestamp is within ±300 seconds (up to 600 seconds from earliest to latest acceptance). An OTA challenge can also be reused within its lifetime if the server key persists. Multiple replicas need a shared, durable store that atomically consumes challenges and nonces through the full acceptance window.

The `ws` signature does not bind the upgrade path or query, including the `from=mqtt_gateway` framing selector. The Pi uses only `/xiaozhi/v1/` for robots. Before adding replicas or routes, restrict robot upgrades and framing at every ingress. Supporting multiple routes or framing options securely would require an updated server and firmware proof that signs the method, path and relevant query parameters.

## Rollout

Set `server.auth.device_auth.mode` to `"off"`, `grace`, or `enforce`. Omitting the `device_auth` block selects `"off"` and uses legacy authentication. YAML also accepts unquoted `off`, which parses as `false`. A present block with a missing or invalid mode selects `enforce` and logs one ERROR per server process. In `grace`, a keyed robot that advertises OTA support must prove possession. An invalid WebSocket or HTTP proof is refused. Requests without those proofs can use legacy authentication and generate a warning. A key marked `require: true` makes that device strict in `grace`. In `enforce`, all robot requests require a key and proof. In `grace`, a device without a server key stays on the legacy path even if it already sends proofs, so the robot may be provisioned before the server import.

Deploy in `off`, switch to `grace`, provision the current robot, and check for successful proofs on OTA, WebSocket, and departures. Enable `require` for that device and verify it again. Switch to `enforce` when every allowed robot is provisioned. The household allowlist remains in use throughout.

Active modes require standalone configuration and POSIX key-file protections. In manager mode or on unsupported platforms such as native Windows, startup logs an ERROR and the Python server refuses robot access. The separate Java OTA issuer still produces legacy tokens. The Python server rejects those tokens in either active mode.

## Provisioning and lifecycle

- **Current robot.** From the server application directory, use `python -m core.device_keys add <id> --out <private-file>`. Use a protected serial provisioning script to read the file and send `devauth set <base64url-key>` over USB Serial/JTAG with local echo and session logging disabled. The firmware stores the decoded bytes in the NVS blob `devauth/key`. Compare the eight-character fingerprint from `devauth status` with `python -m core.device_keys list`, then remove the transfer file.
- **Manufacturing.** Generate a unique 32-byte secret per robot with the station’s OS random generator. Write it into `devauth/key` over the provisioning console or flash a per-device NVS partition image. Transfer its unpadded base64url encoding securely and feed it to `python -m core.device_keys import <id> --require` over stdin. Add the Wi-Fi MAC to the household allowlist. Keep keys out of terminal output and manufacturing logs and remove temporary files and images after verification.
- **Server storage.** The default is `data/device_keys.yaml`. Mount persistent storage at runtime on the Pi. If `server.auth.device_keys_file` overrides the path, pass `--file <path>` before the CLI subcommand. The CLI writes the store atomically with mode 0600. The server loads it before serving and checks for changes in a worker every two seconds. Requests use the latest validated snapshot. A missing file at cold start means an empty store, allowing legacy access in `grace`. An unreadable, malformed or insecure file blocks all robots until the first good load. Later failures, including deletion, retain the last good keys and `require` flags. The server logs an ERROR once per failed modification time or once while metadata is unavailable. Use `python -m core.device_keys require <id> on` to enable strict authentication per device.
- **Rotate or revoke.** Provision a fresh key in NVS and import the replacement into the store. Import preserves an existing `require: true` setting. Verify the new fingerprint and reconnect the robot. To revoke access, remove the device from the household allowlist and run `python -m core.device_keys revoke <id>`. Removing the allowlist entry also prevents legacy access in `grace`. Close any existing WebSocket sessions for immediate revocation.

The web demo has its own WebSocket route and reserves `demo-*` identities. Those identities cannot be added to the robot key store. The one-hour vision JWT travels over the authenticated robot WebSocket. In `enforce` and for required devices in `grace`, vision ignores the test-client exemption and checks the JWT device against both the current allowlist and key snapshot on every request. In `grace`, the process remembers revoked required IDs for vision until reprovisioning or restart. Always remove the allowlist entry as part of revocation. MQTT gateway authentication is outside this rollout and `mqtt_gateway` stays null in this deployment.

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
