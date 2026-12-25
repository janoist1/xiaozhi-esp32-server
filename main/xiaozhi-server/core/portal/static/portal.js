"use strict";

const el = id => document.getElementById(id);
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
const nav = document.querySelector("nav");
const channel = typeof BroadcastChannel === "function" && new BroadcastChannel("mikrobi-portal");
const day = value => new Date(value + "T12:00:00").toLocaleDateString("hu-HU", {month:"short", day:"numeric"});
const number = n => n == null ? "–" : n.toLocaleString("hu-HU");
let timer, current, session, version = 0, page = 1, filters = {};

function make(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function box(cls, ...nodes) {
  const node = make("div", null, cls);
  node.append(...nodes);
  return node;
}

function notify(message) {
  el("notice").textContent = message;
  clearTimeout(timer);
  timer = setTimeout(() => { el("notice").textContent = ""; }, 4000);
}

const reason = error => error instanceof TypeError ? "Nem sikerült kapcsolódni." : error.message;

// Text of the open editors, shown until the parent closes it. It lives only in this page.
function keepDrafts() {
  const forms = Array.from(document.querySelectorAll("#notes form, #profiles form")).filter(form => form.edited);
  for (const form of forms) {
    const lines = Array.from(form.querySelectorAll("input, textarea, select"))
      .filter(node => node.type !== "checkbox" || node.checked)
      .map(node => node.type === "checkbox" ? node.parentNode.textContent :
        node.parentNode.firstChild.textContent + ": " + (node.selectedOptions ? node.selectedOptions[0].textContent : node.value));
    const text = make("textarea", lines.join("\n"));
    text.readOnly = true;
    text.rows = lines.length + 1;
    // With the robot's name: another family's page may be the next one here.
    el("draftList").append(field(el("name").textContent + " · " + (form.dataset.name || form.querySelector("h2").textContent), text));
  }
  if (forms.length) el("drafts").hidden = false;
  return forms.length > 0;
}

function closeDrafts() {
  el("drafts").hidden = true;
  el("draftList").replaceChildren();
}
el("closeDrafts").onclick = closeDrafts;

function named(name) {
  el("name").textContent = name;
  document.title = name + " · Családi oldal";
}

// Removes everything that belongs to the family from the page.
function clear() {
  version++;
  current = session = undefined;
  page = 1;
  filters = {};
  people.clear();
  people.add("Valaki");
  nav.hidden = true;
  named("Mikrobi");
  notify("");
  for (const dialog of document.querySelectorAll("dialog")) dialog.onclose();
  for (const tab of tabs) el(tab.getAttribute("aria-controls")).hidden = true;
  for (const input of el("filters").querySelectorAll("input")) input.value = "";
  for (const id of ["robot", "state", "seen", "summary", "week", "counts", "activities", "ideas", "results", "since", "remembers", "remembered", "latest", "people", "days", "pages", "notes",
    "profiles", "practice", "month", "usageDays", "boardCards", "recordings", "voice", "sessions"]) el(id).replaceChildren();
}

function greet(title, message, ...nodes) {
  el("welcomeTitle").textContent = title;
  el("message").textContent = message;
  el("entrance").replaceChildren(...nodes);
  el("welcome").hidden = false;
}

let unsaid = "";  // Kept until a page has shown it, also when a second change interrupts the first restart.
async function enter(message) {
  unsaid = message || unsaid;
  clear();
  greet("Szervusz!", "Egy pillanat…");
  const request = version + 1;
  await show("overview", true);
  if (!unsaid || request !== version || !current) return;
  notify(unsaid);
  unsaid = "";
}
const replaced = "Közben újra beléptek ebben a böngészőben. Nézd át, melyik Mikrobi oldala ez!";

function ended() {
  if (el("entrance").querySelector("form")) return;
  if (!current) return signIn("");
  const kept = keepDrafts();
  signIn(kept ? "Lejárt a belépésed, de amit írtál, megvan: a belépés alatt találod." :
    "Lejárt a belépésed, kérlek, lépj be újra!");
  el("welcomeTitle").focus();
}

if (channel) channel.onmessage = event => {
  if (event.data === "logout") return ended();
  const message = current && replaced;
  keepDrafts();
  return enter(message);
};
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

// An answer belongs to the session that asked. When the page has another one by then, nothing goes on from it: no question, no repeat, no sign-out.
async function api(path, method = "GET", data = {}, repeated = false) {
  const opened = version, owner = session;
  const options = {method, cache:"no-store", redirect:"error", headers:owner ? {"X-Mikrobi-Session":owner} : {}};
  if (method !== "GET") {
    Object.assign(options.headers, {"Content-Type":"application/json", "X-Mikrobi-Portal":"1"});
    options.body = JSON.stringify(data);
  }
  const response = await fetch("/portal/api/" + path, options);
  const picture = (response.headers.get("Content-Type") || "").startsWith("image/svg");
  const result = await (picture ? response.text() : response.json()).catch(() => { throw new Error("Nem sikerült kapcsolódni."); });
  if (owner && owner !== session) throw new Error("");
  if (response.ok) {
    if (opened === version) session = session || response.headers.get("X-Mikrobi-Session");
    return result;
  }
  const checking = path === "signin" || path === "approve";
  if (response.status === 401 && !checking && path !== "login") {
    ended();
    throw new Error("");  // The sign-in page has said it already.
  }
  if (response.status === 409 && owner) {  // Another tab signed in, perhaps to another family.
    keepDrafts();
    enter(replaced);
    throw new Error("");  // enter() says it, on the new page.
  }
  if (response.status === 403 && result.reason === "approval" && !repeated) {
    await approval(purpose(method, path, data));
    return api(path, method, data, true);
  }
  throw Object.assign(new Error(checking && refusals[response.status] || result.error), {status:response.status});
}

const refusals = {
  401:"A kód vagy a szám nem jó, vagy a szám már lejárt. Kérj újat Mikrobitól!",
  429:"Túl sok próbálkozás volt. Várj tíz percet, aztán kérj új számot Mikrobitól!"
};

function purpose(method, path, data) {
  if (path === "history") return data.id ? "Beszélgetés törlése" :
    data.date ? "Egy nap beszélgetéseinek törlése" : "Összes beszélgetés törlése";
  return {
    "PUT memories":"Emlék mentése", "DELETE memories":"Emlék törlése", "PUT memories/state":"Emlék módosítása",
    "PUT children":"Gyerekprofil mentése", "DELETE children":"Gyerekprofil törlése",
    "DELETE progress":"Gyakorlás törlése", "GET board":"Tábla megnyitása",
    "POST board/create":"Táblalink készítése", "POST board/rotate":"Új táblalink készítése"
  }[method + " " + path] || "Engedély kérése";
}

const digits = text => text.replace(/\D/g, "");
const secrets = {
  code:{label:"Családi kód", hint:"Nyolc betű és szám, például K7M2-QX9R. Attól kapod, aki Mikrobit beállította.",
    clean:text => text.toUpperCase().replace(/[^A-Z0-9]/g, ""), min:8, max:8, size:4, gap:"-",
    missing:"A családi kód nyolc betűből és számból áll.",
    options:{autocomplete:"on", autocapitalize:"characters", spellcheck:false}},
  number:{label:"Belépő szám", hint:"Négy számjegy, ezt mondja Mikrobi.", clean:digits, min:4, max:4, size:2, gap:" ",
    missing:"A belépő szám négy számjegyből áll.", options:{inputMode:"numeric", autocomplete:"one-time-code"}},
  pin:{label:"Szülői PIN", hint:"A család saját, titkos száma.", clean:digits, min:6, max:12, size:12, gap:"",
    missing:"A szülői PIN legalább hat számjegy.", options:{type:"password", inputMode:"numeric", autocomplete:"off"}}
};

// Groups the characters while typing. The caret stays after the same character, and
// deleting a separator deletes the character next to it.
function grouped(input, {clean, max, size, gap}) {
  let last = "";
  const tidy = event => {
    if (event.isComposing) return;
    let at = clean(input.value.slice(0, input.selectionStart)).length;
    let text = clean(input.value);
    if (text === last && event.inputType === "deleteContentBackward" && at) text = text.slice(0, --at) + text.slice(at + 1);
    else if (text === last && event.inputType === "deleteContentForward") text = text.slice(0, at) + text.slice(at + 1);
    last = text = text.slice(0, max);
    const value = (text.match(new RegExp(".{1," + size + "}", "g")) || []).join(gap);
    if (value === input.value) return;
    input.value = value;
    at = Math.min(at, text.length);
    at += Math.floor(Math.max(at - 1, 0) / size) * gap.length;
    if (document.activeElement === input) input.setSelectionRange(at, at);
  };
  for (const type of ["input", "compositionend", "change"]) input.addEventListener(type, tidy);
}

// The family code says which robot it is and lets nobody in without a number, so this browser may keep it.
const CODE = "mikrobi-family-code";
function keptCode(value) {
  try {
    if (value) localStorage.setItem(CODE, value);
    return localStorage.getItem(CODE) || "";
  } catch { return ""; }  // Storage is switched off: then it is typed again.
}

function secretForm(names, label, send, ...buttons) {
  const form = make("form", null, "access");
  form.noValidate = true;
  const problem = make("p", null, "problem");
  problem.setAttribute("role", "alert");
  const inputs = names.map(name => {
    const kind = secrets[name];
    const input = Object.assign(make("input"), {name, required:true, ...kind.options});
    const hint = make("small", kind.hint);
    hint.id = "hint-" + name;
    input.setAttribute("aria-describedby", hint.id);
    grouped(input, kind);
    if (name === "code" && (input.value = keptCode())) input.dispatchEvent(new Event("change"));
    form.append(box("", field(kind.label, input), hint));
    return input;
  });
  const submit = make("button", label, "primary");
  form.append(problem, box("actions", submit, ...buttons));
  form.onsubmit = async event => {
    event.preventDefault();
    problem.textContent = "";
    const body = {};
    let wrong;
    for (const input of inputs) {
      const {clean, min} = secrets[input.name];
      body[input.name] = clean(input.value);
      const short = body[input.name].length < min;
      input.setAttribute("aria-invalid", String(short));
      if (short && !wrong) wrong = input;
    }
    if (wrong) {
      problem.textContent = secrets[wrong.name].missing;
      return wrong.focus();
    }
    submit.disabled = true;
    try { await send(body); }
    catch (error) {
      problem.textContent = reason(error);
      if (form.isConnected) form.elements.number.focus();
    } finally { submit.disabled = false; }
  };
  return form;
}

function steps(...lines) {
  const list = make("ol", null, "steps");
  list.append(...lines.map(line => make("li", line)));
  return list;
}

const warning = () => make("p", "Telefonon senkinek ne olvasd fel a számot! Akkor se, ha azt mondja, hogy segíteni akar.", "warning");

async function signIn(message) {
  clear();
  unsaid = "";
  const request = version;
  greet("Belépés", message);
  try {
    const {enabled, pin} = await api("signin");
    if (request !== version) return;
    if (!enabled) return greet("Belépés", (message +
      " Kóddal most nem lehet belépni. Kérj belépési linket attól, aki Mikrobit beállította!").trim());
    greet("Belépés", message,
      steps("Mondd Mikrobinak: „Szülői belépés”.", "Mikrobi mond egy számot, és ki is írja.",
        "Írd be ide három percen belül!"), warning(),
      secretForm(pin ? ["code", "number", "pin"] : ["code", "number"], "Belépés", async body => {
        await api("signin", "POST", body);
        keptCode(body.code);
        if (channel) channel.postMessage("login");
        history.replaceState(null, "", "/portal");
        await enter();
      }));
  } catch (error) {
    if (request === version)
      greet("Belépés", (message + " " + reason(error)).trim(), button("Próbáld újra", () => signIn(message), "primary"));
  }
}

async function approval(label) {
  const {enabled, pin} = await api("signin");
  if (!enabled) throw new Error("Ehhez most nem lehet engedélyt kérni. Lépj be újra egy új belépési linkkel!");
  let finish;
  const answer = new Promise(resolve => { finish = resolve; });
  const dialog = make("dialog", null, "card");
  const heading = make("h2", label);
  heading.id = "approvalTitle";
  heading.tabIndex = -1;
  heading.autofocus = true;  // Not the field: a phone's keyboard would cover what to do.
  dialog.setAttribute("aria-labelledby", heading.id);
  const cancel = make("button", "Mégse");
  cancel.type = "button";
  cancel.onclick = () => finish(false);
  dialog.append(heading, make("p", "Ehhez új szám kell Mikrobitól. Ha beírtad, magától folytatjuk."),
    steps("Mondd Mikrobinak: „Szülői belépés”.", "Írd be a számot, amit mond!"), warning(),
    secretForm(pin ? ["number", "pin"] : ["number"], "Engedélyezem", async body => {
      try { await api("approve", "POST", body); }
      catch (error) {
        // A wrong number and an ended session get the same status: ask which one it was.
        if (error.status === 401) await api("sessions").catch(() => {});
        throw error;
      }
      finish(true);
    }, cancel));
  document.body.append(dialog);
  dialog.onclose = () => finish(false);  // Escape, or the session has ended.
  dialog.showModal();
  const approved = await answer;
  dialog.close();
  dialog.remove();
  if (!approved) throw new Error(current ? "Rendben, nem változott semmi." : "");
}

function action(node, fn) {
  return async event => {
    event.preventDefault();
    node.disabled = true;
    try { await fn(); }
    catch (error) { if (reason(error)) notify(reason(error)); }  // Nothing to say: the page has said it, leave that standing.
    finally {
      node.disabled = false;
      if (document.activeElement === document.body && node.isConnected) node.focus();
    }
  };
}

function button(label, fn, cls) {
  const node = make("button", label, cls);
  node.type = "button";
  node.onclick = action(node, fn);
  return node;
}

async function change(path, method, data, message) {
  const panel = current;
  await api(path, method, data);
  if (current === panel) await show(panel);
  notify(message);
}

function remove(label, question, path, body) {
  return button(label, () => {
    if (confirm(question)) return change(path, "DELETE", body, "Törölve.");
  }, "danger");
}

function metric(value, label) {
  const node = make("div", number(value) + " ", "big");
  node.append(make("span", label));
  return node;
}

const lasting = n => n < 60 ? n + " perc" : Math.floor(n / 60) + " óra" + (n % 60 ? " " + n % 60 + " perc" : "");

function time(minutes, label) {
  const node = make("div", lasting(minutes) + " ", "big");
  node.append(make("span", label));
  return node;
}

function shape(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text != null) node.textContent = text;
  return node;
}

