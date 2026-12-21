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

Key generation creates a mode-0600 private PEM and a public PEM. The header uses the public PEM filename stem as its key ID. The signer reads the version from the ESP app descriptor. Both the signer and server validate the ESP32-S3 segment layout, the `xiaozhi` application descriptor, the image checksum, and the appended SHA-256 digest. The server checks that the descriptor version matches the signed manifest. The version requires three decimal components, each in `0..65535`, with no leading zeroes. It writes `app.bin`, `manifest.txt`, `signature.b64u`, `release.json`, and `release.tar`. Verification accepts the directory or the tar.

## HTTP and consent

The public OTA listener on port 8003 serves these routes:

| Method | Path | Response |
| --- | --- | --- |
| GET | `/xiaozhi/ota/v1/check` | Schema 1 and the current assignment, or `assignment: null`. |
| GET | `/xiaozhi/ota/v1/images/{sha256}.bin` | Raw application bytes with exact length and `Cache-Control: no-store`. The device must hold the assignment or have lost it within the last 24 hours. The server checks the stored image digest before sending any bytes. Range requests receive 416. |
| POST | `/xiaozhi/ota/v1/report` | Validates schema 1 and returns `{"ok":true}`. Repeated event IDs for the same device receive the same acknowledgement and leave stored status unchanged. The panel displays the most recent 100 events per device. |
| GET | `/xiaozhi/ota/v1/bootstrap/{token}.bin` | Raw bytes for one armed legacy bootstrap. This route uses a bearer URL because the legacy downloader sends a plain GET. The server checks the stored image digest before sending any bytes. |

The check, image and report routes require a fresh, verified `Device-Auth` proof. Use the existing HTTP scope with the path, such as `http:/xiaozhi/ota/v1/check`. Supply `Device-Id` and `Client-Id`, and exclude the query from the signed path. Check responses contain a relative image URL, exact manifest text, detached signature, assignment ID, channel, and `offer_now` flag.

On the existing authenticated WebSocket, the robot opens a consent session with `ota/begin`. The server replies `busy` during playback or a story and when an install request no longer matches the assigned version. It classifies the first final ASR utterance using the fixed Hungarian phrase list and emits `yes`, `no`, or `unclear`. The robot has 20 seconds from `ota/begin` to begin listening. Its first manual `listen start` begins a 12-second reply window. Either timeout yields `unclear`. ASR stays out of normal conversation throughout the session and for three seconds after it ends. A button click is handled by the device. Consent speech stays out of normal chat, conversation history, and ASR reports.

With OTA enabled, `POST /xiaozhi/ota/` still supplies the usual connection settings and firmware status. Only a verified OTA device proof allows this POST to record OTA metadata or issue an armed bootstrap URL. The old `data/bin` selection is disabled and `GET /xiaozhi/ota/download/{filename}` returns 404. That route previously served only firmware `.bin` files.

## Admin workflow

Open the Mikrobi panel in Home Assistant and select **Frissítések**. OTA uses the existing private ingress and the same mutation header as other admin actions. The tab appears when OTA is enabled.

### Upload a release

1. Under **Kiadások**, choose `release.tar` in **Aláírt .tar csomag**.
2. Click **Csomag feltöltése**. The verified release appears in the list. Upload leaves all assignments as they were.

The panel takes a single uncompressed tar via multipart form upload. Each app image is limited to 4 MiB. The tar must contain `app.bin`, `manifest.txt`, and `signature.b64u`. It may also contain the matching `release.json` generated by the tool.

### Arm a legacy bootstrap for one robot

1. Upload the signed `2.6.36` bundle. Check that the intended robot has made a device-authenticated legacy OTA POST since OTA was enabled and appears under **Robotok** with board `ai-chatbot-t25s` and its legacy version, such as `2.6.0-r35b`.
2. In that robot's **Egyszeri átállás régi firmware-ről** section, choose `2.6.36` under **Átállási kiadás**, click **Élesítés**, and confirm the displayed robot ID and version.
3. On its next normal boot check over Wi-Fi, that robot receives the forced bootstrap URL. After the update, check for `2.6.36` under **Futó verzió**. **Hatástalanítás** revokes the URL. The arm expires after two hours and automatically disarms after the target version is reported or the server completes three downloads.

The server treats the bootstrap URL as a temporary credential and omits it from its access log and admin response. Keep it out of proxy logs and operator messages.

### Offer 2.6.37 to one robot

1. Upload the signed `2.6.37` bundle. Under **Robotok**, find the intended device by name and ID.
2. Select `ai-chatbot-t25s` under **Célhardver**, tick **Aláírt frissítések engedélyezése**, choose `2.6.37` under **Rögzített verzió**, and click **Mentés**.
3. Confirm **Kijelölt verzió** shows `2.6.37`, then click **Felajánlás most**. The server asks a connected robot to check immediately over its verified WebSocket. A disconnected robot gets the request at its next poll. The flag clears when the device reports that assignment as offered. The robot still applies its idle, local-time, once-per-day and consent gates. Reported status and progress appear under **Frissítési előzmények**.

To change a board's cohort instead, choose a release under **Csatornák** for **Stabil** or **Béta**, click **Kiadás kijelölése**, and confirm the list of affected device IDs. A device's pinned release takes precedence over its channel selection. Devices start with signed-update enrollment disabled.
