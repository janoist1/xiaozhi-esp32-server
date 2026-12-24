"use strict";
(() => {
  // Before anything else is loaded: the code leaves the address bar, and stays in this variable only.
  let code = null;
  function takeCode() {
    const found = location.hash.slice(1);
    if (location.hash) history.replaceState(null, "", location.pathname);
    if (/^[A-HJ-NP-Z2-9]{10}$/.test(found)) code = found;
  }
  takeCode();

  const node = id => document.getElementById(id);
  const FAILED = "Most nem sikerült. Próbáld újra később!";
  let robot = null, shown = 0;

  async function state() {
    const response = await fetch("/tabla/api/state", {headers: {"X-Mikrobi-Board": "1"}, cache: "no-store"});
    if (!response.ok) throw new Error();
    return response.json();
  }
  function say(message, join = false, stay = false) {
    node("message").textContent = message;
    node("message").parentNode.hidden = !message;
    node("actions").hidden = !join && !stay;
    node("join").hidden = !join;
    node("stay").hidden = !stay;
    node("pairing").hidden = false;
    node("board").hidden = node("status").hidden = true;
  }
  function openBoard() {
    node("robot").textContent = robot + " táblája";
    node("pairing").hidden = true;
    node("board").hidden = node("status").hidden = false;
    if (node("live")) return;
    const script = document.createElement("script");
    script.id = "live";
    script.src = "/board/static/board.js";
    document.head.append(script);
  }
  async function show() {
    const turn = ++shown;
    let now;
    try {
      now = await state();
    } catch {
      if (turn !== shown) return;
      say(FAILED);
      setTimeout(() => { if (turn === shown) show(); }, 5000);
      return;
    }
    if (turn !== shown) return;
    robot = now.paired ? now.robot : null;
    if (robot && code) say("Ez a készülék már " + robot + " tábláját mutatja. Csatlakozzon az új kóddal?", true, true);
    else if (robot) openBoard();
    else if (code) say("", true);
    else say("Mondd Mikrobinak: „Mutasd a táblán!”");
  }
  async function join() {
    const used = code;
    if (!used) return;
    code = null;
    ++shown;
    say("Csatlakozás…");
    try {
      const response = await fetch("/tabla/pair", {method: "POST", cache: "no-store",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({code: used})});
      if (!response.ok) {
        const answer = await response.json().catch(() => ({}));
        return refused(answer.error || FAILED);
      }
      if (!(await state()).paired)
        return say("Ez a böngésző nem jegyzi meg a csatlakozást. Engedélyezd a sütiket, aztán kérj új kódot Mikrobitól!");
      location.reload();
    } catch {
      refused(FAILED);
    }
  }
  function refused(message) {
    say(message, false, Boolean(robot));  // Still paired as before: the way back to that board.
  }

  // Called by board.js. A removed browser starts again, and one that another tab has moved to another robot.
  globalThis.boardClosed = () => state().then(now => { if (!now.paired || now.robot !== robot) location.reload(); }).catch(() => {});

  addEventListener("hashchange", () => {  // A second scan into the open page does not load it again.
    takeCode();
    if (code) show();
  });
  addEventListener("DOMContentLoaded", () => {
    node("join").onclick = join;
    node("stay").onclick = () => { code = null; openBoard(); };
    show();
  });
})();
