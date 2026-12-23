# Parents sign in with the robot's code and the robot's approval

Design, 2026-12-23, second version after the security review. The portal is off, and going live needs the owner's own yes.

**Goal.** A parent opens the family portal without registering. They need two things: the robot's family code (which robot) and a one-time number that
the robot says at home when somebody there asks for it (the approval).

## Flow
1. At home the parent says "Szülői belépés". The server recognises clear wordings; for others the model has a tool without parameters that does the same.
2. The robot says: "A belépő szám: 47, 83, 12, 65, 90. Három percig jó. Csak a családi oldalra írd be, és senkinek ne mondd el!" The number is in the text
   on its screen, too.
3. On `/portal/login` the parent types the family code and the number. `POST signin {code, number}` checks both in one step, uses the number up and
   sets the session cookie: random 256 bits, `__Host-`, `Secure`, `HttpOnly`, `SameSite=Strict`.
4. If the robot is connected and not busy it says: "Valaki belépett a családi oldalra. Ha nem ti voltatok, mondd: Léptess ki mindenkit!" If it sleeps,
   it says so at the start of the next conversation. It is never woken for this.

**Why not the other way round** (the page shows a number, the parent says it): then strangers who know the code can fill the waiting places or cause
wrong tries and lock the family out, a misheard number can approve another browser, and the spoken number passes the recognition logs, the phrase
learning, the voice archive and the history. Here nothing on the web creates any state at the robot, and speech recognition never reads a number.

## Family code
- 8 random characters out of 32 (no 0, O, 1, I), shown as `K7M2-QX9R`; from `secrets`, no relation to MAC or serial. Case, spaces and dashes do not matter.
- One per robot assignment, made when the portal is on and the owner first opens it in the private admin, where it can be replaced. Another household gets a
  new one. Replacing it ends the live number, not the sessions.
- An identifier, not a secret; still never logged, and the robot does not say it.

## The number
- 10 digits, spoken as five pairs from 10 to 99 (5.9 billion). In memory only, as a hash, bound to the robot's present assignment. One live number per robot, valid
  for 3 minutes, used once. Within that time "Mondd még egyszer!" and a new request repeat the same number (so the plain digits stay in memory until then).
- At most 10 new numbers an hour per robot. Then the robot says plainly when to try again; the owner can lift this in the private admin.
- Only on a connection that proved the robot's device key, by a flag of its own taken from the key fingerprint (`ota_verified` also needs the OTA store).
  Never in the public demo.
- It never reaches the model, the dialogue, the history, the memories, the turn record, a log or the phrase cache on disk: there the sentence stands without
  the digits. Azure's speech service gets it, as every sentence.
- Not while an update question or another question of the server is open.

## Checking a sign-in
- Every failure gets the same answer after the same work: "A kód vagy a szám nem jó, vagy a szám már lejárt. Kérj újat Mikrobitól!" Nothing tells whether
  the code exists, the robot is online or a number is live.
- A wrong try never ends the live number and never blocks the robot; else a stranger could lock the family out.
- 10 tries in 10 minutes per source (IPv4 address, IPv6 /64), and 60 per IPv6 /48. When the table (4096) is full the oldest entry goes. No limit for all visitors
  together; that belongs to Cloudflare.
- **Guessing, worst case:** the attacker knows the code, has more addresses than the limits can hold back, and tries without a break while the family asks for ten numbers in
  an hour (30 minutes with a live number). At 200 tries a second the chance is 1 in 16,000 for that hour and 1 in 160,000 for one number; at 1,000 a second, more
  than the Pi is expected to answer, 1 in 3,300 and 1 in 33,000. With 8 digits the first would have been 1 in 180, so the number has 10.
- The source is the Cloudflare address, and only when the peer is a trusted proxy. `portal.trusted_proxies` is required: without it the sign-in stays off, because
  all visitors would share one source. The owner's one-time link gets the same limit per source instead of 10 a minute for everybody.
- The number, the sessions and the one-time links live under one lock with a generation per assignment. "Léptess ki mindenkit!", a new household and a removed robot raise it,
  and the sign-in checks it again before it writes the session.

## Sessions
- End after 2 hours without use (written at most once a minute) and after 24 hours at the latest (30 days before). At most 5 per robot; the oldest gives way.
- Stored: hash of the key, assignment, coarse name ("Telefon, Chrome"), start, last use, last approval. No address, no User-Agent. The old format is not carried over:
  a file with it is read as "nobody is signed in".
- The portal shows the robot's name first, lists the sessions, and ends one or all.
- "Léptess ki mindenkit!" ends all sessions, the live number and unused one-time links at once. Same proof of the device key; anybody at home may say it.
- The owner's one-time link stays, with the same short session and a fresh approval at the start.

**Fresh approval.** These need an approval not older than 10 minutes: deleting history, memories, children or progress; changing memories or a child's profile;
showing, making or replacing the board link and its QR code (the link outlives the session). Otherwise the answer is 403 `approval`; the page asks for a number,
the parent says "Szülői belépés" again and types it. `POST approve {number}` marks only this session. Signing out never needs it.

## Parent PIN (built, off: `portal.parent_pin: false`; the owner decides before go-live)
- Closes the gap that an older child, or a child talked into it on the telephone, passes the number on. 6 to 12 digits, scrypt with its own salt.
- Set, changed and cleared only in the private admin. So nobody who signs in first can lock the others out. Turning it on or changing it ends all sessions.
- When on, the page always shows a third field, also in `approve`. A wrong PIN gets the same answer as every failure. Three wrong PINs with a right number end that number.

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
