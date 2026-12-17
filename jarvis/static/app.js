// Jarvis web app. No build step: plain JavaScript talking to /api.
// Everything Jarvis keeps can be viewed and edited here by hand.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const pages = { today: "Today", chat: "Chat", lists: "Lists", trackers: "Trackers", more: "More" };
let current = "today";
let weekStart = null; // ISO date the Today page starts at (null = today)

// After an update, a page that was already open is still running the old code. When the
// server reports a new version, reload once to pick up the new app.
let loadedVersion = document.querySelector('meta[name="jarvis-version"]')?.content || null;
function checkVersion(v) {
  if (!v) return;
  if (!loadedVersion) { loadedVersion = v; return; }
  if (v !== loadedVersion && sessionStorage.getItem("jarvis-reloaded-for") !== v) {
    sessionStorage.setItem("jarvis-reloaded-for", v);
    location.reload();
  }
}
async function api(path, opts = {}) {
  const init = { credentials: "same-origin", ...opts };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers = { "Content-Type": "application/json" };
    delete init.json;
  }
  const res = await fetch(path, init);
  checkVersion(res.headers.get("X-Jarvis-Version"));
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("signed out"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Error ${res.status}`);
  return data;
}
const post = (p, json = {}) => api(p, { method: "POST", json });
const put = (p, json = {}) => api(p, { method: "PUT", json });
const del = (p) => api(p, { method: "DELETE" });

function toast(text) {
  const t = $("#toast"); t.textContent = text; t.classList.remove("hidden");
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.add("hidden"), 3500);
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const todayISO = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };
const addDays = (iso, n) => { const d = new Date(iso + "T12:00:00"); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10); };
const nowLocal = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); };
const shortDate = (iso) => new Date(iso + "T12:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
const clock12 = (hhmm) => { if (!hhmm) return ""; let [h, m] = hhmm.split(":").map(Number); const ap = h >= 12 ? "PM" : "AM"; h = h % 12 || 12; return `${h}:${String(m).padStart(2, "0")} ${ap}`; };
async function guarded(fn) { try { return await fn(); } catch (err) { if (err.message !== "signed out") toast(err.message); throw err; } }

// --- sheets (forms and confirmations) -----------------------------------------------------
// fields: {name, label, type: text|textarea|date|time|datetime|checkbox|select|days|number|dates, value, options, placeholder, show(values)}
function openSheet({ title, fields = [], actions = [], note = "" }) {
  const sheet = $("#sheet");
  const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
  const fieldHtml = (f) => {
    const id = `f-${f.name}`, v = f.value ?? "";
    let input;
    switch (f.type) {
      case "textarea": input = `<textarea id="${id}" rows="3" placeholder="${esc(f.placeholder)}">${esc(v)}</textarea>`; break;
      case "checkbox": return `<label class="check" data-field="${f.name}"><input type="checkbox" id="${id}" ${v ? "checked" : ""}> ${esc(f.label)}</label>`;
      case "select": input = `<select id="${id}">${f.options.map(([val, lab]) => `<option value="${esc(val)}" ${String(val) === String(v) ? "selected" : ""}>${esc(lab)}</option>`).join("")}</select>`; break;
      case "days": {
        const on = new Set(String(v).split(",").map((d) => d.trim()));
        input = `<div class="chips" id="${id}">${DAYS.map((d) => `<button type="button" class="chip ${on.has(d) ? "on" : ""}" data-day="${d}">${d[0].toUpperCase() + d.slice(1, 2)}</button>`).join("")}</div>`; break;
      }
      case "dates": input = `<div class="dates" id="${id}">${(v || []).map((d) => `<span class="date-tag" data-date="${d}">${d} <b>×</b></span>`).join("")}
          <input type="date" class="date-add"></div>`; break;
      case "datetime": input = `<input id="${id}" type="datetime-local" value="${esc(v)}">`; break;
      default: input = `<input id="${id}" type="${f.type || "text"}" value="${esc(v)}" placeholder="${esc(f.placeholder)}" ${f.type === "number" ? 'inputmode="numeric"' : ""}>`;
    }
    return `<label class="field" data-field="${f.name}"><span>${esc(f.label)}</span>${input}</label>`;
  };
  sheet.innerHTML = `<div class="sheet-head"><h2>${esc(title)}</h2><button class="icon-btn close" aria-label="Close">✕</button></div>
    ${note ? `<p class="sheet-note">${esc(note)}</p>` : ""}
    <form class="sheet-body">${fields.map(fieldHtml).join("")}
    <div class="sheet-actions">${actions.map((a, i) => `<button type="${a.primary ? "submit" : "button"}" class="btn ${a.primary ? "primary" : ""} ${a.danger ? "danger" : ""}" data-i="${i}">${esc(a.label)}</button>`).join("")}</div></form>`;
  const values = () => {
    const out = {};
    for (const f of fields) {
      const el = $(`#f-${f.name}`, sheet);
      if (!el) continue;
      if (f.type === "checkbox") out[f.name] = el.checked;
      else if (f.type === "days") out[f.name] = $$(".chip.on", el).map((c) => c.dataset.day).join(",");
      else if (f.type === "dates") out[f.name] = $$(".date-tag", el).map((t) => t.dataset.date);
      else if (f.type === "number") out[f.name] = el.value === "" ? null : Number(el.value);
      else out[f.name] = el.value;
    }
    return out;
  };
  const refreshVisibility = () => {
    const v = values();
    for (const f of fields) if (f.show) $(`[data-field="${f.name}"]`, sheet)?.classList.toggle("hidden", !f.show(v));
  };
  // Handlers are assigned (not added) so each sheet replaces the previous one's.
  sheet.oninput = refreshVisibility;
  sheet.onchange = (e) => {
    if (e.target.classList.contains("date-add") && e.target.value) {
      const d = e.target.value; e.target.value = "";
      if (!$(`[data-date="${d}"]`, e.target.parentElement))
        e.target.insertAdjacentHTML("beforebegin", `<span class="date-tag" data-date="${d}">${d} <b>×</b></span>`);
    }
    refreshVisibility();
  };
  sheet.onclick = (e) => {
    const chip = e.target.closest(".chip"); if (chip) { chip.classList.toggle("on"); refreshVisibility(); }
    const tag = e.target.closest(".date-tag"); if (tag) tag.remove();
  };
  const close = () => { sheet.classList.add("hidden"); $("#sheet-backdrop").classList.add("hidden"); sheet.innerHTML = ""; };
  const run = async (a) => {
    const btns = $$(".sheet-actions .btn", sheet); btns.forEach((b) => (b.disabled = true));
    try { const keep = await a.run(values()); if (keep !== true) close(); }
    catch (err) { if (err.message !== "signed out") toast(err.message); }
    finally { btns.forEach((b) => (b.disabled = false)); }
  };
  $(".sheet-body", sheet).addEventListener("submit", (e) => { e.preventDefault(); const a = actions.find((x) => x.primary); if (a) run(a); });
  $$(".sheet-actions .btn", sheet).forEach((b) => { const a = actions[b.dataset.i]; if (!a.primary) b.addEventListener("click", () => run(a)); });
  $(".close", sheet).addEventListener("click", close);
  $("#sheet-backdrop").onclick = close;
  refreshVisibility();
  sheet.classList.remove("hidden"); $("#sheet-backdrop").classList.remove("hidden");
  const first = $("input:not([type=checkbox]):not(.date-add), textarea", sheet); if (first && !("ontouchstart" in window)) first.focus();
}
const confirmSheet = (title, note, label, run) => openSheet({ title, note, actions: [{ label, danger: true, run }, { label: "Cancel", run: () => {} }] });

