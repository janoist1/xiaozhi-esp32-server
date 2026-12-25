"use strict";

function currentScope() {
  return new URLSearchParams(location.search).get("scope") ?? "legacy";
}
function scoped(path) {
  const scope = currentScope();
  if (scope === "legacy") return path;
  return path + (path.includes("?") ? "&" : "?") + new URLSearchParams({scope});
}
const page = document.querySelector("#page");
const statusLine = document.querySelector("#status");
const nav = document.querySelector("nav");
const tabs = [
  ["Áttekintés", overview], ["Robot", robotPage], ["Előzmények", historyPage], ["Prompt", promptPage], ["Emlékek", memories],
  ["Család", family], ["Hangok", voices], ["Hangolás", tuning], ["Beszédvég", turnEndPage], ["Fonal", threadPage], ["Fogyasztás", usagePage], ["Mese", story], ["Gyerekmódok", kidsPage], ["Eszközök (HA)", home], ["Táska", bag],
  ["Tábla", boards], ["Rajzok", drawings], ["Napló", logs], ["Beállítások", settings]
];
let active = 0, generation = 0, interval;
const filters = {};
const previewUrls = new Set();
let selectedHousehold;

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}
const row = (...items) => el("div", "row", ...items);
const card = (...items) => el("article", "", ...items);
const small = text => el("small", "", text);
const title = text => el("h2", "", text);
const badge = (text, off = false) => el("span", off ? "badge off" : "badge", text);
const pretty = data => el("pre", "", JSON.stringify(data, null, 2));
const when = ts => ts ? String(ts).slice(0, 19).replace("T", " ") : "–";
const empty = () => small("Nincs megjeleníthető adat.");
const field = (label, control) => el("label", "", label, control);
function input(type, value = "", options = {}) {
  return Object.assign(el("input"), {type, value}, options);
}
function select(items, value) {
  const control = el("select");
  for (const [id, label] of items) control.add(new Option(label, id));
  if (value !== undefined) control.value = value;
  return control;
}
function button(label, fn, cls) {
  const b = el("button", cls, label);
  b.type = "button";
  b.onclick = async () => {
    b.disabled = true;
    statusLine.textContent = "";
    try { await fn(); } catch (error) { showError(error); }
    finally { b.disabled = false; }
  };
  return b;
}
function showError(error) {
  statusLine.textContent = error.message || "A művelet nem sikerült.";
}
async function api(path, method = "GET", data, asBlob = false) {
  const opts = {method, cache: "no-store"};
  if (data) {
    opts.headers = {"Content-Type": "application/json", "X-Robi-Admin": "1"};
    opts.body = JSON.stringify(data);
  }
  const response = await fetch("api/" + (path === "scopes" ? path : scoped(path)), opts);
  if (!response.ok) {
    const message = await response.json().catch(() => ({}));
    throw new Error(message.error || "A kérés sikertelen (" + response.status + ").");
  }
  return asBlob ? response.blob() : response.json();
}
async function change(path, method, data) {
  const current = generation;
  await api(path, method, data);
  if (current === generation) await refresh();
}
function remove(label, question, path, body) {
  return button(label, () => {
    if (confirm(question)) return change(path, "DELETE", body);
  }, "danger");
}
async function refresh() {
  clearInterval(interval);
  for (const url of previewUrls) URL.revokeObjectURL(url);
  previewUrls.clear();
  const current = ++generation;
  document.querySelector("h1").textContent = tabs[active][0];
  [...nav.children].forEach((b, i) => {
    if (active === i) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  const view = el("div", "stack");
  page.replaceChildren(view);
  statusLine.textContent = "Betöltés…";
  try {
    await tabs[active][1](view);
    if (current === generation) statusLine.textContent = "";
  } catch (error) {
    if (current === generation) showError(error);
  }
}

function latency(values = {}) {
  const labels = {eot: "Beszédvég", asr: "Felismerés", llm_start: "Modellindítás",
    first_token: "Első szó", first_seg: "Szövegrész", first_pcm: "Hang", first_opus: "Kódolás"};
  const parts = Object.entries(labels).filter(([k]) => values[k] != null)
    .map(([k, label]) => label + " " + Math.round(values[k] * 1000) + " ms");
  const box = row();
  if (values.total != null) {
    const progress = Object.assign(el("progress"), {max: Math.max(5, values.total), value: values.total});
    box.append(progress, badge(values.total.toFixed(2) + " s"));
  }
  box.append(small(parts.join(" · ") || "Nincs részletes időmérés."));
  return box;
}

async function boards(view) {
  const devices = await api("boards");
  view.append(small("A link birtokában bárki láthatja a táblát. Csak a családdal oszd meg!"));
  if (!devices.length) view.append(empty());
  for (const {device, name, url, qr, hint, rotate} of devices) {
    if (!url && !rotate) {
      view.append(card(title(name || device), small(hint)));
      continue;
    }
    const link = url ? Object.assign(el("a", "board-link", url), {href: url, target: "_blank", rel: "noreferrer"}) : small(hint);
    const box = card(title(name || device), link);
    if (qr) {
      const src = URL.createObjectURL(new Blob([qr], {type: "image/svg+xml"}));
      previewUrls.add(src);
      box.append(Object.assign(el("img", "board-qr"), {src, alt: "A tábla QR-kódja"}));
    }
    box.append(row(button("Új link létrehozása", () => {
      if (confirm("A régi link érvényét veszti, és a nézők kapcsolata megszakad. Folytatod?"))
        return change("boards/rotate", "POST", {device});
    }, "danger")));
    view.append(box);
  }
}

async function drawings(view) {
  const groups = await api("drawings");
  view.append(small("Mikrobi csak akkor tesz el egy rajzot, ha megkérik rá. Háztartásonként 50 rajz fér el. Ha betelt, megkérdezi, melyik régit törölje."));
  const erase = (label, question, body) => button(label, async () => {
    if (!confirm(question)) return;
    const current = generation;
    try {
      await change("drawings", "DELETE", body);
    } catch (error) {  // Perhaps it is gone already: show what is there now.
      if (current === generation) await refresh();
      showError(error);
    }
  }, "danger");
  householdPicker(view, Object.keys(groups), (content, household) => {
    const {drawings: kept, empty: nothing, unreadable} = groups[household];
    if (unreadable) {
      content.append(el("p", "warning", "A rajzok most nem olvashatók."));
      return;
    }
    if (!kept.length) content.append(small("Nincs eltett rajz."));
    for (const d of kept) {
      content.append(card(title(d.title), el("div", "", d.emojis), small([d.date, d.child].filter(Boolean).join(" · ")),
        row(erase("Törlés", "Végleg törlöd ezt a rajzot: „" + d.title + "”?", {household, id: d.id}))));
    }
    if (!nothing) content.append(row(erase("Minden rajz törlése", "Végleg törlöd a háztartás összes eltett rajzát?",
      {household, confirm: "TÖRLÉS"})));
  });
}

async function portal(view) {
  const status = await api("portal/status");
  const access = card(title("Belépés családi kóddal"));
  if (!status.signin_ready) access.append(el("p", "warning", "Kóddal még nem lehet belépni: a szerver beállításából " +
    "hiányzik a megbízható proxyk listája (portal.trusted_proxies). Az egyszer használható link működik."));
  if (status.guessing) access.append(el("p", "warning", "Valaki próbálgatja a kódot, cseréld le!"));
  if (status.code) {
    const code = el("output", "family-code", status.code);
    const copied = Object.assign(el("small"), {role: "status"});
    access.append(code, row(button("Másolás", async () => {
      try {
        await navigator.clipboard.writeText(status.code);
        copied.textContent = "Kimásolva.";
      } catch {  // Without https the browser gives no clipboard.
        getSelection().selectAllChildren(code);
        copied.textContent = "Kijelöltem, most kimásolhatod.";
      }
    }, "primary"), button("Kód cseréje", () => {
      if (confirm("Új családi kód készül, a régivel többé nem lehet belépni. " +
        "Aki már belépett, bent marad. Add meg az új kódot a családnak! Folytatod?"))
        return change("portal/code", "POST", {});
    }, "danger"), copied));
  }
  access.append(small("A belépéshez ez a kód kell, és egy szám. A számot Mikrobi mondja, ha otthon ezt kérik tőle: „Szülői belépés”."));
  const blocked = status.numbers_blocked_until;
  if (blocked && blocked * 1000 > Date.now()) {
    const until = new Date(blocked * 1000).toLocaleTimeString("hu-HU", {hour: "2-digit", minute: "2-digit"});
    access.append(el("p", "warning", "Túl sok számot kértek egy órán belül. Mikrobi " + until + " után mond újat."),
      row(button("Mondhat most is új számot", () => change("portal/unblock", "POST", {}))));
  }

  const signed = card(title("Bejelentkezve"),
    el("p", "", status.sessions ? status.sessions + " készülék van bejelentkezve." : "Most senki nincs bejelentkezve."),
    row(button("Kijelentkezés mindenhol", () => {
      if (confirm("Mindenkit kijelentkeztetsz a családi oldalról? A belépési linkek is lejárnak."))
        return change("portal/logout-all", "POST", {});
    }, "danger")));

  const options = {inputMode: "numeric", autocomplete: "off", maxLength: 12};
  const pin = input("password", "", options), again = input("password", "", options);
  const pinCard = card(title("Szülői PIN"), small("6–12 számjegy, amit csak a szülők tudnak. " + (status.pin_required
    ? "A belépéshez és a törlésekhez ez is kell." : "Most nincs bekapcsolva: a belépéshez nem kell.")));
  if (status.pin_required && !status.pin_set)
    pinCard.append(el("p", "warning", "A PIN kötelező, de még nincs beállítva. Addig kóddal senki nem tud belépni."));
  else pinCard.append(small(status.pin_set ? "Van beállított PIN." : "Nincs beállított PIN."));
  const pinActions = row(button(status.pin_set ? "PIN módosítása" : "PIN beállítása", () => {
    if (!/^[0-9]{6,12}$/.test(pin.value)) throw new Error("A PIN 6–12 számjegyből álljon!");
    if (pin.value !== again.value) throw new Error("A két PIN nem egyezik.");
    if (confirm("Beállítod az új PIN-t? Mindenkinek újra be kell lépnie."))
      return change("portal/pin", "POST", {pin: pin.value});
  }, "primary"));
  if (status.pin_set) pinActions.append(button("PIN törlése", () => {
    if (confirm("Törlöd a PIN-t?" + (status.pin_required ? " Amíg nincs új, kóddal senki nem tud belépni." : "")))
      return change("portal/pin", "POST", {pin: null});
  }, "danger"));
  pinCard.append(row(field("Új PIN", pin), field("Új PIN még egyszer", again)), pinActions);

  const result = el("div", "stack");
  const create = button("Belépési link készítése", async () => {
    const current = generation;
    const {url, qr} = await api("portal/link", "POST", {});
    if (current !== generation) return;
    result.replaceChildren(Object.assign(el("a", "board-link", url), {href: url, target: "_blank", rel: "noreferrer"}));
    if (qr) {
      const src = URL.createObjectURL(new Blob([qr], {type: "image/svg+xml"}));
      previewUrls.add(src);
      result.append(Object.assign(el("img", "board-qr"), {src, alt: "Belépés a családi oldalra"}));
    }
  }, "primary");
  view.append(access, signed, pinCard, card(title("Egyszer használható link"),
    small("A linkkel egyszer lehet belépni, 10 percen belül, kód nélkül. " +
    "Aki belép, láthatja a család beszélgetéseit és emlékeit. Csak a családdal oszd meg!"), row(create), result));
}

async function overview(view) {
  const info = await api("overview");
  if (info.portal_enabled && !tabs.some(([, render]) => render === portal)) {
    const index = tabs.length;
    tabs.push(["Portál", portal]);
    nav.append(button("Portál", () => { active = index; return refresh(); }));
  }
  if (info.ota_enabled && !tabs.some(([, render]) => render === firmware)) {
    const index = tabs.length;
    tabs.push(["Frissítések", firmware]);
    nav.append(button("Frissítések", () => { active = index; return refresh(); }));
  }
  const grid = el("div", "grid");
  for (const [id, d] of Object.entries(info.devices)) {
    const side = {server: "szerver", client: "robot"}[d.close_side];
    // The robot only keeps a socket while it talks: between wake-ups it is asleep, not offline.
    const hhmm = ts => ts ? String(ts).slice(11, 16) : "";
    const seen = ts => !ts ? "" : String(ts).slice(0, 10) === info.today ? hhmm(ts) : when(ts).slice(0, 16);
    const state = d.state || (d.online ? "talking" : "offline");
    const label = {talking: "Beszélget", idle: "Alszik, várja az ébresztőszót", offline: "Offline"}[state]
      + (state !== "talking" && d.last_seen ? " · utoljára " + seen(d.last_seen) : "");
    grid.append(card(row(title(d.name || id), badge(label, state === "offline")),
      small([d.household, d.name && id, d.ip].filter(Boolean).join(" · ")),
      el("p", "", "Firmware " + (d.firmware || "–") + " · " + (d.board || "–")),
      small("OTA-kérés · " + when(d.last_ota)),
      small("Kapcsolódás · " + when(d.last_connect)),
      small(["Bontás", when(d.last_disconnect), d.close_code, side].filter(Boolean).join(" · ")),
      title((d.turns_today || 0) + " mai forduló"), small("Utolsó · " + when(d.last_turn)), latency(d.latency)));
  }
  const bytes = n => n < 1024 ? n + " B" : n < 1048576 ? Math.ceil(n / 1024) + " KiB" : (n / 1048576).toFixed(1) + " MiB";
  view.append(grid.childElementCount ? grid : empty(),
    card(title("Szerver " + info.version), small(info.fork),
      row(badge("Üzemidő " + Math.floor(info.uptime / 3600) + " óra " + Math.floor(info.uptime / 60) % 60 + " perc"),
        badge("Előzmények " + bytes(info.history_bytes)), badge("Emlékek " + bytes(info.memory_bytes)))));
}

function toolDetails(call, expanded) {
  const label = call.name + (call.duration_ms != null ? " · " + call.duration_ms + " ms" : "");
  const box = el("details", "", el("summary", "", label), pretty(call.arguments),
    el("p", "", call.error ? "Hiba · " + call.error : String(call.result ?? "–")));
  box.open = expanded;
  return box;
}
function turn(item, toolsOnly) {
  const box = card(row(title(when(item.ts)), small(item.household + " · " + item.device_id)),
    el("p", "", item.user));
  if (!toolsOnly && item.assistant) box.append(el("p", "reply", item.assistant));
  item.tools.forEach(call => box.append(toolDetails(call, toolsOnly)));
  if (!toolsOnly) {
    const flags = row();
    const labels = {aborted: "Megszakítva", wake: "Ébresztés", filler: "Áthidaló mondat", error: "Hiba"};
    for (const [k, label] of Object.entries(labels)) if (item.flags?.[k]) flags.append(badge(label));
    const sent = el("div", "stack");
    flags.append(button("Mit kapott a modell?", async () => {
      if (sent.childElementCount) return sent.replaceChildren();
      const day = item.ts.slice(0, 10);
      sent.replaceChildren(...prompts((await api("prompts?" + new URLSearchParams({date: day, id: item.id}))).calls));
    }));
    if (item.thread) flags.append(button("Fonal", async () => {
      if (sent.childElementCount) return sent.replaceChildren();
      sent.replaceChildren(...threadNote((await api("prompts?" + new URLSearchParams({date: item.ts.slice(0, 10), id: item.id}))).thread));
    }));
    flags.append(remove("Forduló törlése", "Törlöd ezt a fordulót?", "history", {date: item.ts.slice(0, 10), id: item.id}));
    box.append(latency(item.latency), flags, sent);
  }
  return box;
}

const WISH = {open: "nyitott", asked: "rákérdezett", running: "készül", done: "kész", impossible: "nem megy"};
function threadNote(kept) {
  if (!kept) return [small("Ehhez a fordulóhoz nincs jegyzet.")];
  const note = kept.note, line = (name, value) => value?.length ? [el("div", "", small(name + ": " + (Array.isArray(value) ? value.join(", ") : value)))] : [];
  return [small("A jegyzet, ahogy a forduló elején állt" + (kept.mode === "watch" ? " (csak figyel, Robi nem olvasta)" : "") + "."),
    ...line("Miről szól", note.about),
    ...note.wishes.map(w => el("div", "", el("strong", "", w.want), " ", badge(WISH[w.state] || w.state),
      ...line("Tudja", w.known), ...line("Hiányzik", w.missing), ...line("Bizonytalan", w.doubt), ...line("Miért", w.why))),
    ...line("Robi nyitott kérdése", note.question), ...line("Várható szavak", note.words), ...line("Robi gondolata", note.thought),
    ...(note.unclear ? [small("Nem értett mondatok egymás után: " + note.unclear)] : []),
    ...(note.aside ? [small("Az előző mondat valószínűleg nem Robinak szólt.")] : []),
    kept.text ? el("pre", "", kept.text) : small("Nem volt nyitott dolog, Robi nem kapott belőle semmit.")];
}

const chars = n => n.toLocaleString("hu") + " karakter";
const ROLES = {user: "Gyerek", assistant: "Robi", tool: "Eszköz válasza"};
// The requests of one turn, in the order the model reads them.
function prompts(calls) {
  if (!calls) return [small("Ehhez a fordulóhoz nincs eltárolva. Vagy régebbi, vagy a szerver a modell nélkül válaszolt.")];
  return calls.map((call, i) => {
    const talk = call.messages.filter(m => m.role !== "system"), rules = call.messages.filter(m => m.role === "system");
    const said = m => [m.content || "", ...(m.tool_calls || []).map(c => "→ " + c.function.name + " " + c.function.arguments)].filter(Boolean).join("\n");
    const block = (label, text, open) => {
      const box = folded(label + " · " + chars(text.length), el("pre", "", text));
      box.open = !!open;
      return box;
    };
    const moment = rules.length > 1 ? rules.pop() : null;
    const parts = rules.map((m, n) => block(n ? "Otthon: család, emlékek, tábla" : "Jellem: szabályok, személyiség", m.content));
    let examples = 0;  // Three messages each, see _inject_tool_call_fewshot(): nobody said them.
    while (String(talk[examples + 2]?.tool_call_id || "").startsWith("fewshot_")) examples += 3;
    const shown = messages => messages.map(m => el("div", "", small(ROLES[m.role] || m.role), el("pre", "", said(m))));
    const samples = examples ? folded("Példák a válasz formájára (" + examples / 3 + "), senki sem mondta", ...shown(talk.splice(0, examples))) : "";
    if (!talk.length) talk.push({role: "user", content: ""});
    const asked = talk.pop();
    const tools = folded("Eszközök (" + call.tools.length + ") · " + chars(JSON.stringify(call.tools).length), ...call.tools.map(t =>
      folded(t.function.name, el("p", "", t.function.description || ""), pretty(t.function.parameters || {}))));
    const length = talk.reduce((sum, m) => sum + said(m).length, 0);
    const lines = folded("Beszélgetés eddig (" + talk.length + ") · " + chars(length), ...shown(talk));
    lines.open = true;
    const now = moment ? [block("Pillanat: ami csak most érvényes", moment.content, true)] : [];
    const last = el("div", "", small("Erre válaszol · " + (ROLES[asked.role] || asked.role)), el("pre", "", said(asked)));
    return card(title((i + 1) + ". kérés · " + when(call.at).slice(11)), parts[0] || "", tools, samples, ...parts.slice(1), lines, ...now, last, folded("Az egész nyersen (JSON)", pretty(call)));
  });
}
async function promptPage(view) {
  const list = el("select"), day = el("select"), content = el("div", "stack");
  async function show() {
    if (!list.value) return content.replaceChildren(empty());
    const id = list.value;
    const {calls} = await api("prompts?" + new URLSearchParams({date: day.value, id}));
    if (id === list.value) content.replaceChildren(...prompts(calls));
  }
  async function load(date = "") {
    const data = await api("prompts?" + new URLSearchParams({date}));
    day.replaceChildren(...(data.days.length ? data.days : [data.date]).map(d => new Option(d, d)));
    day.value = data.date;
    list.replaceChildren(...data.turns.map(t => new Option(when(t.ts).slice(11) + " · " + (t.user || "–").slice(0, 70), t.id)));
    note.textContent = "Pontosan az, amit Robi modellje egy-egy mondatnál megkapott. " + data.keep_days +
      " napig marad meg, és a forduló törlésével ez is törlődik.";
    await show();
  }
  const note = small("");
  list.onchange = () => show().catch(showError);
  day.onchange = () => load(day.value).catch(showError);
  view.append(note, el("div", "filters", field("Nap", day), field("Mondat", list), button("Legfrissebb", () => load(), "primary")), content);
  await load();
}

async function historyPage(view, tool = "") {
  const [days, info] = await Promise.all([api("days"), api("overview")]);
  if (!days.length) return view.append(empty());
  const last = new Date(info.today);
  last.setUTCDate(last.getUTCDate() - 6);
  const saved = filters[tool] || {};
  const from = input("date", saved.from || (tool ? last.toISOString().slice(0, 10) : days[0].date));
  const to = input("date", saved.to || (tool ? info.today : days[0].date));
  const search = input("search", saved.q);
  const names = [...new Set(days.flatMap(d => d.households))];
  const household = select([["", "Mindegyik"], ...names.map(h => [h, h])], saved.household);
  const ids = [...new Set(days.flatMap(d => d.devices))];
  const device = select([["", "Mindegyik"], ...ids.map(k => [k, info.devices[k]?.name || k])], saved.device_id);
  const toolName = input("search", tool || saved.tool);
  const results = el("div", "stack");
  let serial = 0;
  async function load() {
    const id = ++serial;
    const params = filters[tool] = {from: from.value, to: to.value, q: search.value,
      household: household.value, device_id: device.value, tool: toolName.value};
    results.replaceChildren(small("Keresés…"));
    const items = await api("history?" + new URLSearchParams(params));
    if (id !== serial) return;
    results.replaceChildren(small(items.length + " találat"));
    if (!tool && params.from === params.to && days.some(d => d.date === params.from)) {
      results.append(remove("Nap törlése", "Törlöd a teljes napot (" + params.from + ")?", "history", {date: params.from}));
    }
    let offset = 0;
    function more() {
      next.remove();
      for (const item of items.slice(offset, offset + 50)) results.append(turn(item, !!tool));
      offset += 50;
      if (items.length > offset) results.append(next);
    }
    const next = button("További találatok", more);
    more();
  }
  const fields = el("div", "filters");
  if (!tool) {
    const day = select([["", "Időszak"], ...days.map(d => [d.date, d.date + " · " + d.count + (d.archived ? " · archív" : "")])],
      from.value === to.value ? from.value : "");
    day.onchange = () => {
      if (day.value) {
        from.value = to.value = day.value;
        load().catch(showError);
      }
    };
    from.onchange = to.onchange = () => { day.value = ""; };
    fields.append(field("Nap", day), field("Eszközhívás neve", toolName));
  }
  fields.append(field("Ettől", from), field("Eddig", to), field("Szöveg", search), field("Robot", device),
    field("Háztartás", household), button("Keresés", load, "primary"));
  search.onkeydown = e => { if (e.key === "Enter") load().catch(showError); };
  view.append(fields, results);
  if (!tool) view.append(row(button("Minden előzmény törlése", () => {
    if (prompt("Az összes nap végleges törléséhez írd be a TÖRLÉS szót.") === "TÖRLÉS")
      return change("history", "DELETE", {confirm: "TÖRLÉS"});
  }, "danger")));
  await load();
}
function home(view) { return historyPage(view, "home_control"); }
async function bag(view) {
  const jobs = card(title("Legutóbbi varázslatok"));
  view.append(jobs, title("Táskaműveletek"));
  await Promise.all([historyPage(view, "self.bag."), (async () => {
    try {
      const data = await api("taska");
      if (!data.configured) jobs.append(small("nincs beállítva"));
      else if (!data.jobs.length) jobs.append(empty());
      for (const j of data.jobs) jobs.append(row(badge(j.status || j.state || "–"),
        small(when(j.created_at || j.created)), j.bag || "", j.description || j.prompt || j.title || j.id || j.job_id || ""));
    } catch { jobs.append(small("A varázslatok most nem érhetők el.")); }
  })()]);
}

function householdPicker(view, names, draw) {
  const picker = select(names.map(n => [n, n]), names.includes(selectedHousehold) ? selectedHousehold : names[0]);
  const content = el("div", "stack");
  picker.onchange = () => {
    selectedHousehold = picker.value;
    content.replaceChildren();
    draw(content, picker.value);
  };
  view.append(el("div", "filters", field("Háztartás", picker)), content);
  picker.onchange();
}

async function memories(view) {
  const [all, days, info] = await Promise.all([api("memories"), api("days"), api("overview")]);
  householdPicker(view, Object.keys(all), (content, household) => {
    const data = all[household];
    content.append(small("Mikrobi úgy emlékszik, mint egy ember: a friss dolgokra részletesen, a régiekből csak a lényeg marad meg."));
    if (!data.notes.length) content.append(small("Még nincs emlék. A nap beszélgetéseiből éjfél után készülnek."));
    for (const [group, [name, hint]] of Object.entries(data.groups)) {
      const notes = data.notes.filter(note => note.group === group);
      if (!notes.length) continue;
      const cards = notes.map(note => memory(household, note, group));
      content.append(group === "silent" ? folded(name + " (" + notes.length + ")", small(hint), ...cards) :
        el("div", "stack", el("div", "", title(name), small(hint)), ...cards));
    }
    content.append(folded("Mikor rövidítette az emlékeit?", ...data.log.map(entry => el("div", "", small(entry.when), el("div", "", entry.text))),
      ...(data.log.length ? [] : [small("Még nem volt ilyen éjszaka.")])));
    content.append(memoryWork(household, data, days, info));
  });
}
const folded = (label, ...items) => el("details", "folded", el("summary", "", label), el("div", "stack", ...items));

function memory(household, note, group) {
  const target = {household, id: note.id};
  const mark = (label, action) => button(label, () => change("memories/state", "PUT", {...target, action}));
  const text = Object.assign(el("textarea"), {value: note.text, maxLength: 160});
  const marks = row(small(note.when));
  if (group !== "silent" && !(note.pinned && note.used)) marks.append(badge(note.used ? "Eszébe juthat" : "Most nem jut eszébe", !note.used));
  if (note.pinned) marks.append(badge("Nem felejti el"));
  const box = card(marks, el("div", "", note.text));
  if (note.note) box.append(small(note.note));
  if (note.sources.length) box.append(folded("Ebből lett (" + note.sources.length + ")",
    ...note.sources.map(source => el("div", "", small(source.date), el("div", "", source.text))),
    row(button("Eredetik visszaállítása", () => {
      if (confirm("A rövid emlék helyett újra az eredetiek lesznek meg. Ezeket már nem rövidíti le. Folytatod?"))
        return change("memories/state", "PUT", {...target, action: "restore"});
    }))));
  box.append(folded("Módosítás", field("Emlék", text),
    row(button("Mentés", () => change("memories", "PUT", {...target, text: text.value}), "primary"),
      ...(group === "silent" ? [mark("Hozza szóba újra", "back")] :
        [note.pinned ? mark("Halványulhat", "unpin") : mark("Ne felejtse el", "pin"), mark("Felejtse el", "quiet")]),
      remove("Törlés", note.sources.length ? "Törlöd ezt az emléket és azokat is, amelyekből készült? Nem hozható vissza." :
        "Törlöd ezt az emléket? Nem hozható vissza.", "memories", target))));
  return box;
}

function memoryWork(household, data, days, info) {
  const work = folded("Karbantartás", small("Éjfél után mindez magától megtörténik."));
  const box = work.lastChild;
  const answers = {nothing: "Most nincs mit rövidíteni.", busy: "Mikrobi éppen beszélget, próbáld később!", off: "Az emlékek ki vannak kapcsolva.",
    waiting: "Előbb az elmúlt napok összefoglalója kell.", failed: "Nem sikerült, minden megmaradt."};
  const now = button("Régi emlékek rövidítése most", async () => {
    statusLine.textContent = "Rövidítés folyamatban…";
    const {result} = await api("memories/fade", "POST", {household});
    await refresh();
    statusLine.textContent = answers[result] || "";
  }, "primary");
  box.append(row(now));
  // Today so far: not marked done, so after midnight the whole day is summarized again.
  if (days.some(d => d.date === info.today && d.households.includes(household))) {
    box.append(row(button("A mai nap összefoglalása most", async () => {
      if (!confirm("Összefoglalom a mai beszélgetéseket. Éjfél után a teljes napból újra elkészül, amihez hozzányúltál, megmarad. Folytatod?")) return;
      statusLine.textContent = "Összefoglalás folyamatban…";
      await change("memories/today", "POST", {household});
    })));
  }
  // A day with a deleted or corrected memory is not read again.
  const options = days.filter(d => d.households.includes(household) && d.date < info.today && !data.closed.includes(d.date))
    .map(d => [d.date, d.date + (data.digested_days.includes(d.date) ? " · kész" : "")]);
  if (options.length) {
    const date = select(options);
    box.append(row(field("Lezárt nap", date), button("Újra összefoglal", async () => {
      if (!confirm("A gépi emlékek helyére új összefoglaló készül. Amihez hozzányúltál, megmarad. Folytatod?")) return;
      statusLine.textContent = "Összefoglalás folyamatban…";
      await change("memories/digest", "POST", {household, date: date.value});
    }), button("Alaphelyzet", () => {
      if (confirm("Törlöd a nap gépi emlékeit? Mikrobi a következő feldolgozáskor újra összefoglalja."))
        return change("memories/reset", "POST", {household, date: date.value});
    })));
  }
  return work;
}

async function family(view) {
  const groups = await api("family");
  householdPicker(view, Object.keys(groups), (content, household) => {
    for (const person of [...groups[household], {}]) {
      const name = input("text", person.name, {maxLength: 40});
      const relation = input("text", person.relation, {maxLength: 120});
      const age = input("number", person.age ?? "", {min: 0, max: 120});
      // "introduced" = acquaintance; "heard" = only talked about (old entries without source count as introduced).
      const source = select([["introduced", "Bemutatkozott (ismerős)"], ["heard", "Csak hallott róla"]],
        person.source === "heard" ? "heard" : "introduced");
      function list(label, values) {
        const box = el("div", "stack");
        const add = (value = "") => {
          if (box.childElementCount >= 8) throw new Error("Legfeljebb 8 tény adható meg.");
          const line = row(field(label, input("text", value, {maxLength: 120})),
            button("Eltávolítás", () => line.remove(), "danger"));
          box.append(line);
        };
        (values || []).forEach(value => add(value));
        return [box, add];
      }
      const values = box => [...box.querySelectorAll("input")].map(node => node.value.trim()).filter(Boolean);
      const [facts, addFact] = list("Tény", person.facts);
      const [heard, addHeard] = list("Hallott, nem megerősített", person.heard);
      const actions = row(button("+ Tény", () => addFact()), button("+ Hallott", () => addHeard()),
        button("Mentés", () => change("family", "PUT",
        {household, original: person.name, name: name.value, relation: relation.value,
          age: age.value === "" ? null : Number(age.value), source: source.value,
          facts: values(facts), heard: values(heard)}), "primary"));
      if (person.name) actions.append(remove("Családtag törlése", "Törlöd ezt a családtagot és minden adatát?",
        "family", {household, name: person.name}));
      content.append(card(title(person.name || "Új családtag"),
        row(field("Név", name), field("Kapcsolat", relation), field("Életkor", age), field("Szint", source)),
        facts, heard, actions));
    }
  });
}

async function voices(view) {
  const [data, families] = await Promise.all([api("voices"), api("family")]);
  if (!data.homes) return view.append(small("A helyi hangfelismerés ki van kapcsolva."));
  const a = data.archive;
  view.append(card(row(title("Hangarchívum"), badge(data.ready ? "Felismerés aktív" :
    data.enabled ? "A modell még nem érhető el" : "Kikapcsolva", !data.ready)),
    small((a.bytes / 1048576).toFixed(1) + " MiB · " + a.days + " nap · " + a.free.toFixed(1) + " GB szabad hely"),
    a.low ? el("strong", "warning", "Kevés a szabad hely, a hangfelvételek mentése szünetel.") :
      small(a.enabled ? "A felvételek törlésig megmaradnak." : "A hangfelvételek mentése ki van kapcsolva.")));
  const levels = {sure: "Biztos", probable: "Valószínű", unknown: "Ismeretlen", too_short: "Túl rövid",
    unavailable: "Nincs eredmény"};
  const sources = {enroll: "tanított", auto: "automatikus", adapt: "frissítés", admin: "kézi"};
  const labels = {correct: "Helyes", wrong: "Téves", missed: "Kimaradt"};
  const names = [...new Set([...Object.keys(families), ...Object.keys(data.homes)])];
  householdPicker(view, names, (content, household) => {
    const group = data.homes[household] || {};
    const people = group.people || [];
    const members = (families[household] || []).map(m => [m.name, m.name]);
    const f = group.feedback || {correct: 0, wrong: 0, missed: 0};
    const n = f.correct + f.wrong + f.missed;
    content.append(card(row(title("Visszajelzések · 7 nap"), badge(n ? Math.round(100*f.correct/n) + "% helyes" :
      "Még nincs értékelés", !n)), row(...Object.entries(labels).map(([k, label]) => small(label + " · " + f[k])))));
    const grid = el("div", "grid");
    for (const p of people) {
      const target = {household, name: p.name};
      const s = p.stats;
      const box = card(row(title(p.name), badge(p.count + " minta · " + p.seconds.toFixed(1) + " s")),
        small(Object.entries(p.sources).map(([k, count]) => sources[k] + " " + count).join(" · ")),
        small("Létrehozva " + when(p.created) + " · Frissítve " + when(p.updated)),
        small("Utoljára " + when(s.last_seen) + " · Biztos " + s.sure + " · Valószínű " + s.probable));
      if (p.mismatch) box.append(el("strong", "warning", "Eltérő modell, a régi minták nem használhatók. " + p.model),
        button("Újraszámítás a felvételekből", () => {
          if (confirm("Csak a még elérhető felvételek maradnak a minták között. Folytatod?"))
            return change("voices/rebuild", "POST", target);
        }));
      box.append(row(
        remove("Hangminta törlése", p.name + " hangmintáit és a minták felvételeit törlöd? A többi felvétel megmarad.",
          "voices", target),
        remove("Hangminta és felvételei törlése", p.name + " hangmintáin kívül az összes biztos vagy valószínű " +
          "találat felvételét is törlöd? Téves találat esetén más hangja is elveszhet.",
          "voices", {...target, delete_audio: true})));
      grid.append(box);
    }
    content.append(title("Mentett hangok"), people.length ? grid : empty());
    if (people.length) content.append(row(button("Összes hangminta törlése", () => {
      if (prompt("A háztartás összes hangmintájának és a hozzájuk tartozó felvételek törléséhez írd be a TÖRLÉS szót.") === "TÖRLÉS")
        return change("voices", "DELETE", {household, confirm: "TÖRLÉS"});
    }, "danger")));
    content.append(row(title("Ismeretlen hangok"), button("Hangok csoportosítása", () => {
      statusLine.textContent = "Csoportosítás folyamatban…";
      return change("voices/cluster", "POST", {household});
    })));
    if (!group.clusters?.length) content.append(empty());
    for (const c of group.clusters || []) {
      const target = {household, id: c.id};
      const actions = row();
      if (members.length) {
        const who = select(members);
        actions.append(field("Családtag", who), button("Hozzárendelés", () =>
          change("voices/assign", "POST", {...target, name: who.value}), "primary"));
      } else actions.append(small("Előbb adj hozzá valakit a Család lapon."));
      actions.append(button("Elvetés", () => change("voices/dismiss", "POST", target)));
      content.append(card(row(badge(c.size + " forduló"), small(when(c.start) + " – " + when(c.end))),
        ...c.texts.map(t => el("p", "", t)), actions));
    }
    content.append(title("Legutóbbi fordulók"));
    if (!group.recent?.length) content.append(empty());
    for (const t of group.recent || []) {
      const d = t.decision;
      const box = card(row(title(d.name || levels[d.level]), badge((d.name ? levels[d.level] + " · " : "") +
        d.score.toFixed(2) + " · " + t.speech_s.toFixed(1) + " s")), small(when(t.ts)), el("p", "", t.text));
      if (t.audio) box.append(Object.assign(el("audio"), {controls: true, preload: "none",
        src: scoped("api/voices/audio?" + new URLSearchParams({path: t.audio}))}));
      const vote = (kind, name) => change("voices/feedback", "POST",
        {household, date: t.ts.slice(0, 10), id: t.id, kind, name});
      const actions = row(button("Helyes", () => vote("correct"), "primary"),
        button("Ismeretlen volt", () => vote("unknown")));
      if (members.length && t.can_assign) {
        const who = select(members);
        const fix = button("", () => vote("person", who.value));
        who.onchange = () => { fix.textContent = "Rossz: ez " + who.value; };
        who.onchange();
        actions.append(field("Családtag", who), fix);
      }
      if (t.feedback) actions.append(small("Értékelés · " + labels[t.feedback]));
      box.append(actions);
      content.append(box);
    }
  });
}

async function logs(view) {
  const n = input("number", 300, {min: 1, max: 3000});
  const q = input("search");
  const level = select([["", "Mindegyik"], ...["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"].map(k => [k, k])]);
  const auto = input("checkbox");
  const output = el("pre");
  async function load() {
    const lines = await api("log?" + new URLSearchParams({n: n.value, q: q.value, level: level.value}));
    output.textContent = lines.join("\n") || "Nincs találat.";
  }
  auto.onchange = () => {
    clearInterval(interval);
    if (auto.checked) interval = setInterval(() => load().catch(showError), 5000);
  };
  view.append(el("div", "filters", field("Utolsó sorok", n), field("Szöveg", q), field("Szint", level),
    field("Frissítés 5 mp-enként", auto), button("Szűrés", load, "primary")), card(output));
  await load();
}
// Remote audio tuning (firmware r28+): the robot is reachable only while it talks (WebSocket open).
const MICLEVEL_DB = {1: "−6 dB", 2: "−3 dB", 3: "0 dB (alap)", 4: "+4 dB", 5: "+8 dB"};
// Mic uplink (firmware r33+): encoder live, audio front end after a reboot. -1 = firmware default.
const ONOFF = [[0, "Ki"], [1, "Be"]];
const range = (from, to, step = 1, label = v => String(v)) => {
  const out = [];
  for (let v = from; v <= to; v += step) out.push([v, label(v)]);
  return out;
};
const UPLINK = [
  ["enc_complexity", "Kódoló bonyolultsága", range(0, 10), "Nagyobb: jobb hangminőség ugyanakkora adatból, de több processzoridő."],
  ["enc_bitrate_kbps", "Bitráta", [[0, "automatikus"], ...range(6, 64, 2, v => v + " kbps")], "Több adat: tisztább hang a felismerésnek, de gyengébb Wi-Fi-n akadhat."],
  ["enc_vbr", "Változó bitráta", ONOFF, "Bekapcsolva a hang bonyolultságához igazítja az adatmennyiséget."],
  ["enc_dtx", "Csendben nem küld", ONOFF, "Bekapcsolva a csendes részeket alig küldi, ez kíméli a hálózatot."],
  ["afe_gain_x10", "Hangfeldolgozó erősítése", range(1, 100, 1, v => (v / 10).toLocaleString("hu-HU") + "×"), "Digitális erősítés a feldolgozás előtt.", true],
  ["ns", "Zajszűrés", ONOFF, "Csökkenti az állandó háttérzajt, de kicsit torzíthatja a beszédet.", true],
  ["agc", "Automatikus hangerő", ONOFF, "Halk és hangos beszédet is egy szintre hoz.", true],
  ["agc_gain_db", "Automatikus hangerő: max. erősítés", range(0, 90, 1, v => v + " dB"), "Csak bekapcsolt automatikus hangerővel számít.", true],
  ["agc_target_dbfs", "Automatikus hangerő: célszint", range(0, 31, 1, v => "−" + v + " dBFS"), "Ennyire hangosra húzza a beszédet; kisebb szám = hangosabb.", true],
  ["vad_mode", "Beszédérzékelés szigorúsága", range(0, 4), "Nagyobb: kevésbé veszi beszédnek a zajt, de a halk beszédet is kihagyhatja.", true],
];
function uplinkCard(t, send) {
  const values = t.uplink, defaults = t.uplink_defaults || {};
  const pending = new Set(Array.isArray(t.uplink_pending_reboot) ? t.uplink_pending_reboot : []);
  const controls = {};
  const box = card(title("Mikrofon-adás (haladó)"),
    small("Hogyan küldi a robot a hangot a szervernek. A kódoló beállításai azonnal érvényesek, a hangfeldolgozóé a robot újraindítása után."));
  for (const [key, label, options, help, reboot] of UPLINK) {
    if (!(key in values)) continue;
    const opts = options.map(([v, text]) => [v, text + (v === defaults[key] ? " (gyári)" : "")]);
    if (!opts.some(([v]) => v === values[key])) opts.push([values[key], String(values[key])]);
    controls[key] = select(opts, values[key]);
    box.append(field(label, controls[key]),
      small(help + (reboot ? " Újraindítás után lép életbe." : "")));
    if (pending.has(key)) box.append(badge("újraindítás kell", true));
  }
  box.append(row(button("Mentés", () => {
    const body = {};
    for (const [key, control] of Object.entries(controls)) {
      if (Number(control.value) !== values[key]) body[key] = Number(control.value);
    }
    if (!Object.keys(body).length) throw new Error("Nincs változás.");
    return send(body);
  }, "primary"), button("Mind gyárira", () => {
    const body = {};
    for (const key of Object.keys(controls)) if (key in defaults && values[key] !== defaults[key]) body[key] = -1;
    if (!Object.keys(body).length) throw new Error("Már minden a gyári értéken áll.");
    if (confirm("Visszaállítod a mikrofon-adás összes beállítását gyárira?")) return send(body);
  })));
  if (pending.size) box.append(small("Az „újraindítás kell” jelű beállítások elmentve, de csak a robot ki-bekapcsolása után hatnak."));
  return box;
}

async function tuning(view) {
  const info = await api("overview");
  const devices = Object.entries(info.devices);
  if (!devices.length) return view.append(empty());
  const picker = select(devices.map(([id, d]) => [id, d.name || id]));
  const sessions = (await api("scopes")).find(s => s.key === currentScope())?.sessions || [];
  const session = select([["", "Válassz kapcsolatot"], ...sessions.map(id => [id, id])]);
  const target = () => sessions.length > 1
    ? {device: picker.value, session_id: session.value} : {device: picker.value};
  const content = el("div", "stack");
  const auto = input("checkbox");
  let stats = null;
  const send = async body => {
    const result = await api("audio", "PUT", {...target(), ...body});
    if (!result.connected) throw new Error("A robot közben elaludt, nem mentettem.");
    if (result.error) throw new Error("A robot elutasította: " + result.error);
    if (result.supported === false) throw new Error("Ez a firmware még nem tud távoli hangolást.");
    await load();
  };
  function statusCard(t) {
    const e = t.echo_input, r = t.soft_ref || {};
    const lines = [];
    if (e) lines.push("Utolsó lejátszás " + e.age_s + " mp-e: mikrofon csúcs " + e.mic_peak + " / átlag " + e.mic_mean
      + " (0–32768), túlvezérelt " + e.clipped_pct + "%; hangszóró-referencia csúcs " + e.ref_peak + " / átlag " + e.ref_mean);
    else lines.push("Indulás óta nem volt lejátszás, nincs visszhangmérés.");
    lines.push(r.queue_avg == null || r.queue_avg < 0 ? "Visszhang-referencia késése: még nincs adat"
      : "Visszhang-referencia késése: " + Math.round(r.queue_avg / 24) + " ms (30 mp átlag), eldobott minta: " + (r.dropped ?? 0));
    lines.push("Digitális utóerősítés: " + (t.post_gain_db ?? "–") + " dB (= 24 − mikrofon-erősítés)");
    return card(title("Mérés"), ...lines.map(line => small(line)),
      small("Mesélés közben a túlvezérlés 0% körül jó; ha magas, csökkentsd a mikrofon-erősítést."));
  }
  async function load() {
    if (sessions.length > 1 && !session.value) return content.replaceChildren();
    content.replaceChildren(small("Lekérdezés…"));
    const data = await api("audio?" + new URLSearchParams(target()));
    content.replaceChildren();
    if (!data.connected) {
      return content.append(card(title("A robot alszik"),
        small("Ébreszd fel („Szia, Mikrobi!”), és amíg beszélgettek, itt lehet hangolni. Utána nyomd meg az Újra gombot."),
        button("Újra", load, "primary")));
    }
    if (!data.supported) return content.append(card(small("Ez a firmware még nem tud távoli hangolást (r28-tól).")));
    const t = data.tuning || {};
    const pga = select([0, 3, 6, 9, 12, 15, 18, 21, 24].map(v => [v, v + " dB" + (v === t.micpga_default ? " (gyári)" : "")]), t.micpga);
    const level = select([1, 2, 3, 4, 5].map(v => [v, v + " · " + MICLEVEL_DB[v]]), t.miclevel);
    const form = card(title("Mikrofon"), small("Csak beszélgetés közben állítható; azonnal érvényes, és újraindítás után is megmarad."),
      field("Mikrofon-erősítés (analóg)", pga),
      small("Kisebb érték: mesélés közben kevésbé vezérel túl. A különbséget a visszhangszűrés után digitálisan pótolja, így a hallás hangereje nem változik."),
      field("Mikrofonszint (digitális)", level), small("Ugyanaz, mint a hangparancs („hallj jobban”); 3 az alap."));
    let playback = null;
    if (t.post_gain_playback_db != null) {
      const cap = 24 - (t.micpga ?? 0);
      playback = select(Array.from({length: 25}, (_, v) => [v, v + " dB" + (v === t.post_gain_playback_default ? " (gyári)" : "")]), t.post_gain_playback_db);
      form.append(field("Utóerősítés, amíg ő beszél", playback),
        small("Digitális erősítés a visszhangszűrés után, miközben a robot beszél. Kisebb: kevésbé torzul a szervernek küldött hang. A tényleges érték legfeljebb 24 − mikrofon-erősítés (most " + cap + " dB)."));
    }
    let echo = null;
    if (t.wwecho != null) {
      echo = input("number", t.wwecho, {min: 0, max: 99, step: 1});
      form.append(field("Ébresztőszó-küszöb beszéd közben (%)", echo),
        small("Nagyobb: nehezebb közbeszólni, de ritkábban ébred fel a saját hangjától. Kisebb: könnyebb közbeszólni. Gyári: " + (t.wwecho_default ?? "–") + "."),
        button("Gyári érték", () => send({wwecho: -1})));
    }
    form.append(row(button("Mentés", () => {
      const body = {};
      if (Number(pga.value) !== t.micpga) body.micpga = Number(pga.value);
      if (Number(level.value) !== t.miclevel) body.miclevel = Number(level.value);
      if (playback && Number(playback.value) !== t.post_gain_playback_db) body.post_gain_playback_db = Number(playback.value);
      if (echo && echo.value.trim() !== "" && Number(echo.value) !== t.wwecho) {
        const v = Number(echo.value);
        if (!Number.isInteger(v) || v < 0 || v > 99) throw new Error("A küszöb 0 és 99 közötti egész szám.");
        body.wwecho = v;
      }
      if (!Object.keys(body).length) throw new Error("Nincs változás.");
      return send(body);
    }, "primary"), button("Frissítés", load)));
    const lead = input("number", 0, {min: -2400, max: 4800, step: 24});
    const ref = t.soft_ref || {};
    const delay = ref.echo_delay_ms == null ? "Visszhang-késés: még nincs mérés (legalább 3 mp lejátszás kell)."
      : "Visszhang-késés: " + (ref.echo_delay_ms > 0 ? "+" : "") + ref.echo_delay_ms + " ms (" + ref.echo_delay_corr + ")"
        + (ref.echo_delay_corr < 0.3 ? " – bizonytalan mérés" : ref.echo_delay_ms >= 0 && ref.echo_delay_ms <= 40 ? " – rendben" : " – érdemes igazítani");
    const aec = card(title("Visszhangszűrő igazítása (haladó)"),
      small(delay),
      small("Ennyivel később jelenik meg a visszhang a mikrofonban, mint a hangszóró-referenciában; 0–40 ms az egészséges, a zárójeles szám a mérés megbízhatósága (0,3 alatt nem mérvadó)."),
      small("Egyszer eltolja a hangszóró-referenciát (24 kHz: 24 minta = 1 ms). Pozitív: előbbre hozza, negatív: késlelteti; −2400…4800 (−100…+200 ms). Nem mentődik, újraindításkor elvész. Függőben: " + (t.aeclead_pending ?? 0) + "."),
      row(field("Eltolás (minta)", lead), button("Küld", () => {
        const v = Number(lead.value);
        if (!Number.isInteger(v) || v < -2400 || v > 4800) throw new Error("−2400 és 4800 közötti egész szám.");
        return send({aeclead: v});
      })));
    stats = statusCard(t);
    content.append(form, stats, aec);
    if (t.uplink && typeof t.uplink === "object") content.append(uplinkCard(t, send));
  }
  async function poll() {
    if (!stats || !stats.isConnected) return;
    const data = await api("audio?" + new URLSearchParams(target()));
    if (data.connected && data.tuning) { const next = statusCard(data.tuning); stats.replaceWith(next); stats = next; }
  }
  auto.onchange = () => {
    clearInterval(interval);
    if (auto.checked) interval = setInterval(() => poll().catch(showError), 3000);
  };
  session.onchange = picker.onchange = () => load().catch(showError);
  const choices = sessions.length > 1 ? [field("Kapcsolat", session)] : [];
  view.append(el("div", "filters", field("Robot", picker), ...choices, field("Mérés frissítése 3 mp-enként", auto)), content);
  await load();
}

// Story mode pace (server side): applies from the next sentence, no restart, robot need not be awake.
async function story(view) {
  const data = await api("story");
  const e = data.effective, base = data.base_rate;
  const pct = v => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v) + "%";
  const pauses = [];
  for (let v = 0; v <= data.limits.pause_ms[1]; v += 250) pauses.push([v, (v / 1000).toLocaleString("hu-HU") + " mp" + (v === 0 ? " (nincs szünet)" : "")]);
  if (!pauses.some(([v]) => v === e.pause_ms)) pauses.push([e.pause_ms, e.pause_ms + " ms"]);
  const rates = [];
  for (let v = data.limits.rate[0]; v <= data.limits.rate[1]; v += 2) rates.push([v, "mesében " + pct(base + v) + " (alaphoz képest " + pct(v) + ")"]);
  if (!rates.some(([v]) => v === e.rate)) rates.push([e.rate, "mesében " + pct(base + e.rate)]);
  const pause = select(pauses, e.pause_ms);
  const rate = select(rates, e.rate);
  const changed = Object.keys(data.override).length > 0;
  const card1 = card(title("Mesélés"),
    small(data.enabled ? "Azonnal érvényes, a következő mondattól; újraindítás nem kell, és a robotnak sem kell ébren lennie."
      : "A mese mód ki van kapcsolva a szerver beállításaiban, ezek az értékek most nem hatnak."),
    field("Szünet minden mondat után", pause),
    small("Ennyi csend jön minden mese-mondat végén. Hosszabb: nyugodtabb, könnyebb követni; rövidebb: pörgősebb mese."),
    field("Mesélés tempója", rate),
    small("A robot hangja egyébként " + pct(base) + " tempóval beszél; mesében ehhez adódik az eltolás. Negatív: lassabb, nyugodtabb."),
    small(changed ? "Az admin panelen átállítva (a szerver alapbeállítása: szünet " + (data.yaml.pause_ms ?? 1500) + " ms, eltolás " + pct(data.yaml.rate ?? -20) + ")."
      : "Most a szerver alapbeállítása van érvényben."),
    row(button("Mentés", async () => {
      const body = {};
      if (Number(pause.value) !== e.pause_ms) body.pause_ms = Number(pause.value);
      if (Number(rate.value) !== e.rate) body.rate = Number(rate.value);
      if (!Object.keys(body).length) throw new Error("Nincs változás.");
      return change("story", "PUT", body);
    }, "primary"), ...(changed ? [button("Vissza az alapra", () => change("story", "DELETE", {}))] : [])));
  view.append(card1);
}

// What the children's modes draw from. Read-only.
const kidsModes = {story: "Mese", learning: "Tanulás", riddle: "Találós kérdés", quiz: "Kvíz", game: "Játékok", language: "Nyelvek", routine: "Napi rutin és időzítő"};
async function kidsPage(view) {
  const [data, sessions] = await Promise.all([api("kids"), api("kids/sessions")]);
  const line = (label, text) => el("p", "", el("strong", "", label + " "), text);
  const mode = (key, prepared, live, controls) => {
    const box = card(title(kidsModes[key]));
    if (!data.modes[key]) box.append(row(badge("Kikapcsolva", true)));
    box.append(row(badge("Előre elkészített")), el("p", "", prepared), row(badge("Élőben kitalált", true)), el("p", "", live), ...controls);
    return box;
  };
  const table = key => {
    const rows = data.bands.map(b => {
      const c = b.content[key], where = c.mix.places.map(([name, n]) => name + " " + n).join(", ");
      return el("tr", "", el("td", "", b.id + " év"), el("td", "", String(c.active)), el("td", "", String(c.mix.hu)),
        el("td", "", String(c.mix.world)), el("td", "", String(c.mix.general)), el("td", "", where || "–"));
    });
    const head = ["Sáv", "Használható", "Magyar", "Világ", "Általános", "Honnan"].map(t => el("th", "", t));
    const wrap = el("div", "", el("table", "wrap", el("thead", "", el("tr", "", ...head)), el("tbody", "", ...rows)));
    return wrap;
  };
  const checked = key => {
    const c = data.checks[key], waiting = c.unchecked + c.fix;
    return small("Külön ellenőr nézte át: " + c.pass + " megfelelt" + (c.score == null ? "" : ", átlag " + c.score + "/10") + (c.date ? ", utoljára " + c.date : "")
      + (waiting ? ". Még vár: " + waiting : "") + (c.drop ? ". Elvetve: " + c.drop : "") + ". Csak a megfelelt anyagot használja.");
  };

  view.append(card(title("Hány évesnek beszél?"),
    small("Mikrobi ebben a sorrendben keresi: amit a gyerek épp mond, amit korábban mondott a beszélgetésben, a tanulói profil évfolyama, végül a családi emlékezet."),
    small("A biztosan felismert hang azonosítja a gyereket. A csak valószínű hang legfeljebb a szintet állítja be."),
    small(!data.enabled ? "Az életkor szerinti működés ki van kapcsolva a szerver beállításaiban."
      : data.ask ? "Ha nem tudja, megkérdezi, ki van ott, és csak új játékostól az életkorát is. Ha nem kap választ, a legkisebbeknek való tartalommal folytatja, és abban a beszélgetésben nem kérdez többet."
        : "Ha nem tudja, nem kérdez rá, hanem a legkisebbeknek való tartalmat használja."),
    small("Az amőba és a memória kérdés nélkül indul: ha nem tudja az életkort, közepes (7-9 éves) szinten."),
    el("details", "", el("summary", "", "Így kérdez"), ...Object.values(data.questions).flat().map(small)),
    ...(data.children.length ? data.children.map(c => row(el("strong", "", c.name), badge(c.age + " év"), small(c.band + " éves sáv, " + c.source + (c.language ? ", tanult nyelv: " + c.language : ""))))
      : [small("Még egy gyerek életkorát sem ismeri. A Család fülön megadható.")])));

  view.append(mode("story", "Népmesék, mondák és mítoszok rövid vázlata. Ezekből választ, ha a gyerek nem mond témát, vagy csak annyit kér, hogy magyar, székely vagy görög legyen. Korosztályonként szabályok is vannak a nyelvről, a hosszról és a kerülendő dolgokról.",
    "A mese szövege, minden alkalommal. Ha a gyerek maga mond témát, a történet is. Nyitott táblánál a jelenetek képeit is a modell választja.",
    [checked("story"), table("story"), browse("story")]));
  const c = data.curriculum;
  view.append(mode("learning", "Témák hat tantárgyból: " + c.linked + " a tantervhez kötődik, " + c.extra + " azon felüli. Ide tartozik a tanulói profil és a korábbi órák jegyzete is.",
    "A magyarázat, a példák és a kérdések. Ezeket tanár nem ellenőrizte.",
    [small("Tanterv: " + c.name + ", " + c.source + ", megnézve: " + c.checked + ". " + c.note), checked("learning"), table("learning"), browse("learning")]));
  view.append(mode("riddle", "Találós kérdések tippekkel és megfejtéssel. Egy kérdés több sávban is szerepelhet.",
    "Semmi. A kérdést, a tippet és az értékelést a szerver adja, a modell nem vesz részt benne.", [checked("riddle"), table("riddle"), browse("riddle")]));
  view.append(mode("quiz", "Ismeretterjesztő kérdések három válasszal, magyarázattal és forrással.",
    "Semmi. A kérdést és az értékelést a szerver adja. Tantárggyal kérve („kvízezzünk matekból”) viszont tanulás indul, ott a modell kérdez.",
    [checked("quiz"), table("quiz"), browse("quiz")]));
  view.append(mode("game", "Szókitaláló: szavak három tippel. A memória és az amőba szabályai a szerverben vannak, ezekhez nyitott tábla kell.",
    "Semmi. A játékot a szerver vezeti, a modell nem vesz részt benne.", [checked("game"), table("game"), browse("game")]));
  view.append(mode("language", "Angol és német: három szó vagy mondat egy körben, utána kérdések. A német főnevek névelővel és többes számmal hangzanak el. A gyerek magyarul vagy sorszámmal válaszol, a kiejtését nem értékeli.",
    "Semmi. A kérdést és az értékelést a szerver adja. Csak olyan robothanggal indul el, amelyik idegen nyelven is jól beszél.",
    [checked("language"), table("language"), browse("language")]));
  view.append(mode("routine", "Reggeli és esti készülődés, fogmosás, rendrakás, táskapakolás lépésenként. A nagyobbak is a 7-9 évesekét kapják. Időzítőt bárki kérhet: három percig a robot szól, hosszabb időt nyitott tábla mér, legfeljebb egy órát.",
    "Semmi. A lépéseket és az időt a szerver kezeli. A szerver újraindítása törli a futó időzítőt.", [checked("routine"), table("routine"), browse("routine")]));

  function browse(key) {
    const list = el("div", "stack"), search = input("search", "", {placeholder: "Keresés"});
    const band = select(data.bands.map(b => [b.id, b.id + " év (" + b.label + ")"]));
    let rows = [];
    const draw = () => {
      const needle = search.value.toLocaleLowerCase("hu");
      const hits = rows.filter(r => JSON.stringify(Object.values(r)).toLocaleLowerCase("hu").includes(needle));
      list.replaceChildren(small(hits.length + " találat"), ...hits.map(r => {
        const box = el("details", "", el("summary", "", (r.active ? "" : "⏸ ") + (r.title || r.question || r.word || (r.subject || r.language) + ": " + r.text)));
        if (key === "story") box.append(line("Műfaj:", r.kind), line("Vázlat:", r.seed));
        else if (key === "routine") box.append(line("Kezdés:", r.start), ...r.steps.map((s, i) => line(i + 1 + ".", s)), line("Befejezés:", r.end));
        else if (key === "learning") box.append(line("Szint:", r.level), line("Tanterv:", r.curriculum || "tanterven felüli"));
        else if (key === "language") box.append(line("Fajta:", r.category), ...r.words.map(w =>
          line(w.say + (w.plural ? " (" + w.plural + ")" : "") + ":", [w.means, ...w.accept].join(", "))));
        else if (key === "game") box.append(line("Fajta:", r.category), line("Tippek:", r.clues.join(" / ")), line("Elfogadja még:", r.accept.join(", ") || "–"));
        else {
          box.append(line("Megfejtés:", ((r.picture || "") + " " + r.answer).trim()));
          if (r.wrong) box.append(line("Rossz válaszok:", r.wrong.join(", ")));
          box.append(line("Elfogadja még:", r.accept.join(", ") || "–"));
          if (r.hints) box.append(line("Tippek:", r.hints.join(" / ")));
          box.append(line("Magyarázat:", r.explanation));
        }
        const c = r.check;
        box.append(line("Eredet:", r.origin), line("Forrás:", r.source),
          line("Ellenőrzés:", c.text + (c.score == null ? "" : ", " + c.score + "/10") + (c.date ? ", " + c.date : "") + (c.note ? ". " + c.note : "")),
          small(r.id + (r.difficulty ? ", nehézség: " + r.difficulty + "/3" : "")));
        return box;
      }));
    };
    const load = async () => {
      const wanted = band.value;
      const loaded = await api("kids/items?" + new URLSearchParams({mode: key, band: wanted}));
      if (wanted === band.value) { rows = loaded; draw(); }
    };
    band.onchange = () => load().catch(showError);
    search.oninput = draw;
    return el("details", "", el("summary", "", "Böngészés"), row(field("Korosztály", band), field("Keresés", search)), button("Mutasd", load), list);
  }

  const rules = card(title("Szabályok korosztályonként"), small("Szó szerint ezt kapja a modell a meséhez és a tanuláshoz."));
  for (const b of data.bands) rules.append(el("details", "", el("summary", "", b.id + " év: " + b.label), line("Nyelv:", b.language),
    line("Mese:", b.story), line("Kerülendő:", b.avoid), line("Tanulás:", b.learning)));
  view.append(rules);

  const recent = card(title("Az elmúlt hét alkalmai"));
  if (!sessions.length) recent.append(small("Még nem volt ilyen alkalom, vagy ki van kapcsolva az előzmények mentése."));
  for (const s of sessions) recent.append(el("details", "", el("summary", "", when(s.ts) + ", " + kidsModes[s.mode]),
    ...s.ages.map(a => line("Életkor:", (a.child ? a.child + ", " : "") + (a.age == null ? "" : a.age + " év, ") + (a.band ? a.band + " éves sáv, " : "") + a.source)),
    ...s.items.map(text => el("p", "", text))));
  view.append(recent);
}

// Per-device voice (TTS router, type: multi). The voice comes first; the engine is a detail.
async function voiceSettings(view) {
  const data = await api("tts");
  if (!data.enabled) return;
  const box = card(title("Robot hangja"), small("Válassz egy hangot, hallgasd meg, aztán mentsd. A robot a következő mondatától már így beszél."));
  const ids = Object.keys(data.devices);
  if (!ids.length) box.append(empty());
  ids.forEach((id, index) => {
    const d = data.devices[id];
    const catalog = data.modules[d.module];
    const engineLabel = name => catalog.engines.find(e => e.id === name).label;
    const options = catalog.engines.flatMap(e => {
      const voices = e.voices.map(v => ({...v, engine: e}));
      // The configured default may be missing from the list. The server knows it as no voice.
      return voices.some(v => v.id === e.default_voice) ? voices : [...voices, {id: null, name: e.label + " alaphangja", engine: e}];
    });
    const saved = options.find(o => o.engine.id === d.engine && o.id === d.voice) || options.find(o => o.engine.id === d.engine && o.id === null);
    let chosen = saved;
    const details = el("details");
    const showDetails = () => details.replaceChildren(el("summary", "", "Részletek"), small([
      "Hangmotor: " + chosen.engine.label,
      chosen.engine.price_per_m != null ? "≈ $" + chosen.engine.price_per_m + " / 1M karakter" : "",
      chosen.engine.available ? "" : "nem elérhető: " + chosen.engine.reason,
      "alapértelmezés: " + engineLabel(catalog.default),
      "tartalék, ha nem szólal meg: " + (catalog.fallback.map(engineLabel).join(", ") || "nincs")].filter(Boolean).join(" · ")));
    showDetails();
    const list = el("div", "voices", ...options.map(o => {
      const radio = input("radio", "", {name: "voice-" + index, checked: o === saved, disabled: !o.engine.available});
      radio.onchange = () => { chosen = o; showDetails(); };
      const notes = [o.description, o.engine.dev_only && "csak fejlesztéshez", !o.engine.available && "most nem elérhető"];
      return el("label", "", radio, el("span", "", el("strong", "", o.name), ...(o === saved ? [" ", badge("most")] : []),
        small(notes.filter(Boolean).join(" · "))));
    }));
    const request = () => ({device: id, engine: chosen.engine.id, voice: chosen.id});
    const player = Object.assign(el("audio"), {controls: true, preload: "none", hidden: true});
    let previewUrl;
    const play = async story => {
      statusLine.textContent = "Hangminta készül…";
      const blob = await api("tts/preview", "POST", {...request(), story}, true);
      if (!player.isConnected) return;
      statusLine.textContent = "";
      if (previewUrl) {
        URL.revokeObjectURL(previewUrl);
        previewUrls.delete(previewUrl);
      }
      previewUrl = URL.createObjectURL(blob);
      previewUrls.add(previewUrl);
      player.src = previewUrl;
      player.hidden = false;
      return player.play();
    };
    const origin = d.selection ? (d.selection.by === "voice" ? "szóban kérték" : "itt beállítva") : "alapértelmezett";
    box.append(el("section", "stack",
      el("strong", "", (ids.length > 1 ? (d.name || id) + " · " : "") + "Most: " + (saved ? saved.name : "–") + " (" + origin + ")"),
      list,
      el("div", "row actions", button("Meghallgatás", () => play(false)), button("Mese-minta", () => play(true)),
        button("Mentés", () => {
          if (chosen === saved && d.selection) throw new Error("Nincs változás.");
          return change("tts", "PUT", request());
        }, "primary"),
        ...(d.selection ? [button("Vissza az alapra", () => change("tts", "DELETE", {device: id}))] : [])),
      player, details));
  });
  view.append(box);
}

async function voiceUsage(view) {
  const data = await api("tts");
  if (!data.enabled) return;
  const engines = Object.values(data.modules).flatMap(c => c.engines);
  const labels = Object.fromEntries(engines.map(e => [e.id, e.label]));
  const table = el("table");
  table.append(el("tr", "", ...["Motor", "Karakter", "Mondat", "Első hang átl.", "max", "Hiba", "Tartalék", "Cache", "Költség"].map(h => el("th", "", h))));
  for (const [id, r] of Object.entries(data.metrics.engines)) {
    table.append(el("tr", "", ...[labels[id] || id, r.chars.toLocaleString("hu-HU"), r.segments,
      r.ttfa_ms_avg != null ? r.ttfa_ms_avg + " ms" : "–", r.ttfa_ms_max + " ms", r.errors, r.fallbacks, r.cache_hits,
      r.cost_usd != null ? "$" + r.cost_usd.toFixed(2) : "–"].map(v => el("td", "", String(v)))));
  }
  view.prepend(card(title("Hanghasználat (utolsó " + data.metrics.days + " nap)"), table,
    small("Költség = karakterszám × listaár; becslés, nem számla."),
    el("details", "", el("summary", "", "Hangmotorok licence"),
      ...[...new Set(engines.map(e => e.label + ": " + e.license))].map(line => el("p", "", line)))));
}

async function modelSettings(view) {
  const data = await api("model");
  if (!data.available) return;
  const choice = select(data.models.map(m => [m.id, m.label]), data.model);
  view.append(card(title("Nyelvi modell"),
    small("Most: " + data.label + (data.source === "admin" ? " (az admin panelen beállítva)." : " (a szerver alapbeállítása).")),
    field("Modell", choice),
    small("Minden robotra érvényes, a következő beszélgetéstől; újraindítás nem kell." +
      (data.vision ? " A képeket is ez a modell értelmezi." : "")),
    row(button("Mentés", () => {
      if (!choice.value || choice.value === data.model) throw new Error("Nincs változás.");
      statusLine.textContent = "Ellenőrzés…";
      return change("model", "PUT", {model: choice.value});
    }, "primary"))));
}

// How long Robi waits for the rest of a sentence. One setting for the server; the numbers below belong to the chosen household.
async function turnEndPage(view) {
  const data = await api("turn-end");
  if (!data.available) return view.append(small("Ennél a szervernél a beszéd végét nem ez a rendszer dönti el, itt nincs mit beállítani."));
  const mp = value => value.toLocaleString("hu-HU") + " mp";
  view.append(small("Ennyi csend után veszi úgy Robi, hogy a gyerek befejezte. Minden robotra érvényes, a következő mondattól; újraindítás nem kell."));
  const fields = [], switches = [];
  for (const group of data.groups) {
    const list = el("div", "waits");
    for (const item of group.rows) {
      const box = input("number", String(item.value), {min: item.min, max: item.max, step: "0.1", inputMode: "decimal"});
      const reset = button("Alap", () => { box.value = String(item.default); });
      reset.setAttribute("aria-label", item.label + ": alapérték vissza");
      fields.push([item, box]);
      list.append(el("div", "wait", el("label", "", el("strong", "", item.label), box),
        reset, small(item.note + " Alap: " + mp(item.default) + (item.changed ? " · módosítva" : ""))));
    }
    view.append(card(title(group.title), list));
  }
  const options = card(title("Kísérleti kapcsolók"));
  for (const item of data.switches) {
    const box = input("checkbox", "on", {checked: item.value});
    switches.push([item, box]);
    options.append(el("label", "", box, item.label), small(item.note + " Alap: " + (item.default ? "be" : "ki") + "."));
  }
  const save = () => {
    const body = {}, waits = {};
    for (const [item, box] of fields) {
      if (box.value === "") throw new Error("„" + item.label + "”: adj meg egy számot.");
      const value = Number(box.value);
      if (value !== item.value) waits[item.name] = value === item.default ? null : value;
    }
    if (Object.keys(waits).length) body.waits = waits;
    for (const [item, box] of switches)
      if (box.checked !== item.value) body[item.name] = box.checked === item.default ? null : box.checked;
    if (!Object.keys(body).length) throw new Error("Nincs változás.");
    return change("turn-end", "PUT", body);
  };
  view.append(options, row(button("Mentés", save, "primary"),
    remove("Minden vissza alapra", "Minden várakozás és kapcsoló visszaáll az alapértékre. Mehet?", "turn-end", {})));
  const stats = await api("turn-stats");
  if (!view.isConnected) return;
  const edges = stats.edges.map(mp), spans = ["< " + edges[0], ...edges.slice(1).map((edge, i) => edges[i] + " – " + edge), "> " + edges.at(-1)];
  const numbers = card(title("Számok ebben a háztartásban"),
    small("Csak számok, szöveg és hang nélkül" + (stats.since ? ", " + when(new Date(stats.since * 1000).toISOString()) + " óta (UTC)" : "") +
      ". „Folytatta”: Robi túl hamar vette befejezettnek. „Sürgette”: „hahó, ott vagy?” várakozás közben. A folytatások nagy része csak bekapcsolt „" + data.switches[0].label + "” mellett látszik."));
  const early = stats.early, seconds = value => value === null ? "–" : mp(value);
  if (early.on.turns || early.off.turns)
    numbers.append(small("Előre gondolkodás: ennyi idő telt el az utolsó szótól Robi hangjáig, csak azokban a fordulókban, ahol számíthat." +
      (early.drafts ? " Előre elkezdett válasz: " + early.drafts + ", ebből felhasználta: " + early.used + "." : "")),
      el("table", "", el("tr", "", ...["Kapcsoló", "Fordulók", "Jellemző várakozás", "Tízből kilenc ez alatt"].map(h => el("th", "", h))),
        ...[["Be", early.on], ["Ki", early.off]].map(([name, r]) => el("tr", "", ...[name, String(r.turns), seconds(r.median), seconds(r.slow)].map(v => el("td", "", v))))));
  if (stats.rows.length) {
    numbers.append(el("table", "", el("tr", "", ...["Helyzet", "Mondat", "Fordulók", "Folytatta", "Összefűzve", "Sürgette", ...spans.map(s => "Szünet " + s)].map(h => el("th", "", h))),
      ...stats.rows.map(r => el("tr", "", ...[r.situation, r.kind, r.turns, r.cut, r.joined, r.slow, ...r.pauses].map(v => el("td", "", String(v)))))),
      row(remove("Számok nullázása", "Ennek a háztartásnak a számai törlődnek, és nem hozhatók vissza. Mehet?", "turn-stats", {})));
  } else numbers.append(empty());
  view.append(numbers);
}

// The running note of what the child wants: core/admin/thread.py
async function threadPage(view) {
  const data = await api("thread");
  const pick = select(data.modes.map(m => [m.name, m.label]), data.mode), note = small("");
  const tell = () => { note.textContent = data.modes.find(m => m.name === pick.value).note; };
  pick.addEventListener("change", tell);
  tell();
  view.append(card(title("Fonal"),
    small("Robi háttérben vezetett jegyzete arról, mit szeretne a gyerek, és mi hiányzik még belőle. Minden robotra érvényes, a következő mondattól; újraindítás nem kell."),
    field("Állás", pick), note, row(button("Mentés", () => change("thread", "PUT", {mode: pick.value}), "primary"))));
  const {days} = await api("thread-days");
  if (!view.isConnected) return;
  const value = (n, unit = "") => n === null || n === undefined ? "–" : n.toLocaleString("hu-HU") + unit;
  const names = Object.fromEntries(data.modes.map(m => [m.name, m.label]));
  view.append(card(title("Napok"),
    small("A válaszok szavaiból számolva, ezért közelítő, de a bekapcsolás előtti napokkal is összevethető. A költség az egész szerveré."),
    days.length ? el("table", "", el("tr", "", ...["Nap", "Fonal", "Fordulók", "Nem értette", "Kétszer egymás után", "Visszakérdezett", "Teljesült kérés", "Forduló kérésenként", "Jegyzet ideje", "Jegyzet ára"].map(h => el("th", "", h))),
      ...days.map(d => el("tr", "", ...[d.date, d.modes.map(m => names[m] || m).join(", "), value(d.turns), value(d.unclear), value(d.twice), value(d.back), value(d.done), value(d.taken), value(d.seconds, " mp"), value(d.usd, " $")].map(v => el("td", "", v))))) : empty()));
}

// What the robot uses, for the whole server. Numbers only: core/admin/usage.py
let usageBy = "day";
async function usagePage(view) {
  const data = await api("usage?by=" + usageBy);
  const number = (value, digits = 0) => value.toLocaleString("hu-HU", {maximumFractionDigits: digits});
  const usd = value => value.toLocaleString("hu-HU", {minimumFractionDigits: 2, maximumFractionDigits: 2}) + " USD";
  const units = {
    bytes: v => v >= 2 ** 30 ? number(v / 2 ** 30, 1) + " GB" : number(v / 2 ** 20) + " MB", percent: v => number(v, 1) + "%",
    rate: v => number(v / 1024, 1) + " kB/mp", number: v => number(v, 1), celsius: v => number(v) + " °C"};
  const bar = (label, text, part) => el("div", "bar", el("span", "", label), el("strong", "", text),
    Object.assign(el("progress"), {max: 100, value: Math.min(100, part), ariaLabel: label}));
  const fold = (label, ...items) => el("details", "folded", el("summary", "", label), el("div", "stack", ...items));
  const table = (heads, rows) => el("table", "", el("tr", "", ...heads.map(h => el("th", "", h))),
    ...rows.map(r => el("tr", "", ...r.map(v => el("td", "", v)))));
  const shares = used => used.parts.map(p => bar(p.label, number(p.share, 1) + "% · " + number(p.calls) + " hívás", p.share));

  for (const text of data.warnings) view.append(el("p", "warning", text));
  view.append(row(...[["day", "Napi"], ["week", "Heti"]].map(([by, label]) => {
    const choose = button(label, () => { usageBy = by; return refresh(); }, by === data.by ? "primary" : "");
    choose.setAttribute("aria-pressed", by === data.by);
    return choose;
  })));

  const claude = card(title("Claude"));
  if (data.problem) claude.append(el("p", "", data.problem));
  const until = ts => new Date(ts * 1000).toLocaleString("hu-HU", {weekday: "long", hour: "2-digit", minute: "2-digit"});
  const windows = [["five_hour", "5 órás keret"], ["week", "Heti keret"]].filter(([name]) => data.windows[name]).map(([name, label]) => {
    const {full, resets} = data.windows[name];
    return full === null ? small(label + ": azóta újraindult, a következő válasznál derül ki, hol tart.")
      : bar(label, full + "%" + (resets ? " · újraindul: " + until(resets) : ""), full);
  });
  if (windows.length) claude.append(...windows,
    small("Ez az egész előfizetés, a fejlesztés is benne van. Az utolsó robotválasz idején mért érték."));
  if (!data.problem) {
    claude.append(el("p", "", "Robi része a heti keretből: ", el("strong", "", data.share === null ? "még nem ismert" : "kb. " + number(data.share, 1) + "%")));
    claude.append(el("div", "grid", ...[["Ma", data.today], ["Ez a hét", data.week]].map(([label, used]) => el("section", "stack",
      row(el("h3", "", label), el("strong", "", number(used.calls) + " hívás · " + usd(used.usd))),
      ...(used.calls ? [...shares(used), fold("Részletek", table(["Szöveg", "Token"], used.tokens.map(t => [t.label, number(t.count)])),
        ...(used.others.calls ? [small("Más programok ugyanezen az átjárón, a fentiekben nincs benne: " + number(used.others.calls) + " hívás, " + usd(used.others.usd) + ".")] : []))]
        : [small("Még nem volt hívás.")])))));
    claude.append(small("Az összeg API-áras érték: becslés, az előfizetésben nem külön fizeted. Az arányok ebből az értékből készülnek. " +
      "Eldobott gondolat: Robi előre elkezdte a választ, de a gyerek folytatta. Készenlét: óránként egy apró hívás, hogy a következő beszélgetés olcsóbban és gyorsabban induljon."));
    const most = Math.max(...data.periods.map(p => p.claude.usd));
    claude.append(fold(data.by === "day" ? "Az elmúlt 14 nap" : "Az elmúlt 8 hét", small("Koppints egy sorra, és látszik, mire ment el."), ...data.periods.map(p =>
      p.claude.calls ? fold(bar(p.label, number(p.claude.calls) + " hívás · " + usd(p.claude.usd), most ? 100 * p.claude.usd / most : 0), ...shares(p.claude))
        : small(p.label + ": nem volt hívás"))));
    claude.lastChild.open = true;
  }
  view.append(claude);

  const longest = Math.max(...data.periods.map(p => p.minutes));
  view.append(card(title("Beszéd"), small("Ennyi beszédet írt át szöveggé a felismerő" + (data.speech ? ", és ennyi betűt mondott ki Robi." : ".")),
    ...(longest ? data.periods.map(p => bar(p.label, number(p.minutes, 1) + " perc" + (data.speech ? " · " + number(p.characters) + " betű" : ""), 100 * p.minutes / longest))
      : [small("Ebben az időszakban nem volt beszéd.")])));

  const pi = card(title("Raspberry Pi"));
  if (data.now.length) pi.append(row(...data.now.map(n => badge(n.label + ": " + units[n.unit](n.value)))));
  const cell = (r, state) => r[state] ? [r[state].average, r[state].extreme].map(v => units[r.unit](v).replaceAll(" ", "\u00a0")).join(" / ") : "–";
  const measured = data.periods.filter(p => p.machine.length).map(p => [p.label, Object.assign(
    table(["Átlag / csúcs", "Pihenve", "Beszélgetés közben"], p.machine.map(r => [r.label, cell(r, "rest"), cell(r, "talk")])), {className: "narrow"})]);
  if (measured.length) {
    const [[label, latest], ...older] = measured;
    pi.append(el("h3", "", label), latest,
      small("Csúcs: a legnagyobb percnyi érték, a szabad memóriánál és a szabad helynél a legkisebb. A processzor egy mag százalékában értendő; a gépnek négy magja van."));
    if (older.length) pi.append(fold(data.by === "day" ? "Korábbi napok" : "Korábbi hetek", ...older.map(([name, numbers]) => fold(name, numbers))));
  } else pi.append(small("Még nincs mérés. Az első percek után itt lesznek a számok."));
  view.append(pi);
}

// What an owner looks for first: how the robot speaks and which model thinks for it.
async function robotPage(view) {
  if ((await api("settings")).tts_voice_enabled) await voiceSettings(view);
  else view.append(card(title("Robot hangja"), small("Ennél a robotnál a hang a szerver alapbeállítása, itt nem választható.")));
  if (view.isConnected) await modelSettings(view);
}

async function settings(view) {
  const {tts_voice_enabled, ...data} = await api("settings");
  view.append(small("Csak olvasható · A bizalmas értékeket elrejtettük."));
  const labels = {selected_module: "Aktív modulok", functions: "Bekapcsolt eszközök (szerver)",
    plugins: "Bővítmények beállításai (csak a bekapcsoltak)", limits: "Korlátok",
    LLM: "Használt LLM-ek", ASR: "Használt beszédfelismerők", TTS: "Használt hangok", VLLM: "Használt képértők",
    prompt_length: "Alaputasítás hossza (karakter)", usage: "Használat", "households.yaml": "Háztartások és profilok",
    memories: "Emlékek", history: "Előzmények", admin: "Vezérlőpult"};
  for (const [key, value] of Object.entries(data)) view.append(card(title(labels[key] || key), pretty(value)));
  if (tts_voice_enabled && view.isConnected) await voiceUsage(view);
}

const otaStates = {
  offered: "Felajánlva", declined: "Elutasítva", deferred: "Elhalasztva",
  downloading: "Letöltés", verifying: "Ellenőrzés", installed: "Telepítve",
  healthy: "Rendben működik", rolled_back: "Automatikus visszaállás",
  failed: "Sikertelen", manual_return: "Kézi visszaállás"
};
const otaChannels = [["stable", "Stabil"], ["beta", "Béta"]];
const otaDate = timestamp => new Date(timestamp * 1000).toLocaleString("hu-HU");

async function firmware(view) {
  const data = await api("ota");
  if (!data.enabled) return;
  const {releases, devices, signing_keys} = data;
  const releaseStatus = release => {
    if (release.admin_revoked) return "kiadás visszavonva";
    if (release.key_revoked) return "kulcs visszavonva";
    if (release.signature_invalid) return "érvénytelen aláírás";
    if (!release.board_verified) return "hardver-ellenőrzés szükséges";
    return "";
  };
  const versions = Object.fromEntries(releases.map(release =>
    [release.sha256, [release.version, releaseStatus(release)].filter(Boolean).join(" · ")]));
  const trusted = releases.filter(release => !releaseStatus(release));
  const bundle = input("file", "", {accept: ".tar"});
  const upload = button("Csomag feltöltése", async () => {
    if (!bundle.files.length) throw new Error("Válassz egy aláírt .tar csomagot.");
    const body = new FormData();
    body.append("bundle", bundle.files[0]);
    const current = generation;
    const response = await fetch("api/" + scoped("ota/releases"), {
      method: "POST", cache: "no-store", headers: {"X-Robi-Admin": "1"}, body
    });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error || (response.status === 413 ? "A csomag túl nagy." : "A feltöltés sikertelen."));
    }
    if (current === generation) await refresh();
  }, "primary");
  const releaseList = el("ul", "", ...releases.map(r => el("li", "",
    versions[r.sha256] + " · " + r.board + " · " + r.size.toLocaleString("hu-HU") + " bájt · " + r.key_id,
    ...(!r.key_revoked && !r.signature_invalid && releaseStatus(r) ? [button("Újraellenőrzés és engedélyezés", async () => {
      if (confirm(r.version + " újbóli engedélyezése az aktuális aláírókulccsal?")) {
        await change("ota/releases/" + r.sha256 + "/reverify", "PUT", {});
      }
    })] : []),
    ...(r.admin_revoked ? [] : [button("Kiadás visszavonása", async () => {
      if (confirm(r.version + " visszavonása? A folyamatban lévő letöltések is leállnak.")) {
        await change("ota/releases/" + r.sha256 + "/revoke", "PUT", {});
      }
    }, "danger")]))));
  view.append(card(title("Kiadások"), row(field("Aláírt .tar csomag", bundle), upload),
    releaseList.children.length ? releaseList : small("Még nincs feltöltött kiadás.")));

  const revokedKeys = signing_keys.filter(key => key.revoked);
  if (revokedKeys.length) {
    view.append(card(title("Visszavont aláírókulcsok"), ...revokedKeys.map(key => row(
      small(key.id), button("Kulcs újbóli engedélyezése", async () => {
        if (confirm(key.id + " újbóli engedélyezése a kiszolgálón található nyilvános kulccsal?")) {
          await change("ota/keys/" + encodeURIComponent(key.id) + "/reenable", "PUT", {});
        }
      }, "danger")))));
  }

  const channels = card(title("Csatornák"));
  for (const board of data.boards) {
    const choices = [["", "Nincs kijelölt kiadás"], ...trusted.filter(r => r.board === board).map(r => [r.sha256, r.version])];
    for (const [channel, label] of otaChannels) {
      const assigned = data.channels[board][channel];
      const options = choices.some(([sha]) => sha === assigned) || !assigned
        ? choices : [...choices, [assigned, versions[assigned]]];
      const picker = select(options, assigned || "");
      if (assigned && !choices.some(([sha]) => sha === assigned)) {
        picker.options[picker.selectedIndex].disabled = true;
      }
      channels.append(row(field(board + " · " + label, picker), button("Kiadás kijelölése", async () => {
        const selection = {board, channel, sha: picker.value || null};
        const confirmation = await api("ota/channel", "POST", selection);
        const affected = confirmation.affected.map(id => (devices[id]?.name || id) + " (" + id + ")");
        const version = versions[selection.sha] || "nincs kijelölt kiadás";
        const detail = affected.length ? "Érintett robotok:\n" + affected.join("\n") : "Nincs érintett robot.";
        if (confirm(label + " · " + board + " → " + version + "\n\n" + detail)) {
          await change("ota/channel", "PUT", {...selection, confirmation});
        }
      })));
    }
  }
  view.append(channels);

  const robots = card(title("Robotok"));
  if (!Object.keys(devices).length) robots.append(empty());
  for (const [id, device] of Object.entries(devices)) {
    const path = "ota/devices/" + encodeURIComponent(id) + "/";
    const enrollmentBoard = select(data.boards.map(board => [board, board]),
      device.enrollment_board || device.board || data.boards[0]);
    const enabled = input("checkbox", "", {checked: !!device.enabled});
    const channel = select(otaChannels, device.channel || "stable");
    const pin = el("select");
    const downgrade = input("checkbox", "", {checked: !!device.downgrade_sha});
    const fillPins = selected => {
      const choices = trusted.filter(r => r.board === enrollmentBoard.value);
      pin.replaceChildren(new Option("Csatorna szerint", ""), ...choices.map(r => new Option(r.version, r.sha256)));
      if (selected && !choices.some(r => r.sha256 === selected)) {
        pin.add(Object.assign(new Option(versions[selected], selected), {disabled: true}));
      }
      pin.value = selected || "";
    };
    fillPins(device.pin);
    enrollmentBoard.onchange = () => { fillPins(""); downgrade.checked = false; };
    pin.onchange = channel.onchange = () => { downgrade.checked = false; };
    const save = button("Mentés", () => change(path + "policy", "PUT", {
      board: enrollmentBoard.value, enabled: enabled.checked, channel: channel.value,
      pin: pin.value || null, allow_downgrade: downgrade.checked
    }), "primary");
    const offer = button("Felajánlás most", () => change(path + "offer-now", "PUT", {}));
    offer.disabled = !device.assignment_eligible;
    const history = el("details", "", el("summary", "", "Frissítési előzmények"));
    for (const event of device.history) {
      history.append(el("p", "", [otaDate(event.received_at), otaStates[event.state], event.target,
        event.progress == null ? null : event.progress + "%", event.reason].filter(Boolean).join(" · ")));
    }
    if (!device.history.length) history.append(empty());
    const arm = device.bootstrap;
    const legacy = el("div", "", el("h4", "", "Egyszeri átállás régi firmware-ről"));
    if (arm) {
      legacy.append(row(small("Élesítve · " + versions[arm.sha] + " · Lejárat " + otaDate(arm.until)
        + " · Letöltés " + arm.downloads + "/3"),
      button("Hatástalanítás", () => change(path + "bootstrap", "PUT", {sha: null}))));
    } else {
      const bootChoices = trusted.filter(r => r.board === device.board && r.version === data.bootstrap_version);
      const boot = select([["", "Válassz kiadást"], ...bootChoices.map(r => [r.sha256, r.version])], "");
      const armButton = button("Élesítés", () => {
        if (confirm(device.name + " (" + id + ") → " + versions[boot.value]
          + "\n\nA robot a következő indításkori ellenőrzéskor megkapja a frissítést."))
          return change(path + "bootstrap", "PUT", {sha: boot.value});
      }, "danger");
      boot.disabled = !device.bootstrap_eligible;
      armButton.disabled = true;
      boot.onchange = () => { armButton.disabled = !boot.value; };
      legacy.append(row(field("Átállási kiadás", boot), armButton));
    }

    robots.append(el("section", "", el("h3", "", device.name + " · " + id),
      small("Futó verzió " + (device.running || "–") + " · Partíció " + (device.slot || "–")
        + " · Jelentett hardver " + (device.board || "–") + " · Állapot " + (otaStates[device.state] || "–") + " · Kijelölt verzió " + (versions[device.sha] || "–")
        + (device.sha && !device.assignment_eligible ? " · jelenleg nem felajánlható" : "")),
      row(field("Aláírt frissítések engedélyezése", enabled), field("Csatorna", channel),
        field("Célhardver", enrollmentBoard), field("Rögzített verzió", pin),
        field("Korábbi vagy azonos verzió felajánlása ehhez a kiadáshoz", downgrade), save, offer),
      small("A csatlakozott robot azonnal ellenőriz, egyébként a következő ellenőrzéskor kapja meg a kérést."),
      ...(device.offer_now ? [small("A felajánlás kérve. A robot a saját feltételei szerint kér jóváhagyást.")] : []),
      history, legacy));
  }
  view.append(robots);
}

tabs.forEach(([label], i) => nav.append(button(label, () => { active = i; return refresh(); })));
document.querySelector("#refresh").onclick = refresh;
api("scopes").then(items => {
  if (items.length > 1 || (items.length && items[0].key !== "legacy")) {
    const picker = select(items.map(s => [s.key, s.device + " · " + s.household + " · " + s.profile]), currentScope());
    picker.onchange = () => {
      const url = new URL(location.href);
      url.searchParams.set("scope", picker.value);
      location.assign(url);
    };
    document.querySelector("#refresh").before(field("Robot", picker));
  }
}).catch(showError);
refresh();