// Minutes of each day. The values stand above the columns, so nothing needs to be pointed at.
function columns(days) {
  const step = 46, high = 90, foot = 118, most = Math.max(...days.map(d => d.minutes), 1);
  const picture = shape("svg", {viewBox:`0 0 ${step * days.length} 142`, role:"img", class:"columns",
    "aria-label":"Percek naponta: " + days.map(d => day(d.date) + " " + d.minutes).join(", ")});
  picture.append(shape("line", {x1:0, x2:step * days.length, y1:foot, y2:foot, class:"base"}));
  days.forEach((d, i) => {
    const middle = step * (i + .5), height = d.minutes && Math.max(4, high * d.minutes / most), last = i === days.length - 1;
    const r = Math.min(4, height);
    if (height) picture.append(shape("path", {class:last ? "bar today" : "bar",
      d:`M${middle - 12} ${foot}v${r - height}q0 ${-r} ${r} ${-r}h${24 - 2 * r}q${r} 0 ${r} ${r}V${foot}z`}));
    picture.append(shape("text", {x:middle, y:foot - height - 6, class:"value"}, d.minutes || "–"),
      shape("text", {x:middle, y:foot + 18}, last ? "ma" : new Date(d.date + "T12:00:00").toLocaleDateString("hu-HU", {weekday:"short"})));
  });
  return picture;
}