// --- sign in ---------------------------------------------------------------------------
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); $("#password").focus(); }
function showApp() {
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  const h = location.hash.slice(1);
  if (h.startsWith("hear=")) { go("today"); hear(h.slice(5)); } else go(h || "today");
}
// A tapped reminder notification opens #hear=<clip>: Jarvis reads the message to you.
let hearing = null;
async function hear(cid) {
  let text;
  try { text = (await api(`/api/clips/${encodeURIComponent(cid)}`)).text; }
  catch (err) { toast(err.message); return; }
  if (hearing) hearing.pause();
  const audio = hearing = new Audio(`/api/clips/${encodeURIComponent(cid)}/audio`);
  const play = () => { audio.currentTime = 0; return audio.play(); };
  openSheet({ title: "Jarvis", note: text, actions: [
    { label: "▶ Play again", primary: true, run: () => { play().catch(() => {}); return true; } },
    { label: "Close", run: () => audio.pause() },
  ] });
  play().catch(() => toast("Tap Play to hear it"));  // the browser may want a tap first
}
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#login-error").textContent = "";
  try { await post("/api/login", { password: $("#password").value }); $("#password").value = ""; showApp(); }
  catch (err) { $("#login-error").textContent = err.message; }
});

// --- navigation ------------------------------------------------------------------------------
function go(page) {
  if (!pages[page]) page = "today";
  current = page;
  history.replaceState(null, "", "#" + page);
  $$(".page").forEach((p) => p.classList.add("hidden"));
  $("#page-" + page).classList.remove("hidden");
  $$("nav button").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  $("#page-title").textContent = pages[page];
  load(page);
}
$$("nav button").forEach((b) => b.addEventListener("click", () => { if (b.dataset.page === "more") moreView = ""; go(b.dataset.page); }));
// A page inside More is a step in history, so the phone's Back gesture returns to the menu.
window.addEventListener("popstate", () => { if (current === "more" && moreView) { moreView = ""; loadMore(); } });
$("#refresh").addEventListener("click", () => load(current));
window.addEventListener("hashchange", () => {
  const p = location.hash.slice(1);
  if (p.startsWith("hear=")) { history.replaceState(null, "", "#" + current); hear(p.slice(5)); }
  else if (p !== current) go(p);
});

async function load(page) {
  try {
    if (page === "today") await loadToday();
    if (page === "chat") await loadChat();
    if (page === "lists") await loadLists();
    if (page === "trackers") await loadTrackers();
    if (page === "more") await loadMore();
  } catch (err) { if (err.message !== "signed out") toast(err.message); }
}
function setBadge(n) { const b = $("#more-badge"); b.textContent = n; b.classList.toggle("hidden", !n); }

// --- today / calendar --------------------------------------------------------------------------
function itemHtml(it, day) {
  if (it.type === "event") {
    const time = it.all_day ? "All day" : esc(it.start);
    const sub = [it.end && !it.all_day ? `until ${esc(it.end)}` : "", it.where ? esc(it.where) : "", it.repeats ? esc(it.repeats) : ""].filter(Boolean).join(" · ");
    return `<button class="item" data-event="${it.id}" data-day="${day}"><div class="time">${time}</div><div class="what">${esc(it.title)}
            ${sub ? `<div class="sub">${sub}</div>` : ""}</div></button>`;
  }
  const label = it.type === "morning briefing" ? "Morning briefing" : esc(it.text);
  const attrs = it.routine_id ? `data-routine="${it.routine_id}"` : it.reminder_id ? `data-reminder="${it.reminder_id}"` : "";
  return `<button class="item reminder" ${attrs}><div class="time">${esc(it.time)}</div><div class="what">${label}
          <div class="sub">${esc(it.type)}${it.repeats ? " · " + esc(it.repeats) : ""}</div></div></button>`;
}

function promisesHtml(list) {
  const rows = list.map((p) => `<button class="item promise" data-promise="${p.id}"><div class="time">${esc(p.when_text ? p.when_text[0].toUpperCase() + p.when_text.slice(1) : "Briefing")}</div>
      <div class="what">${esc(p.text)}</div></button>`).join("");
  return `<div class="day promises"><h2>Promises <button class="link-btn" id="add-promise">＋ Add</button></h2>
    ${rows || `<div class="empty">Nothing you've said you'd do</div>`}</div>`;
}

function promiseSheet(p, refresh) {
  const isNew = !p;
  p = p || { text: "", check_in: "", day: todayISO(), time: nowLocal() };
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    await (isNew ? post("/api/promises", v) : put(`/api/promises/${p.id}`, v)); toast(isNew ? "Added" : "Saved"); refresh();
  } }];
  if (!isNew) {
    actions.push({ label: "Done", run: async () => { await post(`/api/promises/${p.id}/done`, {}); toast("Marked done"); refresh(); } });
    actions.push({ label: "Drop", danger: true, run: async () => { await post(`/api/promises/${p.id}/drop`, {}); toast("Dropped"); refresh(); } });
  }
  openSheet({ title: isNew ? "New promise" : "Promise", note: "Something you said you'd do. Jarvis checks in about it.", fields: [
    { name: "text", label: "I'll…", value: p.text, placeholder: "email Julie the quote" },
    { name: "check_in", label: "Check in", type: "select", value: p.check_in,
      options: [["", "In the next morning briefing"], ["day", "In a day's morning briefing"], ["time", "At a set time"]] },
    { name: "day", label: "Day", type: "date", value: p.day || todayISO(), show: (v) => v.check_in === "day" },
    { name: "time", label: "Time", type: "datetime", value: p.time || nowLocal(), show: (v) => v.check_in === "time" },
  ], actions });
}

async function loadToday() {
  const start = weekStart || todayISO();
  const [data, owed] = await Promise.all([api(`/api/agenda?start=${start}&days=7`), api("/api/promises")]);
  setBadge(data.approvals);
  let html = `<div class="weeknav"><button class="btn small" id="prev-week">‹ Earlier</button>
    <button class="btn small ${weekStart ? "" : "hidden"}" id="this-week">Today</button>
    <button class="btn small" id="next-week">Later ›</button></div>`;
  if (data.approvals) html += `<button class="banner" id="approvals-banner">${data.approvals} action(s) waiting for your OK</button>`;
  if (!weekStart) html += promisesHtml(owed.promises);
  data.days.forEach((d) => {
    html += `<div class="day ${d.date === todayISO() ? "today" : ""}"><h2>${esc(d.heading)}</h2>`;
    html += d.items.length ? d.items.map((it) => itemHtml(it, d.date)).join("") : `<div class="empty">Nothing scheduled</div>`;
    html += `</div>`;
  });
  html += `<button class="fab" id="add-event" aria-label="Add event">＋</button>`;
  const page = $("#page-today"); page.innerHTML = html;
  $("#prev-week").onclick = () => { weekStart = addDays(start, -7); loadToday(); };
  $("#next-week").onclick = () => { weekStart = addDays(start, 7); loadToday(); };
  $("#this-week").onclick = () => { weekStart = null; loadToday(); };
  if ($("#approvals-banner")) $("#approvals-banner").onclick = () => { moreView = "approvals"; go("more"); };
  $("#add-event").onclick = () => eventSheet(null, start === todayISO() ? todayISO() : start);
  if ($("#add-promise")) $("#add-promise").onclick = () => promiseSheet(null, loadToday);
  $$("[data-promise]", page).forEach((b) => (b.onclick = () => {
    const p = owed.promises.find((x) => x.id === Number(b.dataset.promise)); if (p) promiseSheet(p, loadToday);
  }));
  $$("[data-event]", page).forEach((b) => (b.onclick = () => guarded(async () => eventSheet(await api(`/api/events/${b.dataset.event}`), b.dataset.day))));
  $$("[data-routine]", page).forEach((b) => (b.onclick = () => guarded(async () => {
    const r = (await api("/api/reminders")).routines.find((x) => x.id === Number(b.dataset.routine)); if (r) routineSheet(r, loadToday);
  })));
  $$("[data-reminder]", page).forEach((b) => (b.onclick = () => guarded(async () => {
    const r = (await api("/api/reminders")).reminders.find((x) => x.id === Number(b.dataset.reminder)); if (r) reminderSheet(r, loadToday);
  })));
}

const REPEAT_OPTIONS = [["", "Doesn't repeat"], ["daily", "Every day"], ["weekdays", "Every weekday"], ["weekly", "Every week"],
  ["biweekly", "Every 2 weeks"], ["monthly", "Every month"], ["yearly", "Every year"]];
const ALERT_OPTIONS = [["", "Default heads-up"], ["-1", "No heads-up"], ["0", "At the start"], ["5", "5 minutes before"],
  ["10", "10 minutes before"], ["15", "15 minutes before"], ["30", "30 minutes before"], ["60", "1 hour before"], ["1440", "1 day before"]];

