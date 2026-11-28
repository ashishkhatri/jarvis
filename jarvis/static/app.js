// Jarvis phone app. No build step: plain JavaScript talking to /api.
const $ = (s) => document.querySelector(s);
const pages = { today: "Today", chat: "Chat", trackers: "Trackers", approvals: "Approvals" };
let current = "today";

async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts,
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {} });
  if (res.status === 401) { showLogin(); throw new Error("signed out"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Error ${res.status}`);
  return data;
}

function toast(text) {
  const t = $("#toast"); t.textContent = text; t.classList.remove("hidden");
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.add("hidden"), 3500);
}
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// --- sign in --------------------------------------------------------------------------
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); $("#password").focus(); }
function showApp() { $("#login").classList.add("hidden"); $("#app").classList.remove("hidden"); go(location.hash.slice(1) || "today"); }

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#login-error").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("#password").value }) });
    $("#password").value = ""; showApp();
  } catch (err) { $("#login-error").textContent = err.message; }
});

// --- navigation -------------------------------------------------------------------------
function go(page) {
  if (!pages[page]) page = "today";
  current = page;
  history.replaceState(null, "", "#" + page);
  document.querySelectorAll(".page").forEach((p) => p.classList.add("hidden"));
  $("#page-" + page).classList.remove("hidden");
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  $("#page-title").textContent = pages[page];
  load(page);
}
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => go(b.dataset.page)));
$("#refresh").addEventListener("click", () => load(current));
window.addEventListener("hashchange", () => go(location.hash.slice(1)));

async function load(page) {
  try {
    if (page === "today") await loadToday();
    if (page === "chat") await loadChat();
    if (page === "trackers") await loadTrackers();
    if (page === "approvals") await loadApprovals();
  } catch (err) { if (err.message !== "signed out") toast(err.message); }
}

function setBadge(n) {
  const b = $("#approval-count");
  b.textContent = n; b.classList.toggle("hidden", !n);
}

// --- today ------------------------------------------------------------------------------
function itemHtml(it) {
  if (it.type === "event") {
    const time = it.all_day ? "All day" : esc(it.start);
    const sub = [it.end && !it.all_day ? `until ${esc(it.end)}` : "", it.where ? esc(it.where) : "",
                 it.repeats ? esc(it.repeats) : ""].filter(Boolean).join(" · ");
    return `<div class="item"><div class="time">${time}</div><div class="what">${esc(it.title)}
            ${sub ? `<div class="sub">${sub}</div>` : ""}</div></div>`;
  }
  const label = it.type === "morning briefing" ? "Morning briefing" : esc(it.text);
  return `<div class="item reminder"><div class="time">${esc(it.time)}</div><div class="what">${label}
          <div class="sub">${esc(it.type)}${it.repeats ? " · " + esc(it.repeats) : ""}</div></div></div>`;
}

async function loadToday() {
  const data = await api("/api/today");
  setBadge(data.approvals.length);
  let html = "";
  if (data.approvals.length)
    html += `<div class="banner" onclick="go('approvals')">${data.approvals.length} action(s) waiting for your OK</div>`;
  data.days.forEach((d, i) => {
    html += `<div class="day ${i === 0 ? "today" : ""}"><h2>${esc(d.heading)}</h2>`;
    html += d.items.length ? d.items.map(itemHtml).join("") : `<div class="empty">Nothing scheduled</div>`;
    html += `</div>`;
  });
  $("#page-today").innerHTML = html;
}

// --- chat -------------------------------------------------------------------------------
function addMsg(role, text, extra = "") {
  const div = document.createElement("div");
  div.className = `msg ${role} ${extra}`; div.textContent = text;
  $("#messages").appendChild(div); $("#messages").scrollTop = 1e9;
  return div;
}

async function loadChat() {
  if ($("#messages").childElementCount) return;
  const hist = await api("/api/history");
  hist.forEach((m) => addMsg(m.role, m.text));
  if (!hist.length) addMsg("assistant", "Good to see you. What can I do?");
}

$("#chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("#chat-input").value.trim();
  if (!text) return;
  $("#chat-input").value = "";
  addMsg("user", text);
  const wait = addMsg("assistant", "…", "pending");
  try {
    const { reply } = await api("/api/chat", { method: "POST", body: JSON.stringify({ text }) });
    wait.textContent = reply || "(no reply)"; wait.classList.remove("pending");
  } catch (err) { wait.textContent = err.message; }
});

// hold to talk
let recorder = null, chunks = [];
async function startTalk(e) {
  e.preventDefault();
  if (recorder) return;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recorder = new MediaRecorder(stream);
    chunks = [];
    recorder.ondataavailable = (ev) => chunks.push(ev.data);
    recorder.onstop = () => { stream.getTracks().forEach((t) => t.stop()); sendTalk(); };
    recorder.start();
    $("#talk").classList.add("recording");
  } catch (err) { toast("Microphone unavailable: " + err.message); recorder = null; }
}
function stopTalk(e) {
  e.preventDefault();
  if (!recorder) return;
  $("#talk").classList.remove("recording");
  recorder.stop();
}
async function sendTalk() {
  const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
  recorder = null;
  if (blob.size < 2000) return toast("Hold the button while you speak");
  const wait = addMsg("user", "🎙 …", "pending");
  const form = new FormData(); form.append("audio", blob, "talk.webm");
  try {
    const r = await api("/api/voice", { method: "POST", body: form });
    if (!r.heard) { wait.remove(); return toast("I didn't catch that"); }
    wait.textContent = r.heard; wait.classList.remove("pending");
    addMsg("assistant", r.reply);
    if (r.audio) new Audio("data:audio/wav;base64," + r.audio).play().catch(() => {});
  } catch (err) { wait.textContent = err.message; }
}
const talk = $("#talk");
talk.addEventListener("pointerdown", startTalk);
talk.addEventListener("pointerup", stopTalk);
talk.addEventListener("pointerleave", stopTalk);
talk.addEventListener("contextmenu", (e) => e.preventDefault());

// --- trackers ---------------------------------------------------------------------------
function trackersHtml(list) {
  if (!list.length) return `<div class="empty">Nothing tracked yet. Ask Jarvis to track something, e.g.
    "track Cimi's medicine every 6 hours, max 4 a day, never early".</div>`;
  return list.map((t) => `<div class="card"><h3>${esc(t.name)}</h3><p>${esc(t.status.split(": ").slice(1).join(": "))}</p>
      <div class="row"><button class="btn primary" onclick="logTracker(${t.id}, this)">Done just now</button></div></div>`).join("");
}
async function loadTrackers() { $("#page-trackers").innerHTML = trackersHtml(await api("/api/trackers")); }
async function logTracker(id, btn) {
  btn.disabled = true;
  try {
    const r = await api(`/api/trackers/${id}/log`, { method: "POST" });
    toast(r.result.replace(/^Logged\.\s*/, "Logged: "));
    $("#page-trackers").innerHTML = trackersHtml(r.trackers);
  } catch (err) { toast(err.message); btn.disabled = false; }
}

// --- approvals --------------------------------------------------------------------------
async function loadApprovals() {
  const list = await api("/api/approvals");
  setBadge(list.length);
  $("#page-approvals").innerHTML = list.length ? list.map((a) => `<div class="card">
      <h3>${esc(a.tool.replace(/_/g, " "))}</h3>
      <p>${esc(Object.entries(a.args || {}).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(", "))}</p>
      <div class="row"><button class="btn primary" onclick="decide(${a.id}, 'approve', this)">Approve</button>
      <button class="btn danger" onclick="decide(${a.id}, 'deny', this)">Deny</button></div></div>`).join("")
    : `<div class="empty">Nothing waiting for your OK.</div>`;
}
async function decide(id, action, btn) {
  btn.disabled = true;
  try { const r = await api(`/api/approvals/${id}/${action}`, { method: "POST" }); toast(r.result); loadApprovals(); }
  catch (err) { toast(err.message); btn.disabled = false; }
}

// --- start ------------------------------------------------------------------------------
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
window.addEventListener("error", (e) => toast("Error: " + e.message));
api("/api/me").then(showApp).catch((err) => {
  showLogin();   // whatever went wrong, never leave a blank screen
  if (err.message !== "signed out") $("#login-error").textContent = "Couldn't reach Jarvis: " + err.message;
});
document.addEventListener("visibilitychange", () => { if (!document.hidden && current !== "chat") load(current); });
