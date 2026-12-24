"""The page of the paired browsers in Node: what happens to the code, and when it asks."""
import re
import shutil
import subprocess

import pytest

from core.board.routes import STATIC

HTML = (STATIC / "tabla.html").read_text(encoding="utf-8")
JS = (STATIC / "tabla.js").read_text(encoding="utf-8")


def test_no_storage_log_or_inline_code():
    for word in ("localStorage", "sessionStorage", "indexedDB", "console.", "innerHTML", "document.cookie", ".style"):
        assert word not in JS, word
    assert not re.search(r"\son\w+=|\sstyle=|<style|https?://", HTML)
    # First of all that is loaded, and not deferred: the code must leave the address before anything else happens.
    assert re.findall(r"<(?:script|link|img)[^>]*>", HTML)[0] == '<script src="/tabla/static/tabla.js">'


def test_every_element_exists():
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    assert set(re.findall(r'\bnode\("([^"]+)"\)', JS)) - {"live"} <= ids
    private = (STATIC / "index.html").read_text(encoding="utf-8")
    assert set(re.findall(r'\bid="([^"]+)"', private)) <= ids  # board.js runs here, too.


SCRIPT = r"""
const assert = require("assert"), source = require("fs").readFileSync(process.argv[1], "utf8");
const CODE = "K7M2QX9RTB", NEXT = "ABCDEFGHJK";
async function page(hash, answers) {
  const events = {}, nodes = {}, calls = [], log = [], scripts = [], timers = [];
  const make = id => ({id, hidden: false, parentNode: {hidden: false}});
  const location = {hash, pathname: "/tabla", reload: () => log.push("reload")};
  const document = {getElementById: id => id === "live" ? scripts[0] : nodes[id] ??= make(id), createElement: make,
    head: {append: script => scripts.push(script)}};
  for (const id of ["message", "actions", "join", "stay", "pairing", "board", "status", "robot"]) document.getElementById(id);
  const history = {replaceState: (state, title, path) => { log.push("replace " + path); location.hash = ""; }};
  const fetch = async (path, options) => {
    calls.push([path, options.body]);
    const answer = answers[path].length > 1 ? answers[path].shift() : answers[path][0];
    if (!answer) throw new Error("offline");
    return {ok: !answer.error, json: async () => answer};
  };
  const world = {};
  new Function("location", "history", "document", "fetch", "addEventListener", "setTimeout", "globalThis", source)(
    location, history, document, fetch, (type, fn) => events[type] = fn, fn => timers.push(fn), world);
  assert.equal(location.hash, "");
  assert.equal(calls.length, 0);  // The code is out of the address before the first request.
  const settle = async () => { for (let i = 0; i < 3; i++) await new Promise(setImmediate); };
  const seen = () => ({text: nodes.message.parentNode.hidden ? "" : nodes.message.textContent, join: !nodes.actions.hidden && !nodes.join.hidden,
    stay: !nodes.actions.hidden && !nodes.stay.hidden, board: !nodes.board.hidden});
  events.DOMContentLoaded();
  await settle();
  return {nodes, calls, log, scripts, timers, seen, settle, world,
    scan: async code => { location.hash = "#" + code; events.hashchange(); await settle(); },
    click: async id => { nodes[id].onclick(); await settle(); },
    clean: () => { for (const code of [CODE, NEXT]) assert(!JSON.stringify([nodes, scripts, log]).includes(code)); }};
}
const STATE = "/tabla/api/state", PAIR = "/tabla/pair", no = {paired: false}, menta = {paired: true, robot: "Menta"}, bodza = {paired: true, robot: "Bodza"};
(async () => {
  let p = await page("", {[STATE]: [no]});
  assert.deepEqual(p.seen(), {text: "Mondd Mikrobinak: „Mutasd a táblán!”", join: false, stay: false, board: false});
  assert.equal(p.scripts.length, 0);

  // A code: only the button, and nothing is used up before it is pressed.
  p = await page("#" + CODE, {[STATE]: [no, menta], [PAIR]: [{ok: true}]});
  assert.deepEqual(p.seen(), {text: "", join: true, stay: false, board: false});
  assert.deepEqual(p.calls.map(c => c[0]), [STATE]);
  p.clean();
  p.nodes.join.onclick();
  await p.click("join");  // Twice, quickly: one request.
  assert.deepEqual(p.calls.map(c => c[0]), [STATE, PAIR, STATE]);
  assert.equal(p.calls[1][1], JSON.stringify({code: CODE}));
  assert.deepEqual(p.log, ["replace /tabla", "reload"]);
  p.clean();

  p = await page("#" + CODE, {[STATE]: [no], [PAIR]: [{error: "Ez a kód már nem él."}]});
  await p.click("join");
  assert.deepEqual(p.seen(), {text: "Ez a kód már nem él.", join: false, stay: false, board: false});
  await p.scan(NEXT);
  assert.deepEqual(p.seen(), {text: "", join: true, stay: false, board: false});

  // The browser keeps no cookies.
  p = await page("#" + CODE, {[STATE]: [no], [PAIR]: [{ok: true}]});
  await p.click("join");
  assert.match(p.seen().text, /sütiket/);

  // Paired: the board. A second scan into the open page asks first.
  p = await page("", {[STATE]: [menta], [PAIR]: [{ok: true}]});
  assert(p.seen().board && p.nodes.pairing.hidden);
  assert.equal(p.nodes.robot.textContent, "Menta táblája");
  assert.deepEqual(p.scripts.map(s => s.src), ["/board/static/board.js"]);
  await p.scan(CODE);
  assert.match(p.seen().text, /már Menta tábláját mutatja/);
  assert(p.seen().join && p.seen().stay && !p.seen().board);
  await p.click("stay");
  assert(p.seen().board && p.scripts.length === 1);
  await p.click("join");  // The code is forgotten.
  assert(!p.calls.some(c => c[0] === PAIR));
  await p.scan(NEXT);
  await p.click("join");
  assert.equal(p.calls.find(c => c[0] === PAIR)[1], JSON.stringify({code: NEXT}));
  p.clean();

  // A closed board: only a browser that was removed or moved to another robot starts again.
  p = await page("", {[STATE]: [menta, menta, null, bodza, no]});
  for (const reloads of [0, 0, 1, 2]) {
    p.world.boardClosed();
    await p.settle();
    assert.equal(p.log.length, reloads);
  }

  for (const hash of ["#abc", "#" + CODE + "A", "#K7M2QX9RT0"]) assert(!(await page(hash, {[STATE]: [no]})).seen().join);

  p = await page("#" + CODE, {[STATE]: [null, no]});
  assert(!p.seen().join && p.timers.length === 1);
  p.timers[0]();
  await p.settle();
  assert(p.seen().join);
})().catch(error => { console.error(error); process.exit(1); });
"""


def test_page():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, "-e", SCRIPT, str(STATIC / "tabla.js")], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