function eventSheet(ev, day) {
  const isNew = !ev;
  ev = ev || { title: "", date: day, end_date: day, start: "09:00", end: "10:00", all_day: false, location: "", notes: "", repeat: "", alert_minutes: null };
  const repeatOptions = [...REPEAT_OPTIONS];
  if (ev.repeat && !repeatOptions.some(([v]) => v === ev.repeat)) repeatOptions.push([ev.repeat, ev.repeat_text || ev.repeat]);
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    const payload = { ...v, alert_minutes: v.alert_minutes === "" ? null : Number(v.alert_minutes) };
    if (!v.all_day) payload.end_date = v.date;
    await (isNew ? post("/api/events", payload) : put(`/api/events/${ev.id}`, payload));
    toast(isNew ? "Added" : "Saved"); loadToday();
  } }];
  if (!isNew && ev.repeat) actions.push({ label: `Skip ${day}`, run: async () => { await post(`/api/events/${ev.id}/skip`, { date: day }); toast("Skipped that day"); loadToday(); } });
  if (!isNew) actions.push({ label: ev.repeat ? "Delete series" : "Delete", danger: true, run: () => {
    confirmSheet(`Delete “${ev.title}”?`, ev.repeat ? "Every occurrence goes. To drop just one day, use Skip instead." : "", "Delete",
      async () => { await del(`/api/events/${ev.id}`); toast("Deleted"); loadToday(); });
    return true;
  } });
  openSheet({ title: isNew ? "New event" : "Edit event", note: !isNew && ev.repeat ? `Repeats ${ev.repeat_text}. Changes apply to the whole series.` : "",
    fields: [
      { name: "title", label: "Title", value: ev.title, placeholder: "Dentist" },
      { name: "all_day", label: "All day", type: "checkbox", value: ev.all_day },
      { name: "date", label: "Date", type: "date", value: ev.date },
      { name: "start", label: "Starts", type: "time", value: ev.start, show: (v) => !v.all_day },
      { name: "end", label: "Ends", type: "time", value: ev.end, show: (v) => !v.all_day },
      { name: "end_date", label: "Last day", type: "date", value: ev.end_date, show: (v) => v.all_day },
      { name: "repeat", label: "Repeats", type: "select", value: ev.repeat, options: repeatOptions },
      { name: "location", label: "Where", value: ev.location, placeholder: "Address or meeting link" },
      { name: "alert_minutes", label: "Heads-up", type: "select", value: ev.alert_minutes ?? "", options: ALERT_OPTIONS },
      { name: "notes", label: "Notes", type: "textarea", value: ev.notes },
    ], actions });
}

// --- chat ----------------------------------------------------------------------------------
// The whole conversation log, from every device: a time on each message, a heading per day,
// the actions Jarvis took under each reply, search, filters and jumping to a date.
const chat = { oldest: null, newest: null, older: true, newer: false, loading: false, source: "" };
const dayLabel = (d) => {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = new Date(d); day.setHours(0, 0, 0, 0);
  const diff = Math.round((today - day) / 864e5);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric",
    year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
};
const timeLabel = (d) => d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function msgNode(m, extra = "") {
  const at = m.at instanceof Date ? m.at : new Date(m.at);
  const wrap = document.createElement("div");
  wrap.className = `msg-row ${m.role}`; wrap.dataset.day = at.toDateString();
  if (m.id) wrap.dataset.id = m.id;
  const div = document.createElement("div");
  div.className = `msg ${m.role} ${extra}`; div.textContent = m.text;
  wrap.appendChild(div);
  if (m.actions?.length) {
    const acts = document.createElement("div"); acts.className = "msg-actions";
    m.actions.forEach((a) => {
      const chip = document.createElement("button"); chip.type = "button"; chip.className = "act"; chip.textContent = a.label;
      chip.onclick = () => {
        const open = chip.nextElementSibling?.classList.contains("act-detail");
        acts.querySelectorAll(".act-detail").forEach((x) => x.remove());
        if (!open) { const d = document.createElement("div"); d.className = "act-detail"; d.textContent = a.detail; chip.after(d); }
      };
      acts.appendChild(chip);
    });
    wrap.appendChild(acts);
  }
  const meta = document.createElement("div"); meta.className = "msg-meta";
  meta.textContent = [timeLabel(at), m.source && m.source !== "Typed" ? m.source : ""].filter(Boolean).join(" · ");
  meta.title = at.toLocaleString();
  wrap.appendChild(meta);
  return wrap;
}
function dayNode(key) {
  const h = document.createElement("div"); h.className = "chat-day"; h.dataset.day = key;
  h.textContent = dayLabel(new Date(key)); return h;
}
// Day headings go wherever the day changes; recomputed after every insert, so pages joined
// from either end never repeat or miss a heading.
function relabelDays() {
  const box = $("#messages");
  box.querySelectorAll(".chat-day").forEach((h) => h.remove());
  let last = null;
  box.querySelectorAll(".msg-row").forEach((row) => {
    if (row.dataset.day !== last) { row.before(dayNode(row.dataset.day)); last = row.dataset.day; }
  });
}
function addMsg(role, text, extra = "", at = new Date(), source = "") {
  const box = $("#messages");
  const row = msgNode({ role, text, at, source }, extra);
  box.appendChild(row); relabelDays(); box.scrollTop = 1e9;
  return row.querySelector(".msg");
}
async function fetchPage(params) {
  const q = new URLSearchParams(params);
  if (chat.source) q.set("source", chat.source);
  return api(`/api/history?${q}`);
}
function insertPage(page, where) {
  const box = $("#messages");
  const frag = document.createDocumentFragment();
  page.messages.forEach((m) => frag.appendChild(msgNode(m)));
  if (where === "top") {
    const before = box.scrollHeight;
    box.prepend(frag); relabelDays();
    box.scrollTop += box.scrollHeight - before;  // keep the view where it was
  } else { box.appendChild(frag); relabelDays(); }
  if (page.messages.length) {
    if (where !== "bottom" || chat.oldest === null) chat.oldest = Math.min(chat.oldest ?? Infinity, page.messages[0].id);
    chat.newest = Math.max(chat.newest ?? 0, page.messages[page.messages.length - 1].id);
  }
}
async function loadEarlier() {
  if (chat.loading || !chat.older || chat.oldest === null) return;
  chat.loading = true;
  try { const page = await fetchPage({ before: chat.oldest }); chat.older = page.older; insertPage(page, "top"); }
  finally { chat.loading = false; }
}
async function loadLater() {
  if (chat.loading || !chat.newer || chat.newest === null) return;
  chat.loading = true;
  try {
    const page = await fetchPage({ after: chat.newest }); chat.newer = page.newer; insertPage(page, "bottom");
    $("#chat-latest").classList.toggle("hidden", !chat.newer);
  } finally { chat.loading = false; }
}
function resetChat() {
  $("#messages").innerHTML = "";
  Object.assign(chat, { oldest: null, newest: null, older: false, newer: false });
}
async function fillScreen() {
  const box = $("#messages");
  while (chat.older && box.scrollHeight <= box.clientHeight) { const n = chat.oldest; await loadEarlier(); if (chat.oldest === n) break; }
}
async function loadChat() {
  resetChat(); $("#chat-latest").classList.add("hidden");
  const page = await fetchPage({});
  chat.older = page.older; insertPage(page, "bottom");
  chat.oldest = page.messages[0]?.id ?? null;
  if (!page.messages.length) addMsg("assistant", chat.source ? "Nothing here yet." : "Good to see you. What can I do?");
  $("#messages").scrollTop = 1e9;
  await fillScreen();
}
const jumpToLatest = () => loadChat();
// A reply drawn live has no action tags yet (and the memory pass adds its own a moment later),
// so shortly after each reply, quietly redraw the latest messages from the log.
let tagTimer = null;
function refreshTagsSoon() {
  clearTimeout(tagTimer);
  tagTimer = setTimeout(() => {
    const searching = !$("#chat-results").classList.contains("hidden");
    if (!chat.newer && !searching && !$("#page-chat").classList.contains("hidden")) loadChat();
  }, 2500);
}
async function jumpTo(params) {
  resetChat();
  const page = await fetchPage(params);
  Object.assign(chat, { older: page.older, newer: page.newer });
  if (!page.messages.length) { toast("Nothing from that day on"); return loadChat(); }
  insertPage(page, "bottom"); chat.oldest = page.messages[0].id;
  $("#chat-latest").classList.toggle("hidden", !chat.newer);
  const row = page.target && $(`#messages [data-id="${page.target}"]`);
  if (row) { row.scrollIntoView({ block: "center" }); row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 2000); }
  await fillScreen();
}
$("#messages").addEventListener("scroll", () => {
  const box = $("#messages");
  if (box.scrollTop < 80) loadEarlier();
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 80) loadLater();
});
$("#chat-latest").onclick = jumpToLatest;
$("#chat-source").onchange = () => { chat.source = $("#chat-source").value; $("#chat-search").value ? runSearch() : loadChat(); };
$("#chat-day").onchange = () => { const d = $("#chat-day").value; if (d) { closeSearch(); jumpTo({ day: d }); } };