let spans;
function span(name) {
  for (const [id, value] of [["spanWeek", "week"], ["spanEver", "ever"]]) el(id).setAttribute("aria-pressed", String(value === name));
  const rows = spans[name], most = Math.max(...rows.map(row => row.minutes), 1);
  el("activities").replaceChildren(...rows.map(row => {
    const bar = shape("svg", {viewBox:"0 0 100 10", preserveAspectRatio:"none", "aria-hidden":"true"});
    bar.append(shape("rect", {width:Math.max(1, 100 * row.minutes / most), height:10, class:"bar"}));
    return box("activity", make("span", row.name), make("strong", lasting(row.minutes)), bar);
  }));
  if (!rows.length) el("activities").textContent = "Ebben az időszakban nem beszélgettetek.";
}
el("spanWeek").onclick = () => span("week");
el("spanEver").onclick = () => span("ever");

function remembers(memory) {
  const parts = [];
  if (memory.pinned) parts.push(memory.pinned + " olyan, amit sosem felejt el");
  if (memory.short) parts.push(memory.short + " régebbi, amiből már csak a lényeg maradt");
  el("remembers").textContent = memory.count ? memory.count + " emléke van rólatok" + (parts.length ? ", köztük " + parts.join(" és ") : "") + "." +
    (memory.tidied ? " Legutóbb rendezte őket: " + memory.tidied.split(" – ").pop().replace(/\.$/, "") + "." : "") :
    "Még nincs emléke. A nap beszélgetéseiből éjfél után készülnek.";
  el("remembered").replaceChildren(...memory.latest.map(note => box("entry", make("small", note.when), make("div", note.text))));
}

