# Mikrobi OTA v1 server

Mikrobi's server distributes signed application images for `ai-chatbot-t25s`. It stores releases, controls assignments, records device-reported progress, and classifies spoken consent on the device's WebSocket. The robot controls when to offer an update, installation, and rollback.

## Configuration

Add the following to the server's local configuration when enabling OTA:

```yaml
ota:
  enabled: true
  public_keys_dir: data/ota-public-keys
  public_origin: https://mikrobi.istvan.io
```

The default is `enabled: false`. Use the server's existing device-auth configuration and household allowlist. Provision the device key and use `grace` or `enforce` mode for signed OTA. See [Device authentication](DEVICE_AUTH.md).

The keys directory holds one P-256 public PEM per signing key, named `<key_id>.pem`. The server verifies each upload against the matching public key. Keep the private signing PEM on the Mac. `public_origin` is the HTTPS origin used for legacy bootstrap URLs.

The server stores metadata in `firmware/ota.sqlite3` and immutable images in `firmware/images/<sha256>.bin` under `log.data_dir`, which defaults to `data`. The OTA state is shared by the public listener, WebSocket server, and private admin panel.

## Hooks outside OTA

The OTA store is created only with `ota.enabled: true`. Audio hooks are restricted to OTA consent or its three-second guard. Verified OTA sockets track playback before a consent request so the server can answer `busy` while sound drains.

| File under `main/xiaozhi-server/` | Purpose | Gate |
| --- | --- | --- |
| `app.py` | Share one OTA store across listeners. | `ota.enabled` |
| `config.yaml`, `requirements.txt` | Declare the disabled default and the signing library dependency. | The OTA store imports signing code when enabled. |
| `core/http_server.py` | Register v1 routes and omit bootstrap bearer URLs from access logs. | `ota.enabled` |
| `core/api/ota_handler.py` | Attach an eligible legacy bootstrap URL. | `ota.enabled` and a verified OTA device proof |
| `core/websocket_server.py` | Bind the store and device-proof status to a robot connection. | `ota.enabled` |
| `core/admin/server.py`, `core/admin/static/app.js` | Register and show the private OTA panel. | The shared OTA store is present. |
| `core/handle/textMessageType.py`, `core/handle/textMessageHandlerRegistry.py`, `core/handle/textMessageProcessor.py` | Dispatch OTA control messages. | The OTA handler requires an enabled store and a verified device for consent. |
| `core/connection.py` | Tag incoming consent PCM, deliver the OTA stop marker, and end consent during socket cleanup. | An OTA marker, session, or guard is present. Ordinary frames stay as bytes. |
| `core/handle/textHandler/listenMessageHandler.py` | Bind manual listen to consent and bypass normal text handling. | An OTA session, its guarded tail, or a late OTA recording is present. |
| `core/handle/receiveAudioHandle.py` | Drop frames tagged with a closed consent session and keep stale results away from chat. | A consent PCM tag, a session, or its guard. |
| `core/handle/reportHandle.py` | Suppress ASR reporting. | Consent or its three-second guard. |
| `core/handle/sendAudioHandle.py`, `core/handle/helloHandle.py`, `core/handle/abortHandle.py` | Track regular and cached playback through drain or abort. | A verified OTA connection. The playback flag is consulted by the OTA begin handler. |
| `core/providers/asr/base.py` | Carry the OTA turn and classify its transcript before chat. | Consent, its guarded tail, or a session opened while recognition was awaiting a result. |
| `core/providers/asr/azure_stream.py` | Latch the first completed OTA recognition and use the consent deadline. | The streaming turn belongs to consent. Regular streaming uses its configured finalization wait. |
| `core/providers/asr/azure.py` | Use raw Azure recognition for consent and drop stale results. | Consent recognition or its guard. |
| `core/providers/asr/openai.py` | Use the bounded worker path and clean up its temporary normalized audio. | Consent recognition. Regular recognition uses the original request path. |
| `core/providers/asr/aliyun_stream.py`, `core/providers/asr/aliyunbl_stream.py`, `core/providers/asr/doubao_stream.py`, `core/providers/asr/xunfei_stream.py` | Bind consent callbacks to their session and discard stale results. | A consent turn or the guard. On verified OTA sockets, a turn snapshot also detects consent opening during provider connection setup. |

## Release tool

On the Mac, run the standalone tool with Python 3 and `cryptography`:

```sh
python3 ota_release_tool/release.py keygen --key-id release-1 --out /path/outside/repository
python3 ota_release_tool/release.py pubkey-header --pub /path/outside/repository/release-1.pem --out ota_trust_keys.h
python3 ota_release_tool/release.py sign --key /path/outside/repository/release-1.private.pem \
  --key-id release-1 --board ai-chatbot-t25s --image xiaozhi.bin --out releases/2.6.37
python3 ota_release_tool/release.py verify releases/2.6.37/release.tar --pub /path/outside/repository/release-1.pem
python3 ota_release_tool/release.py selftest
```