// search: matching messages, newest first; tap one to see it in the conversation
let searchTimer = null;
function closeSearch() { $("#chat-results").classList.add("hidden"); $("#messages").classList.remove("hidden"); }
async function runSearch() {
  const q = $("#chat-search").value.trim();
  if (q.length < 2) return closeSearch();
  const { results } = await api(`/api/history?q=${encodeURIComponent(q)}${chat.source ? `&source=${chat.source}` : ""}`);
  const box = $("#chat-results");
  box.innerHTML = results.length ? results.map((r) => {
    const at = new Date(r.at);
    return `<button class="result" data-id="${r.id}"><div class="result-when">${esc(dayLabel(at))} · ${esc(timeLabel(at))}
      · ${esc(r.role === "user" ? "You" : r.role === "auto" ? "Automatic" : "Jarvis")}${r.source !== "Typed" ? ` · ${esc(r.source)}` : ""}</div>
      <div class="result-text">${esc(r.text)}</div></button>`;
  }).join("") : `<div class="empty">No messages match “${esc(q)}”.</div>`;
  box.classList.remove("hidden"); $("#messages").classList.add("hidden");
  box.querySelectorAll(".result").forEach((b) => (b.onclick = () => {
    closeSearch(); jumpTo({ around: b.dataset.id });
  }));
}
$("#chat-search").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 250); });
$("#chat-search").addEventListener("search", () => { if (!$("#chat-search").value) closeSearch(); });
$("#chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  closeSearch(); $("#chat-search").value = "";
  if (chat.newer) await loadChat();  // looking at the past: go back to the live end first
  const text = $("#chat-input").value.trim(); if (!text) return;
  $("#chat-input").value = "";
  addMsg("user", text);
  const wait = addMsg("assistant", "…", "pending");
  try { const { reply } = await post("/api/chat", { text }); wait.textContent = reply || "(no reply)"; wait.classList.remove("pending"); refreshTagsSoon(); }
  catch (err) { wait.textContent = err.message; }
});

// hold to talk
let recorder = null, chunks = [];
async function startTalk(e) {
  e.preventDefault();
  if (recorder) return;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recorder = new MediaRecorder(stream); chunks = [];
    recorder.ondataavailable = (ev) => chunks.push(ev.data);
    recorder.onstop = () => { stream.getTracks().forEach((t) => t.stop()); sendTalk(); };
    recorder.start(); $("#talk").classList.add("recording");
  } catch (err) { toast("Microphone unavailable: " + err.message); recorder = null; }
}
function stopTalk(e) { e.preventDefault(); if (!recorder) return; $("#talk").classList.remove("recording"); recorder.stop(); }
async function sendTalk() {
  const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" }); recorder = null;
  if (blob.size < 2000) return toast("Hold the button while you speak");
  const wait = addMsg("user", "🎙 …", "pending");
  const form = new FormData(); form.append("audio", blob, "talk.webm");
  try {
    const r = await api("/api/voice", { method: "POST", body: form });
    if (!r.heard) { wait.remove(); return toast("I didn't catch that"); }
    wait.textContent = r.heard; wait.classList.remove("pending");
    addMsg("assistant", r.reply); refreshTagsSoon();
    if (r.audio) new Audio("data:audio/wav;base64," + r.audio).play().catch(() => {});
  } catch (err) { wait.textContent = err.message; }
}
const talk = $("#talk");
talk.addEventListener("pointerdown", startTalk);
talk.addEventListener("pointerup", stopTalk);
talk.addEventListener("pointerleave", stopTalk);
talk.addEventListener("contextmenu", (e) => e.preventDefault());

// --- lists ----------------------------------------------------------------------------------
function listsHtml(lists) {
  let html = lists.map((l) => `<div class="card list" data-list="${l.id}">
      <div class="card-head"><h3>${esc(l.name)}</h3><button class="icon-btn list-menu" aria-label="List options">⋯</button></div>
      <ul>${l.items.map((i) => `<li class="${i.done ? "done" : ""}" data-item="${i.id}">
        <input type="checkbox" ${i.done ? "checked" : ""} aria-label="Done"><span class="item-text">${esc(i.text)}</span>
        <button class="icon-btn item-del" aria-label="Remove">✕</button></li>`).join("")}</ul>
      <form class="add-item"><input placeholder="Add an item" autocomplete="off"><button class="btn small">Add</button></form></div>`).join("");
  if (!lists.length) html = `<div class="empty">No lists yet. Make one here, or tell Jarvis "add milk to the shopping list".</div>`;
  return html + `<button class="fab" id="add-list" aria-label="New list">＋</button>`;
}
async function loadLists(lists) {
  lists = lists || await api("/api/lists");
  const page = $("#page-lists"); page.innerHTML = listsHtml(lists);
  const refresh = (l) => loadLists(l);
  $("#add-list").onclick = () => openSheet({ title: "New list", fields: [{ name: "name", label: "Name", placeholder: "Shopping" }],
    actions: [{ label: "Create", primary: true, run: async (v) => refresh(await post("/api/lists", v)) }] });
  $$(".card.list", page).forEach((card) => {
    const id = card.dataset.list, name = $("h3", card).textContent;
    $(".add-item", card).onsubmit = async (e) => {
      e.preventDefault(); const input = $("input", e.target); const text = input.value.trim(); if (!text) return;
      await guarded(async () => { refresh(await post(`/api/lists/${id}/items`, { text })); });
      setTimeout(() => $(`.card.list[data-list="${id}"] .add-item input`)?.focus(), 0);
    };
    $(".list-menu", card).onclick = () => openSheet({ title: name, fields: [{ name: "name", label: "Name", value: name }],
      actions: [
        { label: "Rename", primary: true, run: async (v) => refresh(await put(`/api/lists/${id}`, v)) },
        { label: "Clear ticked items", run: async () => refresh(await post(`/api/lists/${id}/clear`)) },
        { label: "Delete list", danger: true, run: () => { confirmSheet(`Delete “${name}”?`, "Everything on it goes too.", "Delete",
          async () => refresh(await del(`/api/lists/${id}`))); return true; } },
      ] });
    $$("li", card).forEach((li) => {
      const iid = li.dataset.item;
      $("input", li).onchange = (e) => guarded(async () => refresh(await put(`/api/items/${iid}`, { done: e.target.checked })));
      $(".item-del", li).onclick = () => guarded(async () => refresh(await del(`/api/items/${iid}`)));
      $(".item-text", li).onclick = () => openSheet({ title: "Edit item", fields: [{ name: "text", label: "Item", value: $(".item-text", li).textContent }],
        actions: [{ label: "Save", primary: true, run: async (v) => refresh(await put(`/api/items/${iid}`, v)) }] });
    });
  });
}