function overview(data) {
  named(data.name);
  el("robot").textContent = data.name;
  el("state").textContent = {talking:"Beszélget", idle:"Alszik", offline:"Nincs kapcsolat"}[data.state];
  const last = data.last_seen ? " Legutóbb elérhető · " + day(data.last_seen.slice(0,10)) +
    " " + data.last_seen.slice(11,16) : "";
  el("seen").textContent = data.state === "talking" ? "Éppen beszélget veletek." :
    (data.state === "idle" ? "Várja az ébresztőszót." : "Most nem érhető el.") + last;
  const {activity} = data;
  el("summary").replaceChildren(time(activity.together, "együtt"), time(activity.days[activity.days.length - 1].minutes, "ebből ma"));
  el("week").replaceChildren(columns(activity.days));
  spans = activity;
  span("week");
  el("ideas").replaceChildren(...activity.ideas.map(idea =>
    box("entry", make("small", idea.name + (idea.fresh ? " · még nem volt" : "")), make("h3", "„Mikrobi, " + idea.say[0].toLowerCase() + idea.say.slice(1) + "”"))));
  el("soFar").hidden = !activity.results.length;
  el("results").replaceChildren(...activity.results.map(row =>
    box("result", make("strong", number(row.count)), make("span", row.name + (row.more ? ", " + row.more : "")))));
  el("since").textContent = activity.since ? day(activity.since) + " óta, a mentett beszélgetések alapján." : "";
  remembers(data.memory);
  for (const child of data.children) people.add(child.name);
  // Without voice recognition nobody is told apart: a row of zeros would say that they were not there.
  el("counts").replaceChildren(...data.children.filter(c => c.turns).map(c =>
    box("entry line", make("strong", c.name), make("span", "ma " + c.turns + " megszólalás"))));
  el("latest").replaceChildren(...data.latest.map(r =>
    box("entry", make("small", r.person + " · " + day(r.date) + " " + r.time), make("h3", r.topic))));
  if (!data.latest.length) el("latest").textContent = "Nincs mentett beszélgetés.";
}

