# Parents sign in with the robot's code and the robot's approval

Design, 2026-12-23, for the security review. The portal is off, and going live needs the owner's own yes.

**Goal.** A parent opens the family portal without registering: they type the robot's family code, the page shows a number, and they say that
number to the robot at home. The code says which robot; hearing the number from somebody at home is the approval.

## Flow
1. `/portal/login` asks for the family code. `POST signin/start {code}` answers with a number ("47 83 12"), valid for 3 minutes, and puts a random
   256-bit key into a `__Host-`, `Secure`, `HttpOnly`, `SameSite=Strict` cookie. The page polls `POST signin/status`.
2. The parent wakes the robot and says "Szülői belépés" or similar. The server recognises clear wordings; for others the model has a tool that can only
   open the question. The robot says a fixed sentence: "Mondd a számot, ami a képernyőn van!"
3. The server takes the next sentence before the model sees it, reads the digits and compares them with this robot's waiting sign-ins.
4. On a match that one browser may fetch its session, once, within 60 seconds. The robot says: "Beléptettem egy szülőt a családi oldalra. Ha nem ti
   voltatok, mondd: Léptess ki mindenkit!"

## Family code
- 8 random characters out of 32 (no 0, O, 1, I), shown as `K7M2-QX9R`; `secrets`; no relation to MAC or serial. Case, spaces and dashes do not matter.
- One per robot assignment, created on first use. The owner sees and replaces it in the private admin. Replacing it ends the waiting sign-ins, not the
  sessions. A robot given to another household gets a new one.
- An identifier, not a secret. It is still never logged, and the robot does not say it.

## Waiting sign-ins (in memory only, a restart ends them)
- A wrong code, a robot that is offline or full, and a right code get the same answer: a number and a key. Only an approval makes a difference.
- At most 3 live ones per robot. When it is full, a new one from the same source replaces that source's oldest; from another source it gets a number that
  can never be approved. At most 256 in all, then 429 for everybody, whatever the code.
- Six digits, spoken as three pairs from 10 to 99. A new number differs in at least 3 digits from the other live ones of the robot, so a misheard number
  does not approve another browser.
- Stored as hashes of key and number. The number alone gives nothing: the session goes only to the browser with the key.

## The spoken part
- Only on a connection that proved the robot's device key (`ota_verified`). Knowing a MAC address is not enough. Never in the public demo.
- The question is open for 30 seconds and one turn. Digits, number words and pairs are read; anything but exactly six digits is not a try, and the robot
  asks once more. "Mégsem" ends it.
- A wrong number is a try. After 3 the question closes and every waiting sign-in of the robot ends. After 6 within an hour it refuses for an hour.
- The number never reaches the model, the dialogue, the history, the memories, the turn record or a log.
- The robot is never woken and says nothing by itself because of a sign-in that somebody starts on the web.
- "Léptess ki mindenkit!" ends all portal sessions, waiting sign-ins and unused links at once, without a question. Anybody at home may say it.

## Sessions
- End after 2 hours without use and after 24 hours at the latest (30 days before). At most 5 per robot; the oldest gives way.
- Stored: hash of the key, assignment, coarse name ("Telefon, Chrome"), start, last use, last approval. No address, no full User-Agent.
- The portal lists them and ends one or all. A new sign-in is a new key; nothing from before the approval is kept.
- **Fresh approval:** deleting history, memories, children or progress, changing memories, replacing the board link and changing the PIN need an
  approval by the robot not older than 10 minutes. Otherwise the server answers 403 `approval`, and the page shows a new number for the same spoken flow.
  Signing out never needs it. Reading needs only the short session.
- The owner's one-time link from the private admin stays. It gives the same short session, with a fresh approval at the start.

## Parent PIN (built, off: `portal.parent_pin: off | optional | required`; the owner decides before go-live)
- Closes the gap that an older child at home can say the number. Set by the first parent, 6 to 12 digits, stored as scrypt with its own salt.
- Asked on the page after the robot's approval and before the session exists, and with every fresh approval.
- 5 wrong PINs end the sign-in; 10 in an hour block PIN entry for that robot for an hour. Only the owner can clear a forgotten PIN, in the private admin.
- Whoever signs in first sets it. The robot's announcement and the owner's reset are the answer to a child who is first.

## Limits and the public surface
| What | Limit |
|---|---|
| `signin/start` | 10 in 10 minutes per source, 60 a minute for the server |
| `signin/status` | one in a second per key, 5 minutes at most |
| Body | 1 KB, the portal's Origin, header and JSON checks |

- The source is the Cloudflare address only when the request comes from a trusted proxy, as in the demo. Kept as a keyed hash, in memory.
- `GET` changes nothing any more: `GET board` and `board/qr` only read; `POST board/create` makes a link.
- Spoken character totals are left out of the portal until they carry the household.
- `Cache-Control: no-store`, no third-party content, private logs, as today.

## What is left
| Case | Result |
|---|---|
| A stranger knows the code | They get numbers nobody at home sees. They can fill the 3 places for some minutes; the owner replaces the code |
| A stranger rings and has a child say their number | Works without a PIN. The robot's sentence warns; the session ends within 24 hours; the PIN closes it |
| A false page passes the parent's code on and shows the stranger's number | Works, as with every code that is read out. The address is on the robot's paper; the PIN does not help if it is typed there, too |
| Somebody at home reads the number from the parent's screen | They approve the parent's browser, not their own |
| A child signs in | Possible without a PIN: the owner's decision |
| Speech recognition mishears | No match, up to 3 tries |

## Not part of this
Accounts, e-mail, passkeys, several parents with different rights, a QR code on the robot, firmware changes, the address on mikrobi.istvan.io
(`/szulo` that leads to `/portal/login` on the portal's own origin; needs a change of the site or the tunnel and the owner's yes).