// --- trackers --------------------------------------------------------------------------------
function trackersHtml(list) {
  let html = list.length ? list.map((t) => `<div class="card" data-tracker="${t.id}">
      <div class="card-head"><h3>${esc(t.name)}</h3><button class="icon-btn tr-edit" aria-label="Edit">✎</button></div>
      <p>${esc(t.status.split(": ").slice(1).join(": "))}</p>
      <div class="row"><button class="btn primary tr-log">Done just now</button><button class="btn tr-at">Done at…</button><button class="btn tr-undo">Undo</button></div></div>`).join("")
    : `<div class="empty">Nothing tracked yet. Add something with ＋, or tell Jarvis "track Cimi's medicine every 6 hours, max 4 a day, never early".</div>`;
  return html + `<button class="fab" id="add-tracker" aria-label="New tracker">＋</button>`;
}
function trackerSheet(t, refresh) {
  const isNew = !t;
  t = t || { name: "", every: "", max: null, per: "", not_before: false, remind: true };
  const actions = [{ label: isNew ? "Start tracking" : "Save", primary: true, run: async (v) => {
    const r = await (isNew ? post("/api/trackers", v) : put(`/api/trackers/${t.id}`, v)); toast(isNew ? "Tracking" : "Saved"); refresh(r.trackers);
  } }];
  if (!isNew) actions.push({ label: "Delete", danger: true, run: () => { confirmSheet(`Stop tracking “${t.name}”?`, "Its history is removed.", "Delete",
    async () => refresh((await del(`/api/trackers/${t.id}`)).trackers)); return true; } });
  openSheet({ title: isNew ? "New tracker" : "Edit tracker", fields: [
    { name: "name", label: "Name", value: t.name, placeholder: "Cimi's medicine" },
    { name: "every", label: "Every", value: t.every, placeholder: "6 hours, 3 days, 90 days" },
    { name: "max", label: "At most (optional)", type: "number", value: t.max ?? "", placeholder: "4" },
    { name: "per", label: "Per", value: t.per || "24 hours", show: (v) => v.max },
    { name: "not_before", label: "Never early (medication)", type: "checkbox", value: t.not_before },
    { name: "remind", label: "Remind me when it's due", type: "checkbox", value: t.remind },
  ], actions });
}
async function loadTrackers(list) {
  list = list || await api("/api/trackers");
  const page = $("#page-trackers"); page.innerHTML = trackersHtml(list);
  const refresh = (l) => loadTrackers(l);
  $("#add-tracker").onclick = () => trackerSheet(null, refresh);
  $$(".card[data-tracker]", page).forEach((card) => {
    const id = Number(card.dataset.tracker), t = list.find((x) => x.id === id);
    $(".tr-edit", card).onclick = () => trackerSheet(t, refresh);
    $(".tr-log", card).onclick = () => guarded(async () => { const r = await post(`/api/trackers/${id}/log`); toast(r.result.replace(/^Logged\.\s*/, "Logged: ")); refresh(r.trackers); });
    $(".tr-undo", card).onclick = () => guarded(async () => { const r = await post(`/api/trackers/${id}/undo`); toast(r.result); refresh(r.trackers); });
    $(".tr-at", card).onclick = () => openSheet({ title: `${t.name}: when?`, fields: [{ name: "when", label: "Done at", type: "datetime", value: nowLocal() }],
      actions: [{ label: "Log it", primary: true, run: async (v) => { const r = await post(`/api/trackers/${id}/log`, v); toast(r.result.replace(/^Logged\.\s*/, "Logged: ")); refresh(r.trackers); } }] });
  });
}

// --- more: reminders, routines, memory, approvals, settings ------------------------------------
function reminderSheet(r, refresh) {
  const isNew = !r;
  r = r || { text: "", when: nowLocal() };
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    await (isNew ? post("/api/reminders", v) : put(`/api/reminders/${r.id}`, v)); toast(isNew ? "Reminder set" : "Saved"); refresh();
  } }];
  if (!isNew) actions.push({ label: "Delete", danger: true, run: async () => { await del(`/api/reminders/${r.id}`); toast("Deleted"); refresh(); } });
  openSheet({ title: isNew ? "New reminder" : "Edit reminder", fields: [
    { name: "text", label: "Remind me to", value: r.text, placeholder: "call the vet" },
    { name: "when", label: "When", type: "datetime", value: r.when },
  ], actions });
}
function routineSheet(r, refresh) {
  const isNew = !r;
  r = r || { kind: "reminder", text: "", time: "08:00", days: "mon,tue,wed,thu,fri", enabled: true, skip_holidays: false, skip_dates: [], extra_dates: [] };
  const days = (r.days === "daily" ? "mon,tue,wed,thu,fri,sat,sun" : r.days === "weekdays" ? "mon,tue,wed,thu,fri" : r.days === "weekends" ? "sat,sun" : r.days);
  const fields = [];
  if (r.kind !== "briefing") fields.push({ name: "text", label: "Remind me to", value: r.text });
  fields.push(
    { name: "time", label: "Time", type: "time", value: r.time },
    { name: "days", label: "Days", type: "days", value: days },
    { name: "skip_holidays", label: "Skip US federal holidays", type: "checkbox", value: r.skip_holidays });
  if (!isNew) fields.push(
    { name: "enabled", label: "On", type: "checkbox", value: r.enabled },
    { name: "skip_dates", label: "Skip these dates", type: "dates", value: r.skip_dates },
    { name: "extra_dates", label: "Also on these dates", type: "dates", value: r.extra_dates });
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    await (isNew ? post("/api/routines", v) : put(`/api/routines/${r.id}`, v)); toast(isNew ? "Added" : "Saved"); refresh();
  } }];
  if (!isNew && r.kind !== "briefing") actions.push({ label: "Delete", danger: true, run: () => { confirmSheet(`Delete “${r.text}”?`, "", "Delete",
    async () => { await del(`/api/routines/${r.id}`); toast("Deleted"); refresh(); }); return true; } });
  openSheet({ title: r.kind === "briefing" ? "Morning briefing" : isNew ? "New repeating reminder" : "Repeating reminder", fields, actions });
}
function memorySheet(kind, item, refresh) {
  const isNew = !item, label = kind === "facts" ? "Key fact" : "Note";
  const actions = [{ label: isNew ? "Save" : "Save", primary: true, run: async (v) => {
    await (isNew ? post(`/api/memory/${kind}`, v) : put(`/api/memory/${kind}/${item.id}`, v)); toast("Saved"); refresh();
  } }];
  if (!isNew) actions.push({ label: "Delete", danger: true, run: async () => { await del(`/api/memory/${kind}/${item.id}`); toast("Forgotten"); refresh(); } });
  openSheet({ title: isNew ? `New ${label.toLowerCase()}` : label,
    note: kind === "facts" ? "Key facts are always in front of Jarvis: household, home, work, routines." : "Notes are searched when relevant.",
    fields: [{ name: "text", label, type: "textarea", value: item ? item.text : "" }], actions });
}