const people = new Set(["Valaki"]);
function conversations({items, more}) {
  if (!items.length && page > 1) return move(page - 1);
  const days = el("days");
  days.replaceChildren();
  let date, card;
  for (const r of items) {
    people.add(r.person);
    if (date !== r.date) {
      date = r.date;
      card = box("card");
      days.append(box("line day", make("h2", date.replaceAll("-", ". ") + "."),
        remove("Nap törlése", "Törlöd az egész nap összes beszélgetését?", "history", {date})), card);
    }
    const detail = make("details");
    detail.append(make("summary", r.person + " · " + r.time + " · " + r.user),
      make("p", "Mikrobi – " + r.assistant));
    card.append(box("entry line", detail,
      remove("Törlés", "Törlöd ezt a fordulót?", "history", {date, id:r.id})));
  }
  el("people").replaceChildren(...Array.from(people, name => make("option", name)));
  if (!items.length) days.append(make("p", "Nincs ilyen beszélgetés.", "day"));
  const pages = el("pages");
  pages.replaceChildren();
  if (page > 1) pages.append(button("← Újabbak", () => move(page - 1)));
  if (more) pages.append(button("Régebbiek →", () => move(page + 1)));
}

function move(next) {
  page = next;
  return show("history", true);
}

el("filters").onsubmit = action(el("filters").querySelector("button"), () => {
  filters = Object.fromEntries(new FormData(el("filters")));
  return move(1);
});
el("filters").onreset = () => { filters = {}; move(1); };
el("erase").onclick = action(el("erase"), () => {
  if (prompt("Minden nap összes beszélgetését törlöd. Megerősítéshez írd be a TÖRLÉS szót!") !== "TÖRLÉS") return;
  page = 1;
  people.clear();
  people.add("Valaki");
  return change("history", "DELETE", {confirm:"TÖRLÉS"}, "Beszélgetések törölve.");
});