Key generation creates a mode-0600 private PEM and a public PEM. The header uses the public PEM filename stem as its key ID. The signer reads the version from the ESP app descriptor. Both the signer and server validate the ESP32-S3 segment layout, the `xiaozhi` application descriptor, the image checksum, and the appended SHA-256 digest. They require exactly one `MIKROBI-BOARD-ID/1=` marker in mapped DROM, followed by the manifest board ID and a NUL. The firmware derives the marker from its board-target Kconfig. The server checks that the descriptor version matches the signed manifest. The version requires three decimal components, each in `0..65535`, with no leading zeroes. The tool writes `app.bin`, `manifest.txt`, `signature.b64u`, `release.json`, and `release.tar`. Verification accepts the directory or the tar.

## HTTP and consent

The public OTA listener on port 8003 serves these routes:

| Method | Path | Response |
| --- | --- | --- |
| GET | `/xiaozhi/ota/v1/check` | Schema 1 and the current assignment, or `assignment: null`. |
| GET | `/xiaozhi/ota/v1/images/{sha256}.bin` | Raw application bytes with exact length and `Cache-Control: no-store`. The device must hold the assignment or have lost it within the last 24 hours. The server verifies the stored image digest before sending headers, then streams from the verified descriptor. Range requests receive 416. |
| POST | `/xiaozhi/ota/v1/report` | Validates schema 1 and returns `{"ok":true}`. Repeated event IDs for the same device receive the same acknowledgement and leave stored status unchanged. Deduplication retains up to 500 IDs per device for up to 30 days. The panel displays the most recent 100 events per device. |
| GET | `/xiaozhi/ota/v1/bootstrap/{token}.bin` | Raw bytes for one armed legacy bootstrap. This route uses a bearer URL because the legacy downloader sends a plain GET. The server verifies the stored image digest before sending headers, then streams from the verified descriptor. |

The check, image and report routes check the path and required headers, then verify a fresh `Device-Auth` proof against the in-memory key snapshot. Proof verification precedes rate limiting. Source IP and failure limits apply only to unverified traffic. Only verified proofs reach the dedicated two-worker pool for the live allowlist and store. A full worker queue returns `503` with `Retry-After` immediately. Use the existing HTTP scope with the path, such as `http:/xiaozhi/ota/v1/check`. Supply `Device-Id` and `Client-Id`, and exclude the query from the signed path. Check responses contain a relative image URL, exact manifest text, detached signature, assignment ID, channel, and `offer_now` flag.

Image and bootstrap downloads share two transfer slots. If both slots are occupied, an eligible download receives `503` with `Retry-After`. The bootstrap route checks the 43-character base64url token and limits each source to ten requests per minute and one concurrent lookup or download. It rejects unknown or expired token hashes using an in-memory index of committed arms. A dedicated worker validates the bearer against its arm, device and expiry before the handler acquires a transfer slot. The worker has no waiting queue and returns `503` with `Retry-After` when busy. Source addresses use the server's trusted proxy settings.

The server checks release signatures against the current public PEM. When the server detects a missing or changed key file, it records revocation by key ID, invalidates bootstrap URLs for all its releases, and aborts their active transfers. If the trust directory goes missing, is replaced, or shows a rename through its filesystem metadata, the server revokes all registered signing keys. After restoring the public PEM, use **Kulcs újbóli engedélyezése** under **Visszavont aláírókulcsok** (`PUT /api/ota/keys/{key_id}/reenable`). Every release still requires a valid signature under the approved file. Restoring a PEM alone leaves the key revoked, and approving it leaves old bootstrap URLs invalid.

An admin can independently revoke one release with **Kiadás visszavonása** (`PUT /api/ota/releases/{sha}/revoke`). Use **Újraellenőrzés és engedélyezés** to verify the stored image and re-enable that release. This release action also checks the structured marker for previously uploaded images. The 2.6.36 bootstrap must come from a build containing that marker. A download stops if its arm or assignment changes while it streams. A new request for a previous signed assignment can still use the 24-hour grace period.

The current firmware queues schema 1 event reports without a boot ID or sequence number. Only a verified boot `POST /xiaozhi/ota/` or an authenticated `GET /xiaozhi/ota/v1/check` with a `Device-Version` header can update running status. The server numbers observations as they arrive so an earlier request that completes later cannot overwrite a newer verified observation. Each accepted observation recomputes the device's pinned or confirmed channel assignment. A check without `Device-Version` can offer an assignment only with a verified boot POST from the last five minutes and no subsequent change to the running version. Reports can revoke a bootstrap URL, including authenticated reports rejected because their content type or size prevents the server from reading the running version. Reports leave the authoritative running version unchanged.