let memoryQuery = "";
let moreView = "";   // "" = the More menu; otherwise the key of the page open in it
const on = (sel, fn) => { const el = $(sel); if (el) el[el.tagName === "INPUT" && el.type === "checkbox" ? "onchange" : "onclick"] = fn; };
const onSubmit = (sel, fn) => { const el = $(sel); if (el) el.onsubmit = fn; };
async function loadMore() {
  const [rem, mem, approvals, dev, src, ints, les] = await Promise.all([api("/api/reminders"), api(`/api/memory?q=${encodeURIComponent(memoryQuery)}`), api("/api/approvals"), api("/api/device-names"), api("/api/sources"), api("/api/interests"), api("/api/lessons")]);
  setBadge(approvals.length);
  const page = $("#page-more");
  // More is a short menu; each item opens its own page (moreView), with a way back.
  const views = [
    approvals.length ? { key: "approvals", title: "Waiting for your OK", sub: `${approvals.length} waiting`, html: () => approvals.map((a) => `<div class="card" data-approval="${a.id}">
      <h3>${esc(a.tool.replace(/_/g, " "))}</h3><p>${esc(Object.entries(a.args || {}).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(", "))}</p>
      <div class="row"><button class="btn primary ap-yes">Approve</button><button class="btn danger ap-no">Deny</button></div></div>`).join("") } : null,
    { key: "reminders", title: "Reminders", add: "add-reminder", sub: rem.reminders.length ? `${rem.reminders.length} coming up` : "None", html: () => `    ${rem.reminders.length ? rem.reminders.map((r) => `<button class="item reminder" data-rem="${r.id}"><div class="time">${esc(shortDate(r.when.slice(0, 10)))}<br>${clock12(r.when.slice(11))}</div>
      <div class="what">${esc(r.text)}${r.kind === "followup" ? `<div class="sub">follow-up</div>` : ""}</div></button>`).join("") : `<div class="empty">No one-off reminders.</div>`}` },
    { key: "repeating", title: "Repeating", add: "add-routine", sub: `${rem.routines.length} set up`, html: () => `    ${rem.routines.map((r) => `<button class="item ${r.enabled ? "" : "off"}" data-rt="${r.id}"><div class="time">${clock12(r.time)}</div>
      <div class="what">${r.kind === "briefing" ? "Morning briefing" : esc(r.text)}<div class="sub">${esc(r.days_text)}${r.skip_holidays ? " · not on holidays" : ""}${r.enabled ? "" : " · paused"}</div></div></button>`).join("")}` },
    { key: "facts", title: "Key facts", add: "add-fact", sub: `${mem.facts.length} Jarvis always knows`, html: () => `    ${mem.facts.map((f) => `<button class="item mem" data-fact="${f.id}"><div class="what">${esc(f.text)}</div></button>`).join("") || `<div class="empty">None yet.</div>`}` },
    { key: "notes", title: "Notes", add: "add-note", sub: "Search what Jarvis noted", html: () => `    <form id="note-search"><input placeholder="Search notes" value="${esc(memoryQuery)}"></form>
    ${mem.notes.map((n) => `<button class="item mem" data-note="${n.id}"><div class="what">${esc(n.text)}<div class="sub">${esc(n.created)}</div></div></button>`).join("") || `<div class="empty">No notes${memoryQuery ? " match" : ""}.</div>`}` },
    { key: "sources", title: "Briefing sources", add: "add-source", sub: `${src.sources.length} news sources`, html: () => `    ${Object.entries(src.sections).map(([key, label]) => {
      const list = src.sources.filter((s) => s.section === key);
      return list.length ? `<div class="sub-section">${esc(label)}</div>` + list.map((s) => `<button class="item mem ${s.enabled ? "" : "off"}" data-src="${s.id}"><div class="what">${esc(s.name)}<div class="sub">${esc(s.url.replace(/^https?:\/\//, "").slice(0, 60))}${s.enabled ? "" : " · off"}</div></div></button>`).join("") : "";
    }).join("") || `<div class="empty">No sources yet.</div>`}` },
    { key: "lessons", title: "Lessons", add: "add-lesson", sub: les.lessons.length ? `${les.lessons.length} taught` : "None yet", html: () => `    <p class="hint">How you've taught Jarvis to do things. He learns these when you correct him; edit or remove any.</p>
    ${les.lessons.map((l) => `<button class="item mem" data-les="${l.id}"><div class="what">${esc(l.lesson)}<div class="sub">${l.phrase ? "when you say “" + esc(l.phrase) + "”" : l.situation === "always" ? "always" : "when " + esc(l.situation)}${l.used ? ` · used ${l.used}×` : ""}</div></div></button>`).join("") || `<div class="empty">None yet. Correct him, or say "next time, do it like this".</div>`}` },
    { key: "interests", title: "Interests", add: "add-interest", sub: ints.interests.length ? `${ints.interests.length} learned` : "None yet", html: () => `    <p class="hint">Jarvis learns these from what you talk about; they shape the briefing.</p>
    ${ints.interests.map((i) => `<button class="item mem" data-int="${i.id}"><div class="what">${esc(i.topic)}<div class="sub">${esc(i.kind)}${i.symbol ? " · " + esc(i.symbol) : ""} · ${i.origin === "you" ? "added by you" : "learned"}</div></div></button>`).join("") || `<div class="empty">None learned yet.</div>`}` },
    dev.enabled ? { key: "devices", title: "Device names", add: "add-devname", sub: `${dev.names.length} named`, html: () => `    ${dev.names.map((d) => `<button class="item mem" data-dev="${esc(d.entity)}"><div class="what">${esc(d.name)}<div class="sub">${esc(d.entity)} · ${esc(d.state)}</div></div></button>`).join("") || `<div class="empty">No names yet. Tell Jarvis "the back door is binary_sensor.…", or add one here.</div>`}` } : null,
    { key: "settings", title: "Settings", sub: "Quiet hours, this phone, sound, sign out", html: () => `    <div class="card"><p>Hands-free mode keeps this tab listening for “Hey Jarvis” and speaks reminders aloud. Turn it on with the button at the top.</p>
      <p>Start fresh takes the conversation so far out of Jarvis's view (notes, lessons and calendar stay). You can also just say “start fresh”.</p>
      <div class="row"><button class="btn" id="fresh-start">Start fresh</button> <button class="btn" id="sign-out">Sign out</button></div></div>
    ${window.JarvisPhone ? `<div class="card"><p>This phone</p>
      <label class="row"><input type="checkbox" id="phone-listen" ${window.JarvisPhone.listening() ? "checked" : ""}> Listen for “Hey Jarvis”</label>
      <p class="muted">Runs on the phone; nothing is sent until it hears his name. Uses some battery and shows the green mic dot. Steps aside for calls and other apps.</p>
      <div class="row"><button class="btn" id="phone-assistant">Make Jarvis the default assistant</button></div>
      <p class="muted">Then holding the power button opens Jarvis. Pick Jarvis under “Digital assistant app”.</p>
      <div class="row"><button class="btn" id="phone-update">Check for updates</button> <span class="muted">App build ${window.JarvisPhone.build ? window.JarvisPhone.build() : "?"}</span></div>
      <p class="muted">Each time you open the app it checks, and asks before updating.</p></div>` : ""}
    <div class="card"><p>Quiet hours: Jarvis doesn't speak up on his own (check-ins, news, non-urgent alerts). Your reminders still go off, and so does danger-to-life weather.</p>
      <div class="row"><input type="time" id="quiet-start"> to <input type="time" id="quiet-end"> <button class="btn" id="quiet-save">Save</button></div></div>
    <div class="card"><p>Notification sound: Jarvis's voice saying this. ${window.JarvisPhone
      ? "The Jarvis app speaks reminders itself, so you only need this for another app or phone sound. Download saves it to your Downloads folder."
      : "Download it, then in the ntfy app open your Jarvis topic's settings, turn on custom notification settings, and pick this file as the sound."}</p>
      <form id="ringtone"><input id="ringtone-text" value="Pardon me, sir." maxlength="120"></form>
      <div class="row"><button class="btn" id="ringtone-hear">▶ Hear it</button> <a class="btn" id="ringtone-get" href="#" download="jarvis-notification.wav">Download</a></div></div>` },
  ].filter(Boolean);
  const view = views.find((v) => v.key === moreView);
  if (!view) moreView = "";
  page.innerHTML = view
    ? `<button class="link-btn back" id="more-back">‹ More</button>
       <h2 class="section">${esc(view.title)}${view.add ? ` <button class="btn small" id="${view.add}">＋ Add</button>` : ""}</h2>${view.html()}`
    : views.map((v) => `<button class="item menu" data-view="${v.key}"><div class="what">${esc(v.title)}<div class="sub">${esc(v.sub)}</div></div><span class="chev">›</span></button>`).join("")
      + `<div class="version">Jarvis ${esc(loadedVersion || "")}${window.JarvisPhone && window.JarvisPhone.build ? ` · app build ${window.JarvisPhone.build()}` : ""}</div>`;
  $$("[data-view]", page).forEach((b) => (b.onclick = () => {
    moreView = b.dataset.view; history.pushState({ more: moreView }, "", "#more"); loadMore(); window.scrollTo(0, 0);
  }));
  on("#more-back", () => history.back());
  const refresh = () => loadMore();
  $$("[data-approval]", page).forEach((c) => {
    const id = c.dataset.approval;
    $(".ap-yes", c).onclick = () => guarded(async () => { toast((await post(`/api/approvals/${id}/approve`)).result); refresh(); });
    $(".ap-no", c).onclick = () => guarded(async () => { toast((await post(`/api/approvals/${id}/deny`)).result); refresh(); });
  });
  on("#add-reminder", () => reminderSheet(null, refresh));
  on("#add-routine", () => routineSheet(null, refresh));
  on("#add-fact", () => memorySheet("facts", null, refresh));
  on("#add-note", () => memorySheet("notes", null, refresh));
  $$("[data-rem]", page).forEach((b) => (b.onclick = () => reminderSheet(rem.reminders.find((r) => r.id === Number(b.dataset.rem)), refresh)));
  $$("[data-rt]", page).forEach((b) => (b.onclick = () => routineSheet(rem.routines.find((r) => r.id === Number(b.dataset.rt)), refresh)));
  $$("[data-fact]", page).forEach((b) => (b.onclick = () => memorySheet("facts", mem.facts.find((f) => f.id === Number(b.dataset.fact)), refresh)));
  $$("[data-note]", page).forEach((b) => (b.onclick = () => memorySheet("notes", mem.notes.find((n) => n.id === Number(b.dataset.note)), refresh)));
  onSubmit("#note-search", (e) => { e.preventDefault(); memoryQuery = $("input", e.target).value.trim(); refresh(); });
  if (window.JarvisPhone) {
    on("#phone-listen", (e) => window.JarvisPhone.setListening(e.target.checked));
    on("#phone-assistant", () => window.JarvisPhone.chooseAssistant());
    if (window.JarvisPhone.checkUpdates) on("#phone-update", () => { toast("Checking…"); window.JarvisPhone.checkUpdates(); });
  }
  if ($("#quiet-start")) api("/api/quiet-hours").then((q) => { $("#quiet-start").value = q.start; $("#quiet-end").value = q.end; }).catch(() => {});
  on("#quiet-save", async () => {
    try {
      const q = await api("/api/quiet-hours", { method: "POST", json: { start: $("#quiet-start").value, end: $("#quiet-end").value } });
      toast(q.said);
    } catch (err) { toast(err.message); }
  });
  const toneUrl = () => `/api/ringtone?text=${encodeURIComponent($("#ringtone-text").value.trim() || "Pardon me, sir.")}`;
  onSubmit("#ringtone", (e) => e.preventDefault());
  on("#ringtone-hear", () => new Audio(toneUrl()).play().catch(() => toast("Couldn't play it")));
  on("#ringtone-get", (e) => { e.currentTarget.href = toneUrl(); });
  on("#fresh-start", async () => { await post("/api/fresh-start"); toast("Fresh start: the conversation so far is out of view"); });
  on("#sign-out", async () => { await post("/api/logout"); handsFree.stop(); showLogin(); });
  on("#add-source", () => sourceSheet(null, src.sections, refresh));
  $$("[data-src]", page).forEach((b) => (b.onclick = () => sourceSheet(src.sources.find((s) => s.id === Number(b.dataset.src)), src.sections, refresh)));
  on("#add-lesson", () => lessonSheet(null, refresh));
  $$("[data-les]", page).forEach((b) => (b.onclick = () => lessonSheet(les.lessons.find((x) => x.id === Number(b.dataset.les)), refresh)));
  on("#add-interest", () => interestSheet(ints.kinds, refresh));
  $$("[data-int]", page).forEach((b) => (b.onclick = () => {
    const it = ints.interests.find((x) => x.id === Number(b.dataset.int));
    openSheet({ title: it.topic, note: `${it.kind}${it.symbol ? " · " + it.symbol : ""}, ${it.origin === "you" ? "added by you" : "learned from conversation"}.`, fields: [],
      actions: [{ label: "Remove", danger: true, run: async () => { await del(`/api/interests/${it.id}`); toast("Removed"); refresh(); } }] });
  }));
  if (dev.enabled) {
    on("#add-devname", () => deviceNameSheet(null, refresh));
    $$("[data-dev]", page).forEach((b) => (b.onclick = () => deviceNameSheet(dev.names.find((d) => d.entity === b.dataset.dev), refresh)));
  }
}

function sourceSheet(s, sections, refresh) {
  const isNew = !s;
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    await (isNew ? post("/api/sources", v) : put(`/api/sources/${s.id}`, v));
    toast(isNew ? "Added" : "Saved"); refresh();
  } }];
  if (!isNew) {
    actions.push({ label: "Preview", run: async () => {
      const r = await api(`/api/sources/${s.id}/preview`);
      toast(r.ok ? r.headlines.slice(0, 3).join(" · ") : `Couldn't read it: ${r.error}`);
      return true;  // keep the sheet open
    } });
    actions.push({ label: "Remove", danger: true, run: async () => { await del(`/api/sources/${s.id}`); toast("Removed"); refresh(); } });
  }
  openSheet({ title: isNew ? "New source" : "Source",
    note: "A news site, a feed or a podcast. Jarvis finds the headlines himself; use Preview to check.",
    fields: [
      { name: "section", label: "Section", type: "select", value: s?.section || "local", options: Object.entries(sections) },
      { name: "name", label: "Name", value: s?.name || "", placeholder: "Houston Chronicle" },
      { name: "url", label: "Web address", value: s?.url || "", placeholder: "https://…" },
      { name: "keep", label: "Only links containing (optional)", value: s?.keep || "", placeholder: "e.g. /houston/" },
      { name: "enabled", label: "Include in the briefing", type: "select", value: s ? String(s.enabled) : "1", options: [["1", "Yes"], ["0", "No"]] },
    ], actions });
}

