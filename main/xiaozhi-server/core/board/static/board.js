"use strict";

const byId = id => document.getElementById(id);
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}
function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}
function drawing(viewBox, alt, cls = "svg-asset") {
  return svg("svg", {viewBox, role: "img", "aria-label": alt, class: cls});
}
const piece = (...children) => svg("g", {class: "piece"}, ...children);
const label = (x, y, text) => svg("text", {x, y, "text-anchor": "middle"}, text);

// Trusted local geometry only. Parts appear in the same order as the server manifest.
const templates = {
  pizza4(alt) {
    const pizza = drawing("0 0 280 280", alt, "pizza");
    pizza.append(svg("circle", {cx:140, cy:145, r:132, fill:"#79502a", opacity:".14"}),
      svg("circle", {cx:140, cy:140, r:131, fill:"#f3e7d4", stroke:"#d6b890", "stroke-width":2}));
    for (let i = 0; i < 4; i++) {
      const wedge = piece(
        svg("path", {d:"M143 137V22A115 115 0 0 1 258 137Z", fill:"#e69c48", stroke:"#974c21",
          "stroke-width":2, "stroke-linejoin":"round"}),
        svg("path", {d:"M145 135V36A99 99 0 0 1 244 135Z", fill:"#da5332"}),
        svg("path", {d:"M146 134V41A93 93 0 0 1 239 134Z", class:"cheese", fill:"#ffe090"}),
        svg("g", {fill:"#c54831", stroke:"#a83323", "stroke-width":1.5},
          svg("circle", {cx:168, cy:68, r:12}), svg("circle", {cx:206, cy:109, r:14}),
          svg("circle", {cx:166, cy:113, r:9})),
        svg("path", {d:"M181 98Q157 89 184 79Q190 89 181 98M210 130Q224 114 229 128Q218 135 210 130", fill:"#397444"}),
        svg("path", {d:"M156 29L162 30M211 50L216 55M247 110L249 117", stroke:"#ffcd75",
          "stroke-width":4, "stroke-linecap":"round"})
      );
      pizza.append(svg("g", {transform:"rotate(" + i * 90 + " 140 140)"}, wedge));
    }
    return pizza;
  },
  halves(alt) {
    const circle = drawing("0 0 240 240", alt);
    for (const sweep of [1, 0]) {
      circle.append(piece(svg("path", {class:"tile", d:"M120 10A110 110 0 0 " + sweep + " 120 230Z"})));
    }
    return circle;
  },
  tenframe(alt) {
    const frame = drawing("0 0 300 120", alt);
    for (let i = 0; i < 10; i++) {
      frame.append(piece(svg("rect", {class:"tile", x:5+i%5*60, y:i<5?5:65, width:50, height:50, rx:8})));
    }
    return frame;
  },
  line10(alt) {
    const line = drawing("0 0 352 72", alt);
    line.append(svg("path", {d:"M16 20H336", stroke:"currentColor", "stroke-width":2}));
    for (let i = 0; i <= 10; i++) {
      const x = 16 + i * 32;
      line.append(piece(svg("circle", {class:"tile", cx:x, cy:20, r:9}), label(x, 54, String(i))));
    }
    return line;
  }
};
// Reviewed local pictures only; the server knows the names.
const artwork = name => "/board/static/art/" + name + ".svg";
// The drawing as the server set the scene (core/board/stage.py): a backdrop and its pieces from back to front, all places in percent of the scene. A piece
// has a picture of ours, or else its emoji from the font of the device.
const layer = (name, size, cls) => svg("image", {href: artwork(name), x: -size/2, y: -size/2, width: size, height: size, class: cls});
const cover = (name, cls, height = 600) => svg("image", {href: artwork(name), y: 600 - height, width: 800, height, class: cls});
const shown = new Map();  // drawing -> what it showed last
function newcomers(id, back, pieces) {
  // Only what is new appears step by step: not a drawing that comes again, and not the old parts when one is added.
  const old = shown.get(id), now = pieces.map(piece => piece.emoji), left = [...old?.now ?? []];
  shown.set(id, {back, now});
  const goesOn = old?.back === back && 2 * old.now.filter(emoji => now.includes(emoji)).length >= old.now.length;
  return pieces.filter(piece => {
    const at = goesOn ? left.indexOf(piece.emoji) : -1;
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}
function draw({id, back, alt, stage}) {
  const scene = drawing("0 0 800 600", alt, "scene"), {pieces, light} = stage, suffix = light && "-" + light;
  const fresh = newcomers(id, back, pieces), step = Math.min(.28, 1.7 / fresh.length);
  scene.append(cover("story-" + stage.back));
  if (light === "night") scene.append(cover("sky-stars-1", "stars"), cover("sky-stars-2", "stars late"));
  if (stage.water) scene.append(cover("sky-waves-" + stage.water, "waves"));
  pieces.forEach((piece, index) => {
    const size = piece.size * 6, art = piece.art && "part-" + piece.art, alive = piece.alive ?? [];
    const come = (cls, ...children) => {
      const node = svg("g", {class: fresh.includes(piece) ? cls : ""}, ...children);
      node.style.setProperty("--wait", (Math.max(0, fresh.indexOf(piece)) * step).toFixed(2) + "s");
      return node;
    };
    const body = svg("g", {class: "body " + (piece.moves ?? "")});
    body.style.setProperty("--off", -index * 1.7 % 5 + "s");  // Not everybody blinks at once.
    if (piece.smoke) body.append(...[0, 1, 2].map(n => svg("circle", {cx: piece.smoke[0] * size, cy: piece.smoke[1] * size, r: size * (.035 + n * .008), class: "smoke puff" + n})));
    if (light === "night" && alive.includes("lids")) {  // The moon is in the upper left, also of who looks the other way.
      const rim = layer(art + "-rim", size, "rim");
      rim.setAttribute("transform", `translate(${size * (piece.flip ? .007 : -.007)} ${-size * .007})`);
      body.append(rim);
    }
    if (!art) body.append(svg("text", {"font-size": size * .86, "text-anchor": "middle", dy: ".35em", class: piece.high ? "" : light}, piece.emoji));
    else if (alive.includes("tail")) body.append(layer(art + "-tail" + suffix, size, "tail" + (/-(run|jump)$/.test(art) ? " running" : "")), layer(art + "-still" + suffix, size));
    else body.append(layer(art + suffix, size));
    if (alive.includes("lids")) body.append(layer(art + "-lids" + suffix, size, "lids"));
    if (piece.shadow) {
      const [cx, cy, rx] = piece.shadow;
      if (piece.base) scene.append(come("fades", svg("polygon", {points: piece.base.map(([x, y]) => x * 8 + "," + y * 6).join(" "), class: "shadow base " + light})));
      else scene.append(come("fades", svg("ellipse", {cx: cx * 8, cy: cy * 6, rx: rx * 8, ry: Math.min(rx * 1.3, 14), class: "shadow " + light})));
    }
    scene.append(svg("g", {transform: `translate(${piece.x * 8} ${piece.y * 6})` + (piece.flip ? " scale(-1 1)" : "")}, come(piece.high ? "sinks" : "rises", body)));
  });
  if (stage.falls) scene.append(cover("sky-" + stage.falls, stage.falls, 1200));
  return el("figure", "", ambient("story-" + stage.back), scene);
}
// A picture that has the stage for itself is 4:3 and the screen is not: the same picture, blurred, fills the sides.
const ambient = name => Object.assign(el("img", "ambient"), {src: artwork(name), alt: ""});

function asset(op, part) {
  const node = op.op === "svg" ? templates[op.asset](op.alt) :
    Object.assign(el("img", "scene"), {src: artwork(op.asset), alt: op.alt});
  const figure = el("figure", "", ...(op.op === "image" ? [ambient(op.asset)] : []), node);
  if (part) {
    node.querySelectorAll(".piece").forEach((item, index) => {
      item.classList.add(index + 1 === part ? "selected" : "muted");
    });
    const text = op.asset === "line10" ? "Kiemelt szám: " + (part - 1) : "Kiemelt rész: " + part + ".";
    figure.append(el("figcaption", "", text));
  }
  return figure;
}

function shape({kind, x, y, w, h, tone, alt}) {
  const bounds = kind === "rect" ? {x, y, width:w, height:h} : {cx:x+w/2, cy:y+h/2, rx:w/2, ry:h/2};
  return svg(kind, {...bounds, class:tone}, svg("title", {}, alt));
}

function formula({tex, alt}) {
  const symbols = {times:"×", div:"÷", cdot:"·"};
  const tokens = tex.match(/\\[a-z]+|./g);
  let i = 0;
  function atom() {
    const token = tokens[i++];
    if (token === "{") return group();
    if (token === "\\frac") {
      const fraction = el("span", "fraction");
      for (let j = 0; j < 2; j++) {
        while (tokens[i] === " ") i++;
        fraction.append(atom());
      }
      return fraction;
    }
    if (token === "^" && i < tokens.length && tokens[i] !== "}") return el("sup", "", atom());
    return token.startsWith("\\") ? symbols[token.slice(1)] : token;
  }
  function group() {
    const span = el("span");
    while (i < tokens.length && tokens[i] !== "}") span.append(atom());
    if (tokens[i] === "}") i++;
    return span;
  }
  const out = el("div", "math", group());
  out.setAttribute("role", "math");
  out.setAttribute("aria-label", alt);
  return out;
}

function diagram({id, nodes, edges, alt}) {
  // Remove roots layer by layer. Break cycles in input order.
  const remaining = new Set(nodes.map(n => n.id)), layers = [];
  while (remaining.size) {
    const roots = [...remaining].filter(key => !edges.some(e => e.to === key && remaining.has(e.from)));
    if (!roots.length) roots.push(remaining.values().next().value);
    roots.forEach(key => remaining.delete(key));
    layers.push(roots);
  }
  const width = Math.max(...layers.map(row => row.length)) * 204 + 48;
  const graph = drawing("0 0 " + width + " " + layers.length * 128, alt, "diagram");
  const marker = "arrow-" + id;
  graph.append(svg("defs", {}, svg("marker", {id:marker, markerWidth:6, markerHeight:6,
    refX:6, refY:3, orient:"auto"}, svg("path", {d:"M0 0L6 3L0 6Z", fill:"currentColor"}))));
  const pos = new Map();
  layers.forEach((row, i) => row.forEach((key, j) =>
    pos.set(key, {x:width/2 + (j-(row.length-1)/2)*204, y:64+i*128})));
  const names = new Map(nodes.map(n => [n.id, n.label]));
  const list = el("ul");
  for (const {from, to} of edges) {
    const a = pos.get(from), b = pos.get(to);
    const d = a.y < b.y ? "M"+a.x+" "+(a.y+36)+"L"+b.x+" "+(b.y-36) :
      "M"+(a.x+90)+" "+a.y+" C"+width+" "+(a.y+60)+" "+width+" "+(b.y-60)+" "+(b.x+90)+" "+(b.y-12);
    graph.append(svg("path", {d, stroke:"currentColor", fill:"none", "stroke-width":3,
      "marker-end":"url(#" + marker + ")"}));
    list.append(el("li", "", names.get(from), " → ", names.get(to)));
  }
  for (const node of nodes) {
    const {x,y} = pos.get(node.id);
    graph.append(svg("rect", {x:x-90, y:y-36, width:180, height:72, rx:14}));
    const lines = node.label.match(/.{1,14}/gu) || [node.label];
    lines.forEach((line, i) => graph.append(label(x, y+5+(i-(lines.length-1)/2)*19, line)));
    if (!edges.some(e => e.from === node.id || e.to === node.id)) list.append(el("li", "", node.label));
  }
  return el("figure", "", graph, el("figcaption", "", list));
}

function grid(op) {
  const box = el("div", op.headers ? "grid headed" : "grid"), marked = new Set(op.marked);
  box.style.setProperty("--columns", op.columns);
  box.style.setProperty("--rows", Math.ceil(op.cells.length / op.columns));
  box.style.setProperty("--chars", Math.max(...op.cells.map(text => [...text].length)));
  const header = text => {
    const node = el("div", "header", text);
    node.setAttribute("aria-hidden", "true");  // Each cell says its own name.
    return node;
  };
  if (op.headers) {
    box.append(header(""), ...[..."ABCD".slice(0, op.columns)].map(header));
  }
  op.cells.forEach((text, i) => {
    const cell = el("div", marked.has(i) ? "cell marked" : "cell");
    if (op.headers) {
      const row = Math.floor(i / op.columns) + 1, name = "ABCD"[i % op.columns] + row;
      if (i % op.columns === 0) box.append(header(String(row)));
      cell.setAttribute("role", "img");
      cell.setAttribute("aria-label", marked.has(i) ? name + ": " + text : name);
    }
    if (marked.has(i) || !op.headers) cell.append(text);
    box.append(cell);
  });
  return el("div", "", box);
}

// The server's clock counts: a tablet can be minutes off.
let skew = 0, skewKnown = false, ticking, sound;
function askServerClock() {
  if (skewKnown) return;
  skewKnown = true;
  const asked = Date.now();
  fetch("/board/static/board.js", {method:"HEAD", cache:"no-store"}).then(r => {
    const server = Date.parse(r.headers.get("Date"));
    // The header has whole seconds only.
    if (server && Math.abs(server + 500 - (asked + Date.now()) / 2) > 1500) skew = server + 500 - (asked + Date.now()) / 2;
  }).catch(() => { skewKnown = false; });
}
function chime() {
  if (sound?.state !== "running") return;
  [0, .35, .7].forEach((at, i) => {
    const tone = sound.createOscillator(), gain = sound.createGain(), start = sound.currentTime + at;
    tone.frequency.value = [660, 784, 988][i];
    gain.gain.setValueAtTime(.25, start);
    gain.gain.exponentialRampToValueAtTime(.001, start + .6);
    tone.connect(gain).connect(sound.destination);
    tone.start(start);
    tone.stop(start + .6);
  });
}
const rung = new Set();
function countdown(op) {
  askServerClock();
  const box = el("div", "countdown"), time = el("div", "clock"), bar = el("progress"), ring = el("button", "ring", "🔔 Koppints ide, hogy a végén szóljak!");
  bar.max = op.total;
  bar.setAttribute("aria-label", "Hátralévő idő");
  time.setAttribute("role", "timer");
  ring.onclick = () => {  // Browsers allow sound only after a touch.
    sound ??= new AudioContext();
    sound.resume().then(draw);
  };
  function draw() {
    const left = Math.min(op.total, Math.max(0, Math.ceil((op.ends - Date.now() - skew) / 1000)));
    time.textContent = left ? Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") : "Letelt!";
    bar.value = left;
    box.className = left ? "countdown" : "countdown over";
    ring.hidden = !left || op.total < 60 || sound?.state === "running";
    if (left) return;
    clearInterval(ticking);
    // An old picture loaded again later stays silent.
    if (!rung.has(op.ends) && Date.now() + skew - op.ends < 5000) chime();
    rung.add(op.ends);
  }
  clearInterval(ticking);
  ticking = setInterval(draw, 250);
  box.append(time, bar, ring);
  draw();
  return box;
}

function quiz(op) {
  const choices = el("div", "choices");
  op.choices.forEach((text, i) => choices.append(el("div", "choice", el("b", "", "ABC"[i]), el("span", "", text))));
  return el("section", "quiz", el("h2", "", op.question), choices,
    el("p", "", "Mondd ki a választ vagy a betűjelét!"));
}

// A text that starts with up to three emojis is a picture with a caption.
function picture({text, art}) {
  const parts = text.match(/^((?:\p{Extended_Pictographic}[\p{Emoji_Modifier}\u200d\ufe0f\p{Extended_Pictographic}]*\s*){1,3})(.*)$/u);
  if (!parts) return null;
  const emoji = el("div", "emoji");
  for (const {segment} of new Intl.Segmenter().segment(parts[1].replace(/\s/g, ""))) {
    const own = art?.[segment.replaceAll("\ufe0f", "")];
    emoji.append(own ? Object.assign(el("img"), {src: artwork("part-" + own), alt: ""}) : segment);
  }
  emoji.setAttribute("aria-hidden", "true");
  return el("figure", "picture", emoji, el("figcaption", "", parts[2].trim()));
}

// The game of chess. The board itself is a page of the chess service in a frame without an origin: it cannot read the address of this page, which is
// a secret. It only gets the position and sends back what was tapped; the server decides.
const chess = {frame: null, box: null, op: null, ready: false, online: false, tapped: -Infinity, reload: null};
const uci = text => ({from: text.slice(0, 2), to: text.slice(2, 4), promotion: text[4] ?? null});
function tellChess() {
  const op = chess.op;
  if (!op || !chess.ready) return;
  // The frame has no origin that could be named here, so "*". Nothing in this message is secret.
  chess.frame.contentWindow.postMessage({type: "chess.state", fen: op.fen, last: op.last && uci(op.last), check: op.check, orientation: op.side,
    legal: op.legal && chess.online ? op.legal.map(uci) : null, arrows: (op.arrows ?? []).map(uci).map(({from, to}) => ({from, to})), note: op.note}, "*");
}
function loadChess() {
  chess.ready = false;
  chess.frame.src = "/board/chess/?origin=" + encodeURIComponent(location.origin);
  clearTimeout(chess.reload);
  // The chess service may be away for a while.
  chess.reload = setTimeout(() => { if (!chess.ready && chess.op) loadChess(); }, 10000);
}
function showChess(op) {
  chess.op = op;
  if (op && !chess.box) {
    chess.frame = el("iframe");
    chess.frame.setAttribute("sandbox", "allow-scripts");
    chess.frame.setAttribute("referrerpolicy", "no-referrer");
    chess.frame.setAttribute("title", "Sakktábla");
    chess.box = el("section", "chess view", chess.frame);
    byId("quizzes").before(chess.box);  // It stays there, hidden: a frame that is moved loads again.
    window.addEventListener("message", heardChess);
  }
  if (!chess.box) return;
  chess.box.hidden = !op;
  if (!op) return;
  if (chess.ready) tellChess();
  else if (!chess.frame.src) loadChess();
}
function heardChess(event) {
  if (event.source !== chess.frame.contentWindow || event.origin !== "null" || !event.data) return;
  const {type, from, to, promotion} = event.data;
  if (type === "chess.ready") {
    chess.ready = true;
    tellChess();
  } else if (type === "chess.tap") {
    const move = "" + from + to + (promotion ?? ""), now = Date.now();
    // The server ends the connection when more than two taps come in a second.
    if (chess.op?.legal?.includes(move) && chess.online && now - chess.tapped > 600) {
      chess.tapped = now;
      tell({tap: move, n: chess.op.n, pos: chess.op.pos});
    } else tellChess();
  }
}

const WAITING = "Várjuk Mikrobit…";

// The chooser of the LED bags' pictures. A child says a number, nothing here is tapped.
const numerals = ["egyes", "kettes", "hármas", "négyes", "ötös", "hatos", "hetes", "nyolcas", "kilences"];
let bagPictures = new Map();  // Kept while only a mark changes, so that nothing flickers or begins again.
function bagPicture(key) {
  const img = el("img"), src = location.pathname + "/pic/" + key + ".gif";
  let again = true;
  img.alt = "";
  img.onerror = () => {
    if (again) setTimeout(() => { img.src = src; }, 3500);
    else img.replaceWith("✨");
    again = false;
  };
  img.src = src;
  return img;
}
// A moving picture cannot be stopped, but a canvas gets only its first frame.
function still(img) {
  const canvas = el("canvas"), paint = () => {
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    canvas.getContext("2d").drawImage(img, 0, 0);
  };
  if (img.complete && img.naturalWidth) paint();
  else img.addEventListener("load", paint, {once: true});
  return canvas;
}
function hint({view, page, pages, items}) {
  const name = numerals[Math.min(3, items.length) - 1], article = /^[eö]/.test(name) ? "az " : "a ";
  const say = view === "bag" ? "csak " + article + name + " menjen!" : "kérem " + article + name + "t!";
  return "Mondd: „" + say + "”" + (page < pages ? " vagy „következő!”" : page > 1 ? " vagy „vissza!”" : "");
}
const marks = {playing: ["▶", "most megy"], on: ["✓", "a táskán"], busy: ["", "dolgozom rajta"]};
function chooser(op) {
  const kept = new Map(), grid = el("ol", "tiles"), calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  for (const {n, name, pic, state} of op.items) {
    const led = el("div", op.round ? "led round" : "led"), screen = el("div", "screen", led);
    if (pic) {
      const img = bagPictures.get(pic) ?? bagPicture(pic);
      kept.set(pic, img);
      led.append(calm ? still(img) : img);
    } else led.append(op.view === "bags" ? "🎒" : "✨");
    screen.setAttribute("aria-hidden", "true");
    const tile = el("li", state, el("b", "", String(n)), screen, el("span", "name", name));
    // All of a bag is on it, so that mark would say nothing there.
    if (state && !(op.view === "bag" && state === "on")) {
      const mark = el("span", "mark", marks[state][0]);
      mark.setAttribute("role", "img");
      mark.setAttribute("aria-label", marks[state][1]);
      tile.append(mark);
    }
    grid.append(tile);
  }
  bagPictures = kept;
  const about = el("p", "about", op.bag ? op.title : "", el("span", "", op.pages > 1 ? op.page + " / " + op.pages : ""));
  return el("section", "chooser", about, grid, el("p", "say", hint(op)));
}

const items = new Map(), highlights = new Map();
function render(ops) {
  for (const op of ops) {
    if (op.op === "clear") {
      items.clear();
      highlights.clear();
    } else if (op.op === "highlight") {
      highlights.set(op.target, op.part);
    } else {
      if (items.get(op.id)?.asset !== op.asset) highlights.delete(op.id);
      items.set(op.id, op);
    }
  }
  clearInterval(ticking);
  const figures = [], copy = [], quizzes = [], alts = [];
  let shapes, bounds, title, caption, game = null, letters = 0;
  for (const op of items.values()) {
    switch (op.op) {
      case "text":
        if (op.id === "title") title = op.text;
        else copy.push(picture(op) || el("div", "number", op.text));
        break;
      case "markdown": {
        const p = el("p");
        op.text.split("**").forEach((text, i) => p.append(i % 2 ? el("strong", "", text) : text));
        copy.push(p);
        letters += op.text.length;
        break;
      }
      case "math": copy.push(formula(op)); break;
      case "shape":
        if (!shapes) {
          shapes = drawing("0 0 1000 1000", "", "shapes");
          figures.push(el("figure", "", shapes));
          bounds = [1000, 1000, 0, 0];
        }
        bounds = [Math.min(bounds[0], op.x), Math.min(bounds[1], op.y), Math.max(bounds[2], op.x + op.w), Math.max(bounds[3], op.y + op.h)];
        shapes.append(shape(op));
        alts.push(op.alt);
        break;
      case "draw":
        figures.push(draw(op));
        caption ??= op.alt;
        break;
      case "image":
      case "svg": figures.push(asset(op, highlights.get(op.id))); break;
      case "diagram": figures.push(diagram(op)); break;
      case "grid": figures.push(grid(op)); break;
      case "countdown": figures.push(countdown(op)); break;
      case "quiz": quizzes.push(quiz(op)); break;
      case "chess":
        game = op;
        caption ??= "Sakk";
        break;
      case "tiles":
        figures.push(chooser(op));
        caption ??= op.bag || op.title;
        break;
    }
  }
  if (shapes) {
    const [left, top, right, bottom] = bounds;
    shapes.setAttribute("viewBox", [left - 3, top - 3, right - left + 6, bottom - top + 6].join(" "));
    shapes.setAttribute("aria-label", alts.join(" "));
  }
  // A picture and a quiz share the upper area. Without either the quiz takes the whole stage.
  const asks = quizzes.length > 0;
  if (figures.length && !copy.length) copy.push(...quizzes.splice(0));
  const idle = !figures.length && !copy.length && !quizzes.length && !game;
  // A title alone is what Mikrobi says beside its picture.
  byId("line").textContent = title || WAITING;
  const heading = idle ? "Mikrobi táblája" : title || caption || (asks ? "Kvíz" : "Nézd csak!");
  byId("title").textContent = heading;
  byId("title").className = heading.length > 40 ? "long" : "";
  byId("drawing").replaceChildren(...figures);
  byId("copy").replaceChildren(...copy);
  byId("quizzes").replaceChildren(...quizzes);
  document.body.classList.toggle("idle", idle);
  byId("stage").className = [figures.length && "pictures", copy.length && "words", letters > 240 && "reading", quizzes.length && "questions"].filter(Boolean).join(" ");
  showChess(game);
  fit();
}

// The largest letters with which everything has room, without breaking a word.
function fit() {
  const stage = byId("stage"), size = value => stage.style.setProperty("--fit", value);
  const texts = [...stage.querySelectorAll("p,h2,.choice,.number,.math,.picture")];
  const tooBig = () => stage.scrollHeight > stage.clientHeight || texts.some(text => text.scrollWidth > text.clientWidth);
  stage.classList.add("measuring");
  size(1);
  if (tooBig()) {
    let low = .1, high = 1;
    for (let i = 0; i < 7; i++) {
      const middle = (low + high) / 2;
      size(middle);
      if (tooBig()) high = middle;
      else low = middle;
    }
    size(low);
  }
  stage.classList.remove("measuring");
}
new ResizeObserver(fit).observe(byId("stage"));

// The waiting pictures fill the stage in any shape, so what is important stands in the middle.
for (const [name, back, light, art, alive] of [["awake", "meadow", "", "robot", ["lids"]], ["asleep", "night", "night", "robot-sleepy", []]]) {
  const pieces = [{emoji: "🤖", art, alive, x: 50, y: 53, size: 50, shadow: [50, 77, 11]}];
  const scene = draw({id: name, back, alt: "", stage: {back, light, pieces}}).querySelectorAll(".scene")[0];
  scene.setAttribute("preserveAspectRatio", "xMidYMid slice");
  scene.setAttribute("class", "scene " + name);
  scene.setAttribute("aria-hidden", "true");
  byId("line").before(scene);
}

// Full screen. A browser allows it only after a touch, so the page asks for one: large over the waiting picture until it has worked once,
// then only with the button in the bar.
const root = document.documentElement;
const enter = root.requestFullscreen ?? root.webkitRequestFullscreen;
const canFill = !!enter && !!(document.fullscreenEnabled ?? document.webkitFullscreenEnabled);
const appModes = ["fullscreen", "standalone"].map(mode => window.matchMedia("(display-mode: " + mode + ")"));
let wasFull = false;
function showFullscreen() {
  const full = !!(document.fullscreenElement ?? document.webkitFullscreenElement) || !!navigator.standalone || appModes.some(mode => mode.matches);
  wasFull ||= full;
  const inviting = canFill && !wasFull;
  byId("enlarge").hidden = full || !canFill;
  byId("invite").hidden = !inviting;
  // Only Safari on iPhone and iPad knows navigator.standalone, and only there the words of this hint are right.
  byId("install").hidden = full || canFill || !("standalone" in navigator);
  document.body.classList.toggle("inviting", inviting);
}
function fillScreen() {
  Promise.resolve(enter.call(root, {navigationUI: "hide"})).catch(() => {});
  stayAwake();
}
byId("enlarge").onclick = fillScreen;
byId("waiting").onclick = () => { if (canFill && !wasFull) fillScreen(); };
for (const type of ["fullscreenchange", "webkitfullscreenchange"]) document.addEventListener(type, showFullscreen);
for (const mode of appModes) mode.addEventListener?.("change", showFullscreen);
showFullscreen();
if (!byId("install").hidden) {
  // For the home screen. Not in the page for every browser: Chrome on Android would send its content, with the secret address, to a server of Google.
  document.head.append(Object.assign(el("link"), {rel: "manifest", href: location.pathname + "/manifest.webmanifest"}));
}

// The screen stays on while the board is visible. The browser takes the lock back whenever the page is hidden.
let wakeLock = null;
async function stayAwake() {
  if (wakeLock || document.hidden || !navigator.wakeLock) return;
  wakeLock = navigator.wakeLock.request("screen");
  try {
    (await wakeLock).addEventListener("release", () => { wakeLock = null; });
  } catch {
    wakeLock = null;  // Refused, for example with a low battery. The next touch or return asks again.
  }
}
stayAwake();

// The server wants to know whether somebody can see the board, if it says so. An older one would end the connection.
let tell = () => {};
const tellSeen = () => { if (document.body.dataset.seen === "1") tell({seen: document.hidden ? 0 : 1}); };
document.addEventListener("visibilitychange", () => {
  tellSeen();
  stayAwake();
});

const retired = new Set();
let session = null, seq = 0, delay = 500, blankTimer;
function blank() {
  render([{op:"clear"}]);
  seq = 0;
  session = null;
}
function lose() {
  blank();
  document.body.classList.add("lost");
  byId("line").textContent = "Nincs kapcsolat. Mindjárt újra próbálom!";
}
function online(on) {
  byId("status").className = on ? "" : "offline";
  byId("status").replaceChildren(el("span", "", on ? "Kapcsolódva" : "Kapcsolódás…"));
}
function connect() {
  const url = new URL(location.pathname + "/live", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(url);
  const send = control => {
    if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({v:1, ...control}));
  };
  let resuming = true;
  ws.onopen = () => {
    clearTimeout(blankTimer);
    blankTimer = undefined;
    online(true);
    if (document.body.classList.contains("lost")) {
      document.body.classList.remove("lost");
      byId("line").textContent = WAITING;
    }
    chess.online = true;
    tell = send;
    tellSeen();
    send({resume:seq});
  };
  ws.onmessage = event => {
    const frame = JSON.parse(event.data);
    if (frame.v !== 1 || retired.has(frame.session)) return;
    if (session !== frame.session) {
      if (session) retired.add(session);
      blank();
      session = frame.session;
      if (frame.seq !== 1 && frame.ops[0].op !== "clear") {
        resuming = true;
        send({resume:0});
        return;
      }
    }
    if (frame.seq <= seq) {  // Sent again: a tap was refused, or the page is back.
      tellChess();
      return;
    }
    if (frame.seq !== seq + 1 && !(resuming && frame.ops[0].op === "clear")) {
      resuming = true;
      send({resume:seq});
      return;
    }
    resuming = false;
    delay = 500;
    render(frame.ops);
    seq = frame.seq;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (frame.session === session) send({ack:frame.seq});
    }));
  };
  ws.onclose = event => {
    chess.online = false;
    tellChess();
    online(false);
    if (event.code === 4001) blank();
    blankTimer ??= setTimeout(lose, 30000);
    setTimeout(connect, 500 + Math.random() * (Math.min(8000, delay * 2) - 500));
    delay = Math.min(8000, delay * 2);
  };
}
connect();
