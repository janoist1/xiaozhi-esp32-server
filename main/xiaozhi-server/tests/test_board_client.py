"""Exercise the local renderer and reconnect logic in Node with a minimal DOM."""
import json
import shutil
import subprocess

import pytest

from core.board.routes import STATIC
from core.board.validation import ASSETS
from tools.board_demo import EXTRA, FRAMES


def test_client():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    source = (STATIC / "board.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source
    script = r"""
const assert = require("node:assert/strict");
const {frames, extra, assets} = JSON.parse(process.argv[1]);
const nodes = {}, timers = [], paints = [], sockets = [];
class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attrs = {};
    this.classList = {
      add: cls => this.className = (this.className || "") + " " + cls,
      remove: () => {},
      toggle: (cls, on) => this.toggled = {...this.toggled, [cls]: on}
    };
  }
  setAttribute(key, value) { this.attrs[key] = value; }
  append(...children) { this.children.push(...children); }
  before(node) { this.earlier = node; }
  replaceChildren(...children) { this.children = children; }
  querySelectorAll(selector) {
    return this.children.flatMap(n => n instanceof Element ?
      [...((n.attrs.class || n.className || "").split(" ").includes(selector.slice(1)) ? [n] : []),
       ...n.querySelectorAll(selector)] : []);
  }
}
const document = {
  body: new Element("body"),
  getElementById: id => nodes[id] ??= new Element("div"),
  createElement: tag => new Element(tag),
  createElementNS: (ns, tag) => new Element(tag)
};
const listeners = {}, window = {addEventListener: (type, fn) => { (listeners[type] ??= []).push(fn); }};
const location = {origin:"https://example.org", href:"https://example.org/board/key", pathname:"/board/key", protocol:"https:"};
class WebSocket {
  static OPEN = 1;
  constructor(url) {
    assert.equal(url.href, "wss://example.org/board/key/live");
    sockets.push(this);
    this.readyState = 1;
    this.sent = [];
  }
  send(data) { this.sent.push(JSON.parse(data)); }
  frame(f) { this.onmessage({data:JSON.stringify(f)}); }
}
const requestAnimationFrame = fn => paints.push(fn);
const setTimeout = (fn, delay) => timers.push({fn,delay});
const clearTimeout = () => {};
let ticks = [], beeps = 0, clock = Date.now();
Date.now = () => clock;
const setInterval = fn => { ticks = [fn]; return 1; }, clearInterval = () => { ticks = []; };
const navigator = {}, serverAhead = 600000;
const fetch = async () => ({headers:{get:() => new Date(clock + serverAhead).toUTCString()}});
class AudioContext {
  constructor() { this.state = "suspended"; this.currentTime = 0; }
  async resume() { this.state = "running"; }
  createGain() { return {gain:{setValueAtTime() {}, exponentialRampToValueAtTime() {}}, connect: x => x}; }
  createOscillator() { beeps++; return {frequency:{}, connect: x => x, start() {}, stop() {}}; }
}
""" + source + r"""
const first = sockets[0];
first.onopen();
first.frame(frames[0]);
first.frame(frames[0]);
assert.deepEqual(first.sent, [{v:1,resume:0}]);
assert.equal(paints.length, 1);
paints.shift()();
paints.shift()();
assert.deepEqual(first.sent.at(-1), {v:1,ack:1});
first.frame(frames[2]);
assert.deepEqual(first.sent.at(-1), {v:1,resume:1});
frames.slice(1).forEach(f => first.frame(f));
assert.equal(nodes.title.textContent, "Törtek – 3. osztály");
assert.equal(nodes.drawing.querySelectorAll(".piece").length, 4);
assert.equal(nodes.drawing.querySelectorAll(".piece")[0].className.trim(), "selected");
assert.equal(nodes.quizzes.querySelectorAll(".choice").length, 3);
assert.equal(nodes.copy.children[0].children[1].tag, "strong");
first.onclose({});
assert.equal(timers[0].delay, 30000);
assert(timers[1].delay >= 500 && timers[1].delay <= 8000);
timers[1].fn();
sockets[1].onopen();
assert.deepEqual(sockets[1].sent, [{v:1,resume:4}]);
sockets[1].frame({v:1,session:"new",seq:1,turn:1,ops:[{op:"clear"}]});
assert.equal(nodes.title.textContent, "Várjuk Mikrobit…");
assert.equal(nodes.drawing.children.length + nodes.copy.children.length + nodes.quizzes.children.length, 0);
sockets[1].frame(frames[0]);
assert.equal(nodes.drawing.children.length, 0);
extra.forEach((ops, i) => {
  render(ops);
  if (!i) assert.equal(nodes.copy.querySelectorAll(".fraction").length, 3);
  if (i===1) assert.equal(nodes.drawing.querySelectorAll(".shapes")[0].children.length, 2);
  if (i===2) assert.equal(nodes.drawing.querySelectorAll(".diagram").length, 1);
});
for (const [asset, count] of Object.entries(assets)) {
  render([{op:"clear"}, {op:"svg", asset, id:"x", alt:"a"}, {op:"highlight", target:"x", part:1}]);
  render([{op:"highlight", target:"x", part:count}]);
  const parts = nodes.drawing.querySelectorAll(".piece");
  assert.equal(parts.length, count);
  assert.equal(parts.at(-1).className.trim(), "selected");
  assert.equal(parts[0].className.trim(), "muted");
}
render([{op:"clear"}, {op:"draw", id:"p", back:"sky", parts:["☀️ 50 50 50", "🐢 20 70 20 flip"], alt:"Kutya"}]);
const scene = nodes.drawing.querySelectorAll(".scene")[0];
assert.deepEqual(scene.children.map(n => n.attrs.href || n.attrs.transform),
  ["/board/static/art/story-sky.svg", "translate(400 300)", "translate(160 420) scale(-1 1)"]);
assert.equal(scene.children[1].children[0].attrs.href, "/board/static/art/part-sun.svg");
assert.equal(scene.children[2].children[0].children[0], "🐢");
assert.equal(nodes.title.textContent, "Kutya");
for (const [emoji, words, name, mirrored] of [["🤖", "", "robot"], ["🤖", " sad", "robot-sad"], ["🤖", " flip sad", "robot-sad", true], ["🤖", " flip", "robot", true],
    ["👧", " sad", "girl-sad"], ["👧🏻", " sad", "girl-light-sad"], ["👦🏽", "", "child-medium"], ["👸🏿", " flip angry", "princess-dark-angry", true],
    ["🐻", " sleepy bed", "bear-sleepy-bed"], ["👦🏽", " flip happy kick", "child-medium-happy-kick", true], ["🐱", " kick", "cat"], ["🛏️", " bed", "bed"]]) {
  render([{op:"clear"}, {op:"draw", id:"p", back:"sky", parts:[emoji + " 50 50 50" + words, "🍎 9 9 9 sad", "🐢 9 9 9 sad", "👍🏽 9 9 9"], alt:"Robot"}]);
  const [, character, apple, ...others] = nodes.drawing.querySelectorAll(".scene")[0].children;
  assert.equal(character.children[0].attrs.href, "/board/static/art/part-" + name + ".svg");
  assert.equal(character.attrs.transform, "translate(400 300)" + (mirrored ? " scale(-1 1)" : ""));
  assert.equal(apple.children[0].attrs.href, "/board/static/art/part-apple.svg");  // An apple has no moods.
  assert.deepEqual(others.map(n => n.children[0].children[0]), ["🐢", "👍🏽"]);
}
for (const [back, parts, picture] of [["meadow", ["🌧️ 50 20 30"], "meadow-rain"], ["meadow", ["🐱 50 20 30", "⛈ 50 20 30", "☀️ 80 20 20"], "meadow-rain"],
    ["meadow", ["🌧️ 50 20 30", "🌈 50 50 50"], "meadow"], ["meadow", ["🐱 50 20 30"], "meadow"], ["meadow", ["🌧️ 50 20 30", "🌈 50 50 50", "☀️ 9 9 9"], "meadow-sunless"], ["room", ["☀️ 9 9 9"], "room"], ["forest", ["🌧️ 50 20 30"], "forest"]]) {
  render([{op:"clear"}, {op:"draw", id:"p", back, parts, alt:"Kép"}]);
  assert.equal(nodes.drawing.querySelectorAll(".scene")[0].children[0].attrs.href, "/board/static/art/story-" + picture + ".svg");
}
const cells = ["X", "B1", "C1", "A2", "O", "C2", "A3", "B3", "C3"], game = {op:"grid", id:"cells", columns:3, cells, marked:[0, 4]};
const drawn = () => nodes.drawing.children[0].children;
render([{op:"clear"}, game]);  // Without the field as before.
assert.deepEqual(drawn().map(n => n.children[0]), cells);
assert.equal(nodes.drawing.children[0].className, "grid columns3");
render([{op:"clear"}, {...game, headers:true}]);
assert.deepEqual(drawn().map(n => n.children[0] ?? "."), ["", "A", "B", "C", "1", "X", ".", ".", "2", ".", "O", ".", "3", ".", ".", "."]);
assert(drawn().filter(n => n.className === "header").every(n => n.attrs["aria-hidden"] === "true"));
assert.deepEqual(drawn().filter(n => n.className !== "header").map(n => n.attrs["aria-label"]), ["A1: X", "B1", "C1", "A2", "B2: O", "C2", "A3", "B3", "C3"]);
render([{op:"clear"}, {...game, headers:true, cells:Array(9).fill("X"), marked:[0,1,2,3,4,5,6,7,8]}]);
assert.equal(drawn().filter(n => n.className === "header").map(n => n.children[0]).join(""), "ABC123");
const question = {op:"quiz", id:"q", question:"Mi?", choices:["a", "b", "c"]};
render([{op:"clear"}, question]);
assert.equal(nodes.title.textContent, "Kvíz");
assert.equal(nodes.quizzes.children.length, 1);
render([{op:"image", id:"c", asset:"quiz-space", alt:"Kvíz"}]);
assert.equal(nodes.quizzes.children.length, 0);
assert.equal(nodes.copy.querySelectorAll(".choice").length, 3);
render([{op:"clear"}, {op:"text", id:"scene", text:"🕷️👨‍🍳 Pók a konyhában"}, {op:"text", id:"n", text:"3 alma"}]);
assert.deepEqual(nodes.copy.children[0].children[0].children, ["🕷️", "👨‍🍳"]);
assert.equal(nodes.copy.children[0].children[1].children[0], "Pók a konyhában");
assert.equal(nodes.copy.children[1].className, "number");
const position = {op:"chess", id:"chess", n:6, fen:"8/8/8/8/8/8/8/8 w - - 0 4", pos:"0123456789ab", last:"e7e5", check:false, side:"w", legal:["e2e4","b7a8q"], note:"Szia"};
assert.equal(listeners.message, undefined);  // No game, no frame.
render([{op:"clear"}, position]);
assert.equal(nodes.title.textContent, "Sakk");
const table = nodes.quizzes.earlier, board = table.children[0], told = [];
assert.equal(board.tag, "iframe");
assert.deepEqual(board.attrs, {sandbox:"allow-scripts", referrerpolicy:"no-referrer", title:"Sakktábla"});  // The view must not learn the address of the page.
assert.equal(board.src, "/board/chess/?origin=https%3A%2F%2Fexample.org");
board.contentWindow = {postMessage: (data, target) => told.push([data, target])};
const from = (data, origin = "null", source = board.contentWindow) => listeners.message[0]({data, origin, source});
from({type:"chess.ready"}, "null", {});
from({type:"chess.ready"}, "https://example.org");
assert.equal(told.length, 0);
from({type:"chess.ready"});
const move = (from, to, promotion = null) => ({from, to, promotion});
assert.deepEqual(told, [[{type:"chess.state", fen:position.fen, last:move("e7", "e5"), check:false, orientation:"w",
  legal:[move("e2", "e4"), move("b7", "a8", "q")], arrows:[], note:"Szia"}, "*"]]);
assert(!JSON.stringify(told).includes("key"));
const sent = sockets[1].sent, before = sent.length, tap = (...squares) => from({type:"chess.tap", ...move(...squares)});
from({type:"chess.tap", ...move("e2", "e4")}, "null", {});
from({type:"chess.tap", ...move("e2", "e4")}, "https://example.org");
from(null);
from({type:"chess.undo"});
tap("e2", "e5");
tap("b7", "a8");
assert.equal(sent.length, before);
assert.equal(told.length, 3);  // What is not possible is answered at once.
tap("e2", "e4");
tap("b7", "a8", "q");  // Too fast: the server would end the connection.
assert.deepEqual(sent.slice(before), [{v:1, tap:"e2e4", n:6, pos:"0123456789ab"}]);
clock += 700;
tap("b7", "a8", "q");
assert.deepEqual(sent.at(-1), {v:1, tap:"b7a8q", n:6, pos:"0123456789ab"});
const again = told.length;
sockets[1].frame({v:1, session:"new", seq:1, turn:1, ops:[{op:"clear"}]});  // The answer to a refused tap.
assert.equal(told.length, again + 1);
render([{op:"clear"}, {...position, arrows:["g1f3"]}]);
assert.deepEqual(told.at(-1)[0].arrows, [{from:"g1", to:"f3"}]);
render([{op:"clear"}, {...position, n:7, legal:null}]);
assert.equal(told.at(-1)[0].legal, null);
render([{op:"clear"}, {op:"text", id:"t", text:"Cica"}]);
assert.equal(table.hidden, true);
render([{op:"clear"}, position]);
assert.equal(table.hidden, false);
assert.equal(document.body.toggled.playing, true);  // The heading makes room for the board.
assert.equal(nodes.quizzes.earlier, table);  // The same frame: it did not load again.
sockets[1].onclose({});
assert.equal(told.at(-1)[0].legal, null);  // No tapping without a connection.
timers.findLast(t => t.fn.name === "connect").fn();
timers.findLast(t => t.fn.name === "blank").fn();
assert.equal(table.hidden, true);
assert.equal(document.body.toggled.playing, false);
assert.equal(nodes.drawing.children.length + nodes.copy.children.length + nodes.quizzes.children.length, 0);
const matchMedia = () => ({matches: false});
const pics = n => String(n).repeat(32), choice = {op:"tiles", id:"bags", view:"gallery", title:"Karácsony", bag:"Lili táskája", page:1, pages:2, round:true, items:[
  {n:1, name:"Mikulás", pic:pics(1), state:"on"}, {n:2, name:"Hóember", pic:pics(2), state:"playing"}, {n:3, name:"Fa", pic:"", state:""}]};
render([{op:"clear"}, choice]);
const chosen = () => nodes.drawing.children[0].children, tile = n => chosen()[1].children[n - 1].children;
assert.equal(nodes.title.textContent, "Lili táskája");
assert.equal(chosen()[1].children.length, 3);
assert.deepEqual([tile(1)[0].children[0], tile(1)[2].children[0], tile(1)[3].attrs["aria-label"]], ["1", "Mikulás", "a táskán"]);
assert.equal(tile(2)[3].attrs["aria-label"], "most megy");
assert.equal(tile(3).length, 3);
const loaded = tile(1)[1].children[0].children[0];
assert.equal(loaded.src, "/board/key/pic/" + pics(1) + ".gif");
assert.equal(tile(1)[1].children[0].className, "led round");
assert.equal(chosen()[2].children[0], "Mondd: „kérem a hármast!” vagy „következő!”");
render([{op:"clear"}, {...choice, page:2, items:[{...choice.items[0], state:"busy"}]}]);
assert.equal(tile(1)[1].children[0].children[0], loaded);  // Not loaded again when only a mark changes.
assert.equal(chosen()[2].children[0], "Mondd: „kérem az egyest!” vagy „vissza!”");
render([{op:"clear"}, {...choice, view:"bag", page:1, pages:1, items:choice.items.slice(0, 2)}]);
assert.equal(tile(1).length, 3);
assert.equal(chosen()[2].children[0], "Mondd: „csak a kettes menjen!”");
(async () => {
  // This tablet is ten minutes behind the server.
  render([{op:"clear"}, {op:"countdown", id:"c", ends:clock + serverAhead + 90000, total:90}]);
  await new Promise(done => setImmediate(done));
  const box = nodes.drawing.children[0], [time, bar, ring] = box.children;
  ticks[0]();
  assert.match(time.textContent, /^1:(29|30)$/);
  assert.equal(ring.hidden, false);
  ring.onclick();
  await new Promise(done => setImmediate(done));
  assert.equal(ring.hidden, true);
  clock += 91000;
  ticks[0]();
  assert.equal(time.textContent, "Letelt!");
  assert.equal(beeps, 3);
  assert.equal(ticks.length, 0);
  render([{op:"text", id:"title", text:"Újra"}]);
  assert.equal(beeps, 3);  // Rings once.
})().catch(error => { console.error(error); process.exit(1); });
"""
    result = subprocess.run([node, "-e", script, json.dumps(dict(frames=FRAMES, extra=EXTRA, assets=ASSETS["svg"]))],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
