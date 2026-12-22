"use strict";

const el = id => document.getElementById(id);
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
const nav = document.querySelector("nav");
const channel = typeof BroadcastChannel === "function" && new BroadcastChannel("mikrobi-portal");
const day = value => new Date(value + "T12:00:00").toLocaleDateString("hu-HU", {month:"short", day:"numeric"});
const number = n => n == null ? "–" : n.toLocaleString("hu-HU");
let timer, current, version = 0, page = 1, filters = {};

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

function signedOut(message) {
  version++;
  nav.hidden = true;
  el("message").textContent = message;
  el("welcome").hidden = false;
  document.querySelector("main").replaceChildren(el("welcome"));
}

if (channel) channel.onmessage = () => location.reload();
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

async function api(path, method = "GET", data = {}) {
  const options = {method, cache:"no-store", redirect:"error"};
  if (method !== "GET") {
    options.headers = {"Content-Type":"application/json", "X-Mikrobi-Portal":"1"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch("/portal/api/" + path, options);
  const result = await response.json().catch(() => { throw new Error("Nem sikerült kapcsolódni."); });
  if (response.status === 401) signedOut("Kérj új belépési linket a családi oldalhoz!");
  if (!response.ok) throw new Error(result.error);
  return result;
}

function action(node, fn) {
  return async event => {
    event.preventDefault();
    node.disabled = true;
    try { await fn(); }
    catch (error) { notify(error instanceof TypeError ? "Nem sikerült kapcsolódni." : error.message); }
    finally { node.disabled = false; }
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

function overview(data) {
  el("robot").textContent = data.name;
  el("state").textContent = {talking:"Beszélget", idle:"Alszik", offline:"Nincs kapcsolat"}[data.state];
  const last = data.last_seen ? " Legutóbb elérhető · " + day(data.last_seen.slice(0,10)) +
    " " + data.last_seen.slice(11,16) : "";
  el("seen").textContent = data.state === "talking" ? "Éppen beszélget veletek." :
    (data.state === "idle" ? "Várja az ébresztőszót." : "Most nem érhető el.") + last;
  el("summary").replaceChildren(metric(data.turns, "forduló"));
  if (data.minutes != null) el("summary").prepend(metric(data.minutes, "perc"));
  for (const child of data.children) people.add(child.name);
  el("counts").replaceChildren(...data.children.map(c =>
    box("entry line", make("strong", c.name), make("span", c.turns + " forduló"))));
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

function memories(notes) {
  el("notes").replaceChildren();
  if (!notes.length) el("notes").textContent = "Nincs mentett emlék.";
  for (const note of notes) {
    const form = make("form", null, "card");
    const text = make("textarea", note.text);
    text.required = true;
    text.maxLength = 160;
    const save = make("button", "Mentés", "primary");
    form.append(make("h2", day(note.date)), field("Emlék szerkesztése", text),
      box("actions", save, remove("Törlés", "Törlöd ezt az emléket?", "memories", {id:note.id})));
    form.onsubmit = action(save, () =>
      change("memories", "PUT", {id:note.id, text:text.value}, "Emlék mentve."));
    el("notes").append(form);
  }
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
  const labels = {turns:"forduló", minutes:"perc beszéd", llm_calls:"MI-kérés", characters:"kimondott karakter"};
  el("month").replaceChildren(...Object.entries(labels).map(([k, label]) => metric(data.month[k], label)));
  el("usageDays").replaceChildren(...data.days.map(row => box("entry", make("strong", day(row.date)),
    ...Object.entries(labels).map(([k, label]) => box("metric", make("span", number(row[k])), make("small", label))))));
}

function board({url, rotate}) {
  const cards = el("boardCards");
  const main = box("card");
  cards.replaceChildren(main);
  if (url) {
    const link = make("a", "Tábla megnyitása ↗", "button primary");
    link.href = url;
    link.target = "_blank";
    link.rel = "noreferrer";
    main.append(make("h2", "Próbáljátok ki a pizzás feladatot!"),
      make("p", "„Mikrobi, mutasd meg, mennyi egy negyed!”"), link, make("p", url),
      make("p", "A linkkel bárki láthatja a táblát. Csak a családdal oszd meg!"));
    const qr = make("img", null, "qr");
    qr.alt = "A tábla QR-kódja";
    const hint = make("p", "Olvasd be a QR-kódot, vagy küldd át a linket a másik eszközre.");
    qr.onerror = () => {
      qr.hidden = true;
      hint.textContent = "Küldd át a linket a másik eszközre.";
    };
    qr.src = "/portal/api/board/qr";
    cards.append(box("card", make("h2", "Másik eszközön"), qr, hint));
  } else main.append(make("p", "A tábla most nem érhető el."));
  if (url || rotate) main.append(button("Új link készítése", () => {
    if (confirm("A régi link nem fog működni, és a nézők lekapcsolódnak. Folytatod?"))
      return change("board/rotate", "POST", {}, "Elkészült az új link.");
  }));
}

function settings(data) {
  el("voice").textContent = "Hangfelismerés " + (data.voice ? "bekapcsolva." : "kikapcsolva.");
}

async function logout(everywhere) {
  if (everywhere && !confirm("Mindenkit kijelentkeztetsz? A belépési linkek is lejárnak.")) return;
  await api(everywhere ? "logout-all" : "logout", "POST");
  if (channel) channel.postMessage("logout");
  signedOut("Kijelentkeztél. A következő belépéshez kérj új linket!");
}
el("logout").onclick = action(el("logout"), () => logout(false));
el("logoutAll").onclick = action(el("logoutAll"), () => logout(true));

const panels = {overview, history:conversations, memory:memories, kids, usage, board, settings};
async function show(panel, focus = false) {
  const request = ++version;
  const tab = el("tab-" + panel);
  try {
    const data = panel === "history" ? await api("history/search", "POST", {...filters, page}) :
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
      const message = error instanceof TypeError ? "Nem sikerült kapcsolódni." : error.message;
      if (!current) el("message").textContent = message;
      else notify(message);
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
      el("message").textContent = error instanceof TypeError ? "Nem sikerült belépni." : error.message;
      return;
    }
  }
  await show("overview");
}
start();
