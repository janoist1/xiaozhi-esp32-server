# Parents sign in with the robot's code and the robot's approval

Design, 2026-12-23, second version after the security review. The portal is off, and going live needs the owner's own yes.

**Goal.** A parent opens the family portal without registering. They need two things: the robot's family code (which robot) and a one-time number that
the robot says at home when somebody there asks for it (the approval).

## Flow
1. At home the parent says "Szülői belépés". The server recognises clear wordings; for others the model has a tool without parameters that does the same.
2. The robot says: "Mondom a belépő számot! 47, 83, 12, 65, 90. Három percig jó. Csak a családi oldalra írd be, és senkinek ne mondd el!" The number is in the text
   on its screen, too.
3. On `/portal/login` the parent types the family code and the number. `POST signin {code, number}` checks both in one step, uses the number up and
   sets the session cookie: random 256 bits, `__Host-`, `Secure`, `HttpOnly`, `SameSite=Strict`.
4. If the robot is connected and not busy it says: "Valaki belépett a családi oldalra. Ha nem ti voltatok, mondd: Léptess ki mindenkit!" If it sleeps,
   it says so in the next conversation after a short silence, also after a restart (stored with the robot, so the end of the session does not hide it). It is never woken
   for this. If it is cut off, it says it once more, then in the next conversation.

**Why not the other way round** (the page shows a number, the parent says it): then strangers who know the code can fill the waiting places or cause
wrong tries and lock the family out, a misheard number can approve another browser, and the spoken number passes the recognition logs, the phrase
learning, the voice archive and the history. Here nothing on the web creates any state at the robot, and no number has to be recognised. (A parent who repeats it aloud
puts it into the history as any sentence; it is used or expired soon.)

## Family code
- 8 random characters out of 32 (no 0, O, 1, I), shown as `K7M2-QX9R`; from `secrets`, no relation to MAC or serial. Case, spaces and dashes do not matter.
- One per robot assignment, made when the portal is on and the owner first opens it in the private admin, where it can be replaced. Another household gets a
  new one. Replacing it ends the live number, not the sessions.
- An identifier, not a secret; still never logged, and the robot does not say it.

