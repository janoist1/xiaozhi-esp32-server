# Mikrobi family portal

The portal is off by default. Configure a robot in the server allowlist and check its assignment in the private admin panel. In `data/.config.yaml`, set the public HTTPS origin of the HTTP listener, then restart the server.

```yaml
portal:
  enabled: true
  public_base_url: https://robot.example.org
```

Omit the URL to use `board.public_base_url`. Use an origin without a path. Forward `/portal` and `/portal/*` to the public listener (normally port 8003), preserving the Origin header. Keep admin port 8099 private. Disable proxy caching and request logging for portal and [board](BOARD.md) traffic. Never record cookies, login links, QR codes or request bodies.

In the private panel, select the robot and open **Portál**. Share the one-time link or QR code only with the household. It expires in 10 minutes. Anyone who signs in can read and change the family's data. Sessions last 30 days. The eleventh session replaces the oldest for that assignment. **Kijelentkezés mindenhol** on either site revokes all its sessions and unused links. Removing or reassigning the robot invalidates access. Rotate a shared board link separately on **Tábla**.

The portal uses existing history, memories and learning stores. Turn totals reflect saved conversations, excluding wake events. Speech time and AI calls come from usage counters. Spoken character counts require per-device TTS metrics, which are unavailable to isolated robots. A dash means no data.

Protect `data/admin/portal.json`. It holds token digests and assignment metadata. If damaged, access stops. Stop the server, remove the damaged file, restart and issue fresh links. Do not restore an older session file.

## Before enabling it for anyone

Open items from the merge review (2026-12-21). The portal stays off until they are settled:

- One link gives a 30-day bearer session with full read, edit and delete rights. Use shorter sessions and separate rights for
  sensitive reads and deletion.
- `GET /portal/api/board` and `/board/qr` can mint a board token without the Origin and header checks. Move minting to a guarded
  POST and keep GET read-only.
- The owner robot's spoken character totals are keyed by device only. After a reassignment they include the earlier household.
  Omit them until the metrics carry the household.

## Local demo

With server dependencies installed, run `cd main/xiaozhi-server && python3 tools/portal_demo.py --port 8014` from the repository root. The script prints a single-use login URL and listens only on 127.0.0.1. It uses a separate HTTP cookie and fictional data in a temporary directory. Stop with Ctrl+C and restart for a fresh demo.
