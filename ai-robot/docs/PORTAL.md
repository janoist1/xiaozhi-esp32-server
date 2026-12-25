# Mikrobi family portal

The portal is off by default. Configure a robot in the server allowlist and check its assignment in the private admin panel. In `data/.config.yaml`, set the public HTTPS origin of the HTTP listener, then restart the server.

```yaml
portal:
  enabled: true
  public_base_url: https://robot.example.org
  trusted_proxies: [127.0.0.1]   # where the tunnel or reverse proxy connects from; IP addresses or networks
  parent_pin: false              # true: the sign-in also asks for the family's PIN
```

Omit the URL to use `board.public_base_url`. Use an origin without a path. Forward `/portal` and `/portal/*` to the public listener (normally port 8003), preserving the Origin header. Keep admin port 8099 private. Disable proxy caching and request logging for portal and [board](BOARD.md) traffic. Never record cookies, login links, QR codes or request bodies.

## Signing in

Parents type the robot's family code and a one-time number on `/portal/login`. The code stands in the private panel under **Portál**. The robot says the number when somebody at home
says "Szülői belépés". Design, limits and what is left open: [PORTAL_SIGNIN.md](PORTAL_SIGNIN.md).

- `trusted_proxies` is required for it. Only these peers may name the visitor's address in `CF-Connecting-IP`. Without it the page has no form, the robot says no number, and only the
  owner's one-time link works. List nothing that visitors can reach directly.
- The robot must have proved its device key on the connection ([DEVICE_AUTH.md](DEVICE_AUTH.md)), and the voice must be `azure` or `multi`.
- With `parent_pin: true`, set the PIN of each robot in the private panel. Until then nobody can sign in with a number.
- A session ends after 2 hours without use and after 24 hours at the latest, at most five per robot. Deleting, changing memories or a child's profile, and the board link need a number
  that is not older than 10 minutes. "Léptess ki mindenkit!" at the robot, or **Kijelentkezés mindenhol** on either site, ends all sessions, unused links and the live number.

The owner's one-time link or QR code in the private panel still works for 10 minutes, with the same session. Share it only with the household. Removing or reassigning the robot ends access.
Rotate a shared board link separately on **Tábla**.

## The first page

**Kezdőlap** (`core/portal/activity.py`) answers three questions: how much, with what, and what came of it.

- **Time together** is an estimate from the saved turns: up to the next turn of the same talk, but at most the answer read aloud and 45 seconds more. Long silent thinking (chess) counts only in part.
- **With what** goes by the children's mode of the turn, then by the tool it used. The rest is "Beszélgetés". Talks saved before 2026-12-22 carry no mode.
- **What came of it** is plain counts: questions about the world, tales, riddles and right answers, practised topics, games, drawings. It claims nothing about what a child has learnt.
- **Ideas to try** are what the family never did, then what it did the least this week.
- A deleted conversation leaves the numbers, too. The numbers of a day are kept in memory until its file changes.
- Children are named only when voice recognition told them apart.

The portal uses existing history, memories and learning stores. **Emlékek** shows how the memories fade ([MEMORIES.md](MEMORIES.md)). Turn totals reflect saved conversations, excluding wake events. Speech time comes from usage counters. Spoken character counts are left out until the metrics carry the household. A dash means no data.

Protect `data/admin/portal.json`. It holds the family codes, hashes of tokens and PINs, and assignment metadata. If damaged, access stops. Stop the server, remove the damaged file and restart: every robot gets a new family code. Do not restore an older file, its sessions could be valid again. A file of the version before is read as "nobody is signed in".

## Open items of the merge review (2026-12-21), closed

- 30-day bearer sessions with all rights: now 24 hours, 2 hours without use, and a fresh approval for deletions and other sensitive actions.
- `GET board` and `GET board/qr` could mint a board token: `GET` changes nothing now, `POST board/create` makes the link.
- Spoken character totals could include an earlier household: left out.

Going live still needs the owner's own yes.

## Local demo

With server dependencies installed, run `cd main/xiaozhi-server && python3 tools/portal_demo.py --port 8014` from the repository root. The script prints a single-use login URL, the family code and a number (a new one as soon as the last is used or over), and listens only on 127.0.0.1. It uses a separate HTTP cookie and fictional data in a temporary directory. Stop with Ctrl+C and restart for a fresh demo.