On the existing authenticated WebSocket, the robot opens a consent session with `ota/begin`. The server replies `busy` during playback or a story and when an install request no longer matches the assigned version. It classifies the first final ASR utterance using the fixed Hungarian phrase list and emits `yes`, `no`, or `unclear`. The robot has 20 seconds from `ota/begin` to begin listening. Its first manual `listen start` begins a 12-second reply window. Either timeout yields `unclear`. ASR stays out of normal conversation throughout the session. The post-session guard lasts at most three seconds and ends sooner when the device reports a configured wake word or starts listening with a new session ID. A manual start on the same session stays quarantined. Frames retain the consent session they entered with, so queued consent PCM and late recognition are discarded even after normal listening resumes. A button click is handled by the device. Consent speech stays out of normal chat, conversation history, and ASR reports.

With OTA enabled, `POST /xiaozhi/ota/` still supplies the usual connection settings and firmware status. Only a verified OTA device proof allows this POST to record OTA metadata or issue an armed bootstrap URL. The old `data/bin` selection is disabled and `GET /xiaozhi/ota/download/{filename}` returns 404. That route previously served only firmware `.bin` files.

## Admin workflow

Open the Mikrobi panel in Home Assistant and select **Frissítések**. OTA uses the existing private ingress and the same mutation header as other admin actions. The tab appears when OTA is enabled.

### Upload a release

1. Under **Kiadások**, choose `release.tar` in **Aláírt .tar csomag**.
2. Click **Csomag feltöltése**. The verified release appears in the list. Upload leaves all assignments as they were.

The panel takes a single uncompressed tar via multipart form upload. Each app image is limited to 4 MiB. The tar must contain `app.bin`, `manifest.txt`, and `signature.b64u`. It may also contain the matching `release.json` generated by the tool.

Before uploading a rebuilt image with the same version, revoke the withdrawn release and complete the same-version replacement migration. The current store retains the original version record after revocation and returns `409` if it receives different bytes for that version.

### Arm a legacy bootstrap for one robot

The firmware accepts exactly the version from `core/ota/store.py`'s `BOOTSTRAP_VERSION` constant for its unsigned first trial. The admin API exposes that value as `bootstrap_version` and the panel uses it for the release picker.

1. Upload the signed `2.6.36` bundle. Check that the intended robot has made a device-authenticated legacy OTA POST since OTA was enabled and appears under **Robotok** with board `ai-chatbot-t25s` and its legacy version, such as `2.6.0-r35b`.
2. In that robot's **Egyszeri átállás régi firmware-ről** section, choose `2.6.36` under **Átállási kiadás**, click **Élesítés**, and confirm the displayed robot ID and version.
3. On its next normal boot check over Wi-Fi, that robot receives the forced bootstrap URL. After the update, check for `2.6.36` under **Futó verzió**. **Hatástalanítás** revokes the URL. The arm expires after two hours or three completed downloads. It also disarms when an authenticated status probe or report supplies a missing, invalid or different running version from the source captured at arming. Only an observed `2.6.0-r…` legacy label or a strict running version older than the target can receive a forced URL.

The bootstrap URL is a bearer credential for one device's arm. The server omits it from its access log and admin response, but r35b prints the full URL on its USB serial console. Treat USB serial logs from the bootstrap as sensitive until the arm expires after two hours or is disarmed earlier, including automatic disarm after three completed downloads or a running-version change. Keep the URL out of shared captures, proxy logs, and operator messages.

### Offer 2.6.37 to one robot

1. Upload the signed `2.6.37` bundle. Under **Robotok**, find the intended device by name and ID.
2. Select `ai-chatbot-t25s` under **Célhardver**, tick **Aláírt frissítések engedélyezése**, choose `2.6.37` under **Rögzített verzió**, and click **Mentés**.
3. Confirm **Kijelölt verzió** shows `2.6.37`, then click **Felajánlás most**. The server asks a connected robot to check immediately over its verified WebSocket. A disconnected robot gets the request at its next poll. The flag clears when the device reports that assignment as offered. The robot still applies its idle, local-time, once-per-day and consent gates. Reported status and progress appear under **Frissítési előzmények**.

To change a board's cohort instead, choose a release under **Csatornák** for **Stabil** or **Béta**, click **Kiadás kijelölése**, and confirm the list of affected device IDs. A device's pinned release takes precedence over its channel selection. Devices start with signed-update enrollment disabled. An assignment requires a verified observation with a strict running version, and the release must be newer. When moving a database from the earlier OTA schema, the server clears running values of unknown provenance and older bootstrap arms. Wait for a verified boot POST before assigning a release or arming bootstrap again. **Korábbi vagy azonos verzió felajánlása ehhez a kiadáshoz** allows an admin to override this check for the selected release on one device. The device still applies its own upgrade policy.
