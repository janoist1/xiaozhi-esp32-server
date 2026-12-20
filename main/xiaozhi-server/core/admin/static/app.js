"use strict";

const page = document.querySelector("#page");
const statusLine = document.querySelector("#status");
const nav = document.querySelector("nav");
const tabs = [
  ["Áttekintés", overview], ["Előzmények", historyPage], ["Emlékek", memories],
  ["Család", family], ["Eszközök (HA)", home], ["Táska", bag],
  ["Napló", logs], ["Beállítások", settings]
];
let active = 0, generation = 0, interval;
const filters = {};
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
async function api(path, method = "GET", data) {
  const opts = {method, cache: "no-store"};
  if (data) {
    opts.headers = {"Content-Type": "application/json", "X-Robi-Admin": "1"};
    opts.body = JSON.stringify(data);
  }
  const response = await fetch("api/" + path, opts);
  if (!response.ok) {
    const message = await response.json().catch(() => ({}));
    throw new Error(message.error || "A kérés sikertelen (" + response.status + ").");
  }
  return response.json();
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

async function overview(view) {
  const info = await api("overview");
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
    flags.append(remove("Forduló törlése", "Törlöd ezt a fordulót?", "history", {date: item.ts.slice(0, 10), id: item.id}));
    box.append(latency(item.latency), flags);
  }
  return box;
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
  const [all, days, families, info] = await Promise.all([api("memories"), api("days"), api("family"), api("overview")]);
  const names = [...new Set([...Object.keys(families), ...days.flatMap(day => day.households)])];
  householdPicker(view, names, (content, household) => {
    const data = all[household] || {notes: [], digested_days: []};
    const options = days.filter(d => d.households.includes(household) && d.date < info.today)
      .map(d => [d.date, d.date + (data.digested_days.includes(d.date) ? " · kész" : "")]);
    if (options.length) {
      const date = select(options);
      const run = button("Újra összefoglal", async () => {
        if (!confirm("A gépi emlékek helyére új összefoglaló készül. A kézi módosítások megmaradnak. Folytatod?")) return;
        statusLine.textContent = "Összefoglalás folyamatban…";
        await change("memories/digest", "POST", {household, date: date.value});
      }, "primary");
      content.append(el("div", "filters", field("Lezárt nap", date), run, button("Alaphelyzet", () => {
        if (confirm("Törlöd a nap gépi emlékeit? Mikrobi a következő feldolgozáskor újra összefoglalja."))
          return change("memories/reset", "POST", {household, date: date.value});
      })));
    }
    if (!data.notes.length) content.append(empty());
    for (const note of data.notes.sort((a, b) => b.date.localeCompare(a.date))) {
      const text = Object.assign(el("textarea"), {value: note.text, maxLength: 160});
      const date = input("date", note.date, {max: info.today});
      const importance = select([[1, "1 · Alacsony"], [2, "2 · Közepes"], [3, "3 · Magas"]], note.importance);
      const target = {household, id: note.id};
      content.append(card(row(field("Dátum", date), field("Fontosság", importance)),
        field(note.edited ? "Emlék · szerkesztve" : "Emlék", text),
        row(button("Mentés", () => change("memories", "PUT", {...target, text: text.value,
          date: date.value, importance: Number(importance.value)}), "primary"),
        remove("Törlés", "Törlöd ezt az emléket?", "memories", target))));
    }
  });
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
async function settings(view) {
  const data = await api("settings");
  view.append(small("Csak olvasható · A bizalmas értékeket elrejtettük."));
  const labels = {selected_module: "Aktív modulok", plugins: "Bővítmények", limits: "Korlátok",
    prompt_length: "Alaputasítás hossza (karakter)", usage: "Használat", "households.yaml": "Háztartások és profilok",
    memories: "Emlékek", history: "Előzmények", admin: "Vezérlőpult"};
  for (const [key, value] of Object.entries(data)) view.append(card(title(labels[key] || key), pretty(value)));
}

tabs.forEach(([label], i) => nav.append(button(label, () => { active = i; return refresh(); })));
document.querySelector("#refresh").onclick = refresh;
refresh();