## The number
- 4 digits, spoken as two pairs from 10 to 99 (8,100; the owner's choice of 2026-12-25, before it was 10 digits). Five wrong numbers with the right family code, or from a session of the robot, end the live number: a chance of 1 in 1,620 for somebody who knows the code, while the family asks for one. Whoever knows the code can also end numbers this way; then the owner replaces the code. The page keeps the family code in the browser (`localStorage`) after a sign-in. In memory only, bound to the robot's present assignment. One live number per robot, valid
  for 3 minutes, used once. Straight after it "Mondd még egyszer!", and within that time a new request or "Mondd még egyszer a belépő számot!", repeat the same number, with the time that is left ("Egy percig jó.").
- At most 10 new numbers an hour per robot. Then the robot says plainly when to try again; the owner can lift this in the private admin.
- Only on a connection that proved the robot's device key, by a flag of its own taken from the key fingerprint (`ota_verified` also needs the OTA store).
  Never in the public demo.
- It never reaches the model, the dialogue, the history, the memories, the turn record, a log, the phrase cache or a barge-in recording on disk: there the sentence
  stands without the digits, or nothing. Azure's speech service gets it, as every sentence, and the robot's screen shows it.
- The speech is a turn of its own, marked private by its `sentence_id` before anything is queued, because the voice code cuts sentences into segments. The model's tool
  returns a fixed text without digits, and the server speaks after that turn. Only with a voice whose code keeps private speech out of its logs (`private_speech`: azure and multi);
  with another voice there is no number and no tool.
- Not while an update question or another question of the server is open.

## Checking a sign-in
- **Cheap first:** limiter, then code and number, all in memory. Only a match takes a worker, the lock and the file. A flood of wrong tries must not use up the portal's 8 workers. When these are all busy, everybody gets 503 before
  the number is looked at.
- Every failure gets the same answer: "A kód vagy a szám nem jó, vagy a szám már lejárt. Kérj újat Mikrobitól!" Nothing tells whether
  the code exists, the robot is online or a number is live.
- A wrong try without the right family code never ends the live number and never blocks the robot; else a stranger could lock the family out. Five wrong numbers with the code end it. Wrong tries with an existing code are counted in memory, and the
  private admin says "Valaki próbálgatja a kódot, cseréld le!" from 50 in an hour.
- 10 tries in 10 minutes per source (IPv4 address, IPv6 /64), and 60 per IPv6 /48 (checked first). When the table (4096) is full the oldest entry goes. No limit for all visitors
  together; that belongs to Cloudflare.
- **Guessing, worst case:** the attacker knows the code and tries while the family asks for ten numbers in an hour. Five tries per number, so 50 tries among 8,100: about 1 in 160 for that hour,
  and the family notices, because its numbers stop working. The robot also says when somebody has signed in. Without the code there is nothing to try.
- The source is the Cloudflare address, and only when the peer is a trusted proxy. `portal.trusted_proxies` is required: without it the sign-in stays off, because
  all visitors would share one source. The owner's one-time link gets the same limit per source instead of 10 a minute for everybody.
- Two locks: one for the file (workers only) and a short one for the memory, never held during file work or scrypt. The live number itself is the generation of an assignment, and a
  robot whose sign-out is not written yet is marked as closed. "Léptess ki mindenkit!", a new household and a removed robot
  drop the number, and the sign-in checks it again before it writes the session. The memory comes first: if the file cannot be written, no session is valid until it can, and the robot
  says "kész" only after that. If the server restarts before that, the old sessions of the file are valid again; the robot has said that it did not work.

## Sessions
- End after 2 hours without use (written at most once a minute) and after 24 hours at the latest (30 days before). At most 5 per robot; the oldest gives way.
- Stored: hash of the key, assignment, coarse name ("Telefon, Chrome"), start, last use, last approval. No address, no User-Agent. The old format is not carried over:
  a file with it is read as "nobody is signed in".
- The portal shows the robot's name first, lists the sessions, and ends one or all.
- "Léptess ki mindenkit!" ends all sessions, the live number and unused one-time links at once. Same proof of the device key; anybody at home may say it.
- The owner's one-time link stays, with the same short session and a fresh approval at the start.

**Fresh approval.** These need an approval not older than 10 minutes: deleting history, memories, children or progress; changing memories or a child's profile;
showing, making or replacing the board link and its QR code (the link outlives the session). Otherwise the answer is 403 `approval`; the page asks for a number,
the parent says "Szülői belépés" again and types it. `POST approve {number}` marks only this session, takes only a number of the session's own robot, has the same limits as a sign-in,
and the robot says "Valaki engedélyt kapott a családi oldalon." Signing out never needs it.

## Parent PIN (built, off: `portal.parent_pin: false`; the owner decides before go-live)
- Closes the gap that an older child, or a child talked into it on the telephone, passes the number on. 6 to 12 digits, scrypt with its own salt.
- Set, changed and cleared only in the private admin. So nobody who signs in first can lock the others out. Turning it on or changing it ends all sessions.
- When on, the page always shows a third field, also in `approve`. A wrong PIN gets the same answer as every failure. Three wrong PINs with a right number end that number:
  the try is counted under the lock first, scrypt runs outside it and only after code and number match, then number, generation and tries are checked again.
- On, but not set for this robot: nobody can sign in, and the private admin says why.

## The three open portal items
Sessions and fresh approval as above. `GET` changes nothing any more: `board` and `board/qr` only read, `POST board/create` makes a link. Spoken character totals are left out until
they carry the household.

## What is left
| Case | Result |
|---|---|
| A stranger knows the code | Useless without a number that somebody at home asks for |
| A stranger rings and has a child ask for the number and read it out | Works without a PIN if they know the code, too. The robot's sentence warns; the session ends within 24 hours |
| A false page collects the code and the number | Works, as with every code that is typed. The address stands on the owner's paper |
| A child signs in | Possible without a PIN if they know the code: the owner's decision |
| Somebody hears the number through the wall | Needs the code, and must be faster than the parent |

## Not part of this
Accounts, e-mail, passkeys, parents with different rights, a QR code on the robot, firmware changes, the address on mikrobi.istvan.io (`/szulo`, leading to `/portal/login` on
the portal's own origin; needs a change of the site or the tunnel and the owner's yes).

## Interface
All under `/portal/api/`, JSON, with the present Origin, `X-Mikrobi-Portal: 1` and body checks. Errors: `{"error": "<Hungarian sentence>"}`.

| Request | Answer |
|---|---|
| `GET signin` | `{"enabled": true, "pin": false}`: whether the page shows the form and the PIN field. The same for everybody |
| `POST signin {code, number, pin?}` | 200 `{"ok": true}` and the cookie; 401 the one sentence for every failure, never with a reason; 429 with `Retry-After` (seconds); 503 when busy |
| `POST approve {number, pin?}` | 200 `{"ok": true, "approved_until": <unix seconds>}`; 401 with `"reason": "number"` for a wrong number or PIN, without a reason when the session has ended; 429 with `Retry-After` |
| any protected action | 403 `{"error": ..., "reason": "approval"}` without a fresh approval |
| every request after the sign-in | Header `X-Mikrobi-Session`, the public id of the session the page was opened with. The page learns it from its first `GET overview`, the only request that may leave it out. When it is missing or the browser has another session by then (a sign-in in another tab, perhaps to another family) the answer is 409, nothing changes (a number for `approve` stays usable), and the page starts again. The page also drops answers that arrive after such a change. Unsaved text stays visible, with the name of its robot |
| `GET sessions` | `{"sessions": [{"id", "name", "started", "last_used", "current"}], "approved_until"}`; `id` is a random public id. `started`, `last_used` and `approved_until` are unix seconds, `approved_until` is null without a fresh approval |
| `DELETE sessions {id}` | ends one; `POST logout-all` ends all, as today |
| `GET board`, `GET board/qr` | read only, need an approval; `{"url": null}` when there is no link |
| `POST board/create`, `POST board/rotate` | need an approval; 404 "Ezen a szerveren nincs beállítva a tábla címe." without a board address |

Private admin (`/api/portal/...`, the selected robot): `GET status` `{"code", "sessions", "pin_required", "pin_set", "numbers_blocked_until", "guessing", "signin_ready"}`;
`POST code` (replace), `POST unblock`, `POST pin {"pin": "123456" | null}`; `POST link` and `POST logout-all` as today. `sessions` is a count, `numbers_blocked_until` is unix seconds or null.
`signin_ready` is false without `portal.trusted_proxies`; a missing PIN is seen from `pin_required` and `pin_set`.