function field(label, node) {
  const wrapper = make("label", label);
  wrapper.append(node);
  return wrapper;
}

function folded(label, ...nodes) {
  const node = make("details");
  node.append(make("summary", label), ...nodes);
  return node;
}

function memories({groups, notes, log}) {
  el("notes").replaceChildren();
  if (!notes.length) el("notes").append(make("p", "Még nincs emlék. A nap beszélgetéseiből éjfél után készülnek."));
  for (const [group, [name, hint]] of Object.entries(groups)) {
    const cards = notes.filter(note => note.group === group).map(note => memory(note, group));
    if (!cards.length) continue;
    const list = box("two", ...cards);
    el("notes").append(group === "silent" ? folded(name + " (" + cards.length + ")", make("p", hint), list) :
      box("day", make("h2", name), make("p", hint)), ...(group === "silent" ? [] : [list]));
  }
  if (log.length) el("notes").append(folded("Mikor rövidítette az emlékeit?",
    ...log.map(entry => box("entry", make("small", entry.when), make("div", entry.text)))));
}

function memory(note, group) {
  const marks = box("line", make("small", note.when));
  if (note.pinned) marks.append(make("span", "Nem felejti el", "tag"));
  if (group !== "silent" && !(note.pinned && note.used)) marks.append(make("span", note.used ? "Eszébe juthat" : "Most nem jut eszébe", note.used ? "tag" : "tag pale"));
  const card = box("card memory", marks, make("div", note.text));
  if (note.note) card.append(make("small", note.note));
  const mark = (label, action, message) => button(label, () => change("memories/state", "PUT", {id:note.id, action}, message));
  if (note.sources.length) card.append(folded("Ebből lett (" + note.sources.length + ")",
    ...note.sources.map(source => box("entry", make("small", source.date), make("div", source.text))),
    button("Eredetik visszaállítása", () => {
      if (confirm("A rövid emlék helyett újra az eredetiek lesznek meg. Ezeket már nem rövidíti le. Folytatod?"))
        return change("memories/state", "PUT", {id:note.id, action:"restore"}, "Az eredetik visszakerültek.");
    })));
  const form = make("form");
  form.dataset.name = "Emlék";
  const text = make("textarea", note.text);
  text.required = true;
  text.maxLength = 160;
  const save = make("button", "Mentés", "primary");
  form.append(field("Emlék szerkesztése", text), box("actions", save,
    ...(group === "silent" ? [mark("Hozza szóba újra", "back", "Újra szóba hozhatja.")] :
      [note.pinned ? mark("Halványulhat", "unpin", "Idővel halványulhat.") : mark("Ne felejtse el", "pin", "Nem felejti el."),
        mark("Felejtse el", "quiet", "Többé nem hozza szóba.")]),
    remove("Törlés", note.sources.length ? "Törlöd ezt az emléket és azokat is, amelyekből készült? Nem hozható vissza." :
      "Törlöd ezt az emléket? Nem hozható vissza.", "memories", {id:note.id})));
  form.oninput = () => { form.edited = true; };
  form.onsubmit = action(save, () => change("memories", "PUT", {id:note.id, text:text.value}, "Emlék mentve."));
  card.append(folded("Módosítás", form));
  return card;
}

function choice(items, selected) {
  const select = make("select");
  for (const [value, label] of items) {
    const option = make("option", label);
    option.value = value;
    option.selected = value === selected;
    select.append(option);
  }
  return select;
}

function check(label, checked, value) {
  const input = make("input");
  input.type = "checkbox";
  input.checked = checked;
  input.value = value;
  const wrapper = make("label", null, "check");
  wrapper.append(input, make("span", label));
  return wrapper;
}