function lessonSheet(l, refresh) {
  const actions = [{ label: l ? "Save" : "Add", primary: true, run: async (v) => {
    await (l ? put(`/api/lessons/${l.id}`, v) : post("/api/lessons", v)); toast(l ? "Saved" : "Added"); refresh(); } }];
  if (l) actions.push({ label: "Remove", danger: true, run: async () => { await del(`/api/lessons/${l.id}`); toast("Removed"); refresh(); } });
  openSheet({ title: l ? "Lesson" : "New lesson",
    note: l && l.source ? `Learned from: “${l.source}”` : "Jarvis follows these whenever the situation comes up. Use “always” for everything.",
    fields: [
      { name: "situation", label: "When", value: l?.situation || "", placeholder: "the user asks for NBA stats, or: always" },
      { name: "phrase", label: "Or when you say exactly (a spoken shortcut)", value: l?.phrase || "", placeholder: "optional" },
      { name: "lesson", label: "Do this", type: "textarea", value: l?.lesson || "", placeholder: "Use NBA.com" },
    ], actions });
}

function interestSheet(kinds, refresh) {
  openSheet({ title: "New interest", note: "Jarvis usually learns these himself. Stocks need a ticker, coins a name like bitcoin.",
    fields: [
      { name: "topic", label: "Interest", value: "", placeholder: "World of Warcraft, Nvidia, Bitcoin…" },
      { name: "kind", label: "Kind", type: "select", value: "topic", options: kinds.map((k) => [k, k]) },
      { name: "symbol", label: "Ticker or coin (stocks and crypto)", value: "", placeholder: "NVDA", show: (v) => ["stock", "crypto"].includes(v.kind) },
    ],
    actions: [{ label: "Add", primary: true, run: async (v) => { await post("/api/interests", v); toast("Added"); refresh(); } }] });
}

function deviceNameSheet(d, refresh) {
  const isNew = !d;
  const actions = [{ label: isNew ? "Add" : "Save", primary: true, run: async (v) => {
    await put("/api/device-names", { ...v, old: d?.entity }); toast("Saved"); refresh();
  } }];
  if (!isNew) actions.push({ label: "Remove", danger: true, run: async () => {
    await del(`/api/device-names/${encodeURIComponent(d.entity)}`); toast("Removed"); refresh();
  } });
  openSheet({ title: isNew ? "Name a device" : "Device name", note: "What you call it, and its Home Assistant entity id. Jarvis always knows these, with their live state.",
    fields: [{ name: "name", label: "Name", value: d?.name || "", placeholder: "Back door" },
             { name: "entity", label: "Entity id", value: d?.entity || "", placeholder: "binary_sensor.back_door_sensor_intrusion" }],
    actions });
}