function profile(child, data) {
  const form = make("form", null, "card");
  const name = make("input");
  name.required = true;
  name.maxLength = 40;
  name.value = child.name || "";
  form.append(make("h2", child.name || "Új gyerekprofil"), field("Név", name));
  if (!child.name && data.names.length) {
    form.append(box("actions suggestions", ...data.names.map(person => button(person, () => {
      name.value = person;
      form.edited = true;
      name.focus();
    }))));
  }
  const grades = [["", "Nincs megadva"]];
  for (let i = 1; i <= 10; i++) grades.push([i, i + ". osztály"]);
  const grade = choice(grades, child.grade);
  const homework = choice([["explain","Először magyaráz"], ["answers","Megmondhatja a választ"],
    ["hints","Csak rávezet"]], child.homework);
  const subjects = make("fieldset");
  subjects.append(make("legend", "Kedvenc tantárgyak"));
  for (const [key, label] of Object.entries(data.subjects))
    subjects.append(check(label, child.subjects?.includes(key), key));
  const enabled = check("Tanulási mód", child.enabled !== false, "on");
  const save = make("button", "Profil mentése", "primary");
  const actions = box("actions", save);
  if (child.name) actions.append(remove("Profil törlése", "Törlöd a profilt a gyakorlásokkal együtt?",
    "children", {name:child.name}));
  form.append(field("Évfolyam", grade), subjects, enabled, field("Házi feladat", homework), actions);
  form.oninput = () => { form.edited = true; };
  form.onsubmit = action(save, () => change("children", "PUT", {
    original:child.name, name:name.value, grade:Number(grade.value) || null, enabled:enabled.firstChild.checked,
    subjects:Array.from(subjects.querySelectorAll("input:checked"), node => node.value), homework:homework.value
  }, "Profil mentve."));
  return form;
}

function kids(data) {
  el("profiles").replaceChildren(...data.children.map(child => profile(child, data)), profile({}, data));
  const statuses = {new:"Ismerkedtünk vele", practice:"Még gyakoroljuk", good:"Jól megy"};
  const practice = el("practice");
  practice.replaceChildren();
  if (!data.progress.length) practice.textContent = "Még nincs feljegyzett gyakorlás.";
  for (const item of data.progress) {
    practice.append(box("entry line", box("", make("small", (item.child || "Valaki") + " · " + day(item.day)),
      make("h3", item.topic)), make("span", statuses[item.status], "tag"),
      remove("Törlés", "Törlöd ezt a gyakorlást?", "progress", {id:item.id})));
  }
}

function usage(data) {
  const labels = {together:"perc együtt", minutes:"perc beszéd", turns:"megszólalás"};
  el("month").replaceChildren(...Object.entries(labels).map(([k, label]) => metric(data.month[k], label)));
  el("usageDays").replaceChildren(...data.days.map(row => box("entry", make("strong", day(row.date)),
    ...Object.entries(labels).map(([k, label]) => box("metric", make("span", number(row[k])), make("small", label))))));
}

function board({url}) {
  const cards = el("boardCards");
  const main = box("card");
  cards.replaceChildren(main);
  if (url) {
    const link = make("a", "Tábla megnyitása ↗", "button primary");
    link.href = url;
    link.target = "_blank";
    link.rel = "noreferrer";
    main.append(make("h2", "Mit kérjetek?"),
      make("p", "„Mikrobi, rajzolj egy űrhajót!” · „Mutasd meg, mennyi egy negyed!” · „Sakkozzunk!”"), link, make("p", url),
      make("p", "A linkkel bárki láthatja a táblát. Csak a családdal oszd meg!"));
    const qr = box("qr");
    const hint = make("p", "Olvasd be a QR-kódot, vagy küldd át a linket a másik eszközre.");
    // Not an <img>: that cannot name the session, and would show another family's code after a sign-in in another tab.
    api("board/qr").then(text => {
      if (typeof text !== "string") throw new Error("");  // The link has gone since.
      const svg = document.importNode(new DOMParser().parseFromString(text, "image/svg+xml").documentElement, true);
      svg.setAttribute("viewBox", `0 0 ${parseInt(svg.getAttribute("width"))} ${parseInt(svg.getAttribute("height"))}`);
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", "A tábla QR-kódja");
      qr.append(svg);
    }).catch(() => {
      qr.hidden = true;
      hint.textContent = "Küldd át a linket a másik eszközre.";
    });
    cards.append(box("card", make("h2", "Másik eszközön"), qr, hint));
    main.append(button("Új link készítése", () => {
      if (confirm("A régi link nem fog működni, és a nézők lekapcsolódnak. Folytatod?"))
        return change("board/rotate", "POST", {}, "Elkészült az új link.");
    }));
  } else {
    main.append(make("h2", "Még nincs link a táblához"),
      make("p", "Készíts egyet, és nyisd meg azon az eszközön, amelyen nézni szeretnétek!"),
      button("Link készítése", () => change("board/create", "POST", {}, "Elkészült a link."), "primary"));
  }
}

function moment(value) {
  return new Date(typeof value === "number" ? value * 1000 : value).toLocaleString("hu-HU",
    {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit"});
}

function settings(data) {
  el("recordings").textContent = data.recordings ? "Mikrobi a mondataitok hangfelvételét is megőrzi. Ha törölsz egy beszélgetést, a hozzá tartozó felvétel is törlődik." : "";
  el("voice").textContent = "Hangfelismerés " + (data.voice ? "bekapcsolva." : "kikapcsolva.");
  el("sessions").replaceChildren(...data.sessions.map(item => {
    const about = box("", make("h3", item.name), make("small", "Belépett: " + moment(item.started)),
      make("small", "Utoljára használva: " + moment(item.last_used)));
    if (item.current) return box("entry line session", about, make("span", "Ez a készülék", "tag"));
    const end = button("Kijelentkeztetés", () => {
      if (confirm("Kijelentkezteted ezt a készüléket: " + item.name + "?"))
        return change("sessions", "DELETE", {id:item.id}, "Kijelentkeztetve.");
    });
    end.setAttribute("aria-label", "Kijelentkeztetés: " + item.name);
    return box("entry line session", about, end);
  }));
}

async function logout(everywhere) {
  if (everywhere && !confirm("Minden készüléket kijelentkeztetsz, ezt is? A belépési linkek is lejárnak.")) return;
  await api(everywhere ? "logout-all" : "logout", "POST");
  if (channel) channel.postMessage("logout");
  closeDrafts();
  signIn("Kijelentkeztél.");
  el("welcomeTitle").focus();
}
el("logout").onclick = action(el("logout"), () => logout(false));
el("logoutAll").onclick = action(el("logoutAll"), () => logout(true));

const panels = {overview, history:conversations, memory:memories, kids, usage, board, settings};
async function show(panel, focus = false) {
  const request = ++version;
  const tab = el("tab-" + panel);
  try {
    const data = panel === "history" ? await api("history/search", "POST", {...filters, page}) :
      panel === "settings" ? {...await api("settings"), ...await api("sessions")} :
      await api(({kids:"children", memory:"memories"})[panel] || panel);
    if (request !== version) return;
    current = panel;
    panels[panel](data);
    el("welcome").hidden = true;
    nav.hidden = false;
    for (const item of tabs) {
      const active = item === tab;
      item.setAttribute("aria-selected", String(active));
      item.tabIndex = active ? 0 : -1;
      el(item.getAttribute("aria-controls")).hidden = !active;
    }
    if (focus) tab.focus();
  } catch (error) {
    if (request === version) {
      if (!current) el("message").textContent = reason(error);
      else notify(reason(error));
    }
  }
}

tabs.forEach((tab, index) => {
  const panel = tab.getAttribute("aria-controls");
  tab.id = "tab-" + panel;
  el(panel).setAttribute("aria-labelledby", tab.id);
  tab.onclick = () => show(panel, true);
  tab.onkeydown = event => {
    const next = {ArrowRight:index+1, ArrowLeft:index-1, Home:0, End:tabs.length-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    tabs[(next + tabs.length) % tabs.length].click();
  };
});
document.querySelectorAll("[data-go]").forEach(node => { node.onclick = () => show(node.dataset.go, true); });

async function start() {
  if (location.pathname === "/portal/login" && location.hash) {
    const token = location.hash.slice(1);
    history.replaceState(null, "", "/portal");
    try {
      await api("login", "POST", {token});
      if (channel) channel.postMessage("login");
    } catch (error) {
      return signIn(error instanceof TypeError ? "Nem sikerült belépni." : error.message);
    }
  }
  await show("overview");
}
start();