// --- hands-free mode ----------------------------------------------------------------------------
// The tab becomes a room: the mic streams to Jarvis (16 kHz PCM in small POSTs) and his replies
// and announcements come back over an event stream and play here.
const handsFree = {
  on: false, ctx: null, stream: null, node: null, source: null, events: null, rid: null,
  pending: [], sending: false, playing: null, queue: [], wakeLock: null,

  async start() {
    if (this.on) return;
    try {
      this.rid = sessionStorage.getItem("jarvis-room") || Math.random().toString(36).slice(2, 12);
      sessionStorage.setItem("jarvis-room", this.rid);
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      this.ctx = new AudioContext();
      await this.ctx.audioWorklet.addModule(`/room-worklet.js?v=${loadedVersion}`);
      this.source = this.ctx.createMediaStreamSource(this.stream);
      this.node = new AudioWorkletNode(this.ctx, "jarvis-mic");
      this.node.port.onmessage = (e) => this.queueAudio(e.data);
      this.source.connect(this.node);
      this.events = new EventSource(`/api/room/${this.rid}/events`);
      this.events.onmessage = (e) => this.onEvent(JSON.parse(e.data));
      this.events.onerror = () => this.setState(this.on ? "reconnecting" : "off");
      this.on = true;
      try { this.wakeLock = await navigator.wakeLock?.request("screen"); } catch { /* optional */ }
      this.setState("loading");
      if (this.ctx.state === "suspended") { // browsers need a tap before audio can start
        toast("Tap anywhere to start hands-free");
        document.addEventListener("pointerdown", () => this.ctx?.resume(), { once: true });
      }
    } catch (err) { toast("Hands-free unavailable: " + err.message); this.stop(); }
  },
  stop() {
    this.on = false; localStorage.removeItem("jarvis-handsfree");  // (older versions auto-started from this)
    this.events?.close(); this.events = null;
    this.stream?.getTracks().forEach((t) => t.stop()); this.stream = null;
    try { this.playing?.stop(); } catch { /* already stopped */ }
    this.ctx?.close().catch(() => {}); this.ctx = null; this.queue = []; this.pending = [];
    this.wakeLock?.release?.().catch?.(() => {}); this.wakeLock = null;
    this.setState("off");
  },
  queueAudio(buffer) { // 1280 samples (80 ms) at a time; send about every 320 ms
    if (!this.on) return;
    const frame = new Int16Array(buffer), now = Date.now();
    if (this.lastFrameAt) this.micGap = Math.max(this.micGap || 0, now - this.lastFrameAt);  // the mic stalling
    this.lastFrameAt = now;
    if (!this.pending.length) this.firstAt = Date.now() - 80;  // when the oldest unsent audio was recorded
    this.pending.push(frame);
    this.showLevel(frame);
    if (this.pending.length >= 4 && !this.sending) this.flushAudio();
  },
  async flushAudio() {
    this.sending = true;
    while (this.pending.length >= 4 && this.on) {
      const frames = this.pending.splice(0, this.pending.length), capturedAt = this.firstAt;
      const total = frames.reduce((n, f) => n + f.length, 0), out = new Int16Array(total);
      let o = 0; for (const f of frames) { out.set(f, o); o += f.length; }
      const sentAt = Date.now(), diag = { "X-Mic-Gap": String(this.micGap || 0), "X-Upload-Ms": String(this.slowUpload || 0) };
      this.micGap = 0; this.slowUpload = 0;
      try {
        const res = await fetch(`/api/room/${this.rid}/audio`, { method: "POST", body: out.buffer, credentials: "same-origin",
          headers: { "X-Captured-At": String(capturedAt), "X-Client-Now": String(sentAt), ...diag } });
        this.slowUpload = Math.max(this.slowUpload || 0, Date.now() - sentAt);  // reported with the next one
        if (res.status === 410 || res.status === 404) { await new Promise((r) => setTimeout(r, 500)); }
      } catch { await new Promise((r) => setTimeout(r, 1000)); }
    }
    this.sending = false;
  },
  async onEvent(ev) {
    if (ev.type === "state") this.setState(ev.state);
    else if (ev.type === "audio") { // decode now, while what's before it plays, so there's no gap
      ev.decoded = (async () => { if (!this.ctx) return null;
        const bytes = Uint8Array.from(atob(ev.wav), (c) => c.charCodeAt(0)); return this.ctx.decodeAudioData(bytes.buffer); })();
      ev.decoded.catch(() => {});
      this.queue.push(ev); if (!this.playing) this.playNext();
    }
    else if (ev.type === "stop") { this.queue = []; this.cut = (this.cut || 0) + 1; try { this.playing?.stop(); } catch { /* done */ } }
    else if (ev.type === "heard") showLive("user", ev.text);
    else if (ev.type === "reply") { showLive("assistant", ev.text); refreshTagsSoon(); }
    else if (ev.type === "announce") showLive("assistant", "🔔 " + ev.text);
    else if (ev.type === "error") toast(ev.text);
  },
  async playNext() {
    const ev = this.queue.shift();
    if (!ev || !this.ctx) { this.playing = null; return; }
    const ack = () => fetch(`/api/room/${this.rid}/played`, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: ev.id }) }).catch(() => {});
    try {
      this.playing = true;  // claimed while decoding, so a second sentence doesn't start alongside
      if (this.ctx.state === "suspended") await this.ctx.resume();
      const cut = this.cut;
      const audio = await ev.decoded;
      if (cut !== this.cut) { ack(); this.playNext(); return; }  // interrupted while decoding
      if (!audio) throw new Error("no audio");
      const src = this.ctx.createBufferSource(); src.buffer = audio; src.connect(this.ctx.destination);
      this.playing = src;
      src.onended = () => { ack(); this.playNext(); };
      src.start();
    } catch { ack(); this.playNext(); }
  },
  showLevel(frame) { // the dot on the button glows with the mic level, so you can see it hears you
    let sum = 0; for (let i = 0; i < frame.length; i += 4) sum += frame[i] * frame[i];
    const db = 10 * Math.log10(sum / (frame.length / 4) / 32768 / 32768 + 1e-12);
    const level = Math.max(0, Math.min(1, (db + 70) / 50));  // -70 dBFS = nothing, -20 = loud
    this.level = Math.max(level, (this.level || 0) * 0.85);
    const dot = $("#handsfree .dot"); if (dot) dot.style.boxShadow = `0 0 ${2 + this.level * 14}px ${1 + this.level * 5}px rgba(240, 180, 60, ${0.25 + this.level * 0.75})`;
  },
  setState(state) {
    const btn = $("#handsfree"), labels = { off: "Hands-free", loading: "Starting…", idle: "Say “Hey Jarvis”", listening: "Listening…",
      thinking: "Thinking… (tap to stop)", speaking: "Speaking (tap to stop)", reconnecting: "Reconnecting…", paused: "Paused" };
    btn.dataset.state = this.on ? state : "off";
    btn.classList.toggle("on", this.on);
    $("#hf-label").textContent = labels[this.on ? state : "off"] || state;
  },
};
async function showLive(role, text) {
  if (!$("#messages").childElementCount) await loadChat().catch(() => {});
  addMsg(role, text, "", new Date(), "Spoken");
  if (role === "assistant" && current !== "chat") toast(text.length > 90 ? text.slice(0, 90) + "…" : text);
}
$("#handsfree").addEventListener("click", () => {
  if (!handsFree.on) return handsFree.start();
  const state = $("#handsfree").dataset.state;
  if (state === "speaking" || state === "thinking") { // a tap interrupts him; he then listens
    handsFree.onEvent({ type: "stop" });
    fetch(`/api/room/${handsFree.rid}/interrupt`, { method: "POST", credentials: "same-origin" }).catch(() => {});
    return;
  }
  handsFree.stop();
});

// --- start ----------------------------------------------------------------------------------
window.addEventListener("error", (e) => toast("Error: " + e.message));
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
api("/api/me").then((me) => {
  showApp();
  if (!me.hands_free) $("#handsfree").classList.add("hidden");
  // Hands-free starts only when you tap its button: never on its own when the app opens.
}).catch((err) => {
  showLogin(); // whatever went wrong, never leave a blank screen
  if (err.message !== "signed out") $("#login-error").textContent = "Couldn't reach Jarvis: " + err.message;
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && current !== "chat" && $("#sheet").classList.contains("hidden")) load(current);
});
