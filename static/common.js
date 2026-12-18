// Shared helpers for the login, exam and proctor pages.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const words = (t) => (t.trim() ? t.trim().split(/\s+/).length : 0);
const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.max(0, s) % 60).padStart(2, "0")}`;
const colorFor = (n) => (n >= 80 ? "var(--good)" : n >= 60 ? "var(--warn)" : "var(--bad)");
const ago = (s) => (s == null ? "-" : s < 5 ? "now" : s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`);

async function api(path, opts) {
  try {
    const r = await fetch(path, opts);
    let data = {};
    try { data = await r.json(); } catch (e) { /* non-JSON */ }
    if (!r.ok && !data.error) data.error = `The server returned an error (HTTP ${r.status}).`;
    return { ok: r.ok, status: r.status, data };
  } catch (e) {
    return { ok: false, status: 0, data: { error: "Could not reach the server." } };
  }
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

function rtcSessionId() {
  return crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function waitForIceGathering(pc, timeout = 15000) {
  if (pc.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    let timer;
    const cleanup = () => {
      clearTimeout(timer);
      pc.removeEventListener("icegatheringstatechange", check);
    };
    const check = () => {
      if (pc.iceGatheringState === "complete") {
        cleanup();
        resolve();
      }
    };
    pc.addEventListener("icegatheringstatechange", check);
    timer = setTimeout(() => {
      cleanup();
      reject(new Error("ICE candidate gathering timed out."));
    }, timeout);
    check();
  });
}

function toast(msg, bad) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : ""); t.textContent = msg; t.setAttribute("role", "status");
  document.body.appendChild(t); setTimeout(() => t.remove(), 3200);
}

// theme (remembered per browser)
(function () {
  try { const t = localStorage.getItem("iae-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) { /* storage blocked */ }
})();
function toggleTheme() {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("iae-theme", root.dataset.theme); } catch (e) { /* ignore */ }
}

// top bar with the signed-in user; extra = html placed before the user chip
function renderBar(user, extra = "") {
  const initials = user.name.split(" ").map((w) => w[0]).slice(0, 2).join("").toUpperCase();
  $("#bar").innerHTML = `<a class="brand" href="/"><span class="logo">IA</span><span>Interview Evaluator</span></a><span class="grow"></span>${extra}
    <button class="btn secondary sm" id="theme" type="button">Theme</button>
    <span class="userchip"><span class="avatar">${esc(initials)}</span><span><b>${esc(user.name)}</b><small>${esc(user.role)}${user.reg_no ? " &middot; " + esc(user.reg_no) : ""}</small></span></span>
    <button class="btn ghost sm" id="logout" type="button">Sign out</button>`;
  $("#theme").onclick = toggleTheme;
  $("#logout").onclick = async () => { await post("/api/auth/logout"); location.href = "/login"; };
}

async function requireUser(role) {
  const { data } = await api("/api/auth/me");
  const u = data.user;
  if (!u) { location.href = "/login?next=" + encodeURIComponent(location.pathname); return null; }
  if (role && u.role !== role) { location.href = "/"; return null; }
  return u;
}

// speech-to-text with the browser's Web Speech API (Chrome, Edge, Safari). Returns false when unsupported.
function attachDictation(ta, btn, onError) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return false;
  const label = btn.textContent;
  let rec = null, base = "";
  btn.classList.remove("hidden");
  btn.addEventListener("click", () => {
    if (rec) { rec.stop(); return; }
    rec = new SR(); rec.lang = "en-IN"; rec.continuous = true; rec.interimResults = true;
    base = ta.value ? ta.value.trim() + " " : "";
    rec.onresult = (e) => {
      let text = "";
      for (let i = 0; i < e.results.length; i++) text += e.results[i][0].transcript;
      ta.value = base + text; ta.dispatchEvent(new Event("input"));  // updates the word count and timers
    };
    rec.onend = () => { rec = null; btn.classList.remove("live"); btn.textContent = label; };
    rec.onerror = () => { if (onError) onError("Microphone unavailable. Check the browser permission for this site."); };
    rec.start(); btn.classList.add("live"); btn.textContent = "Stop recording";
  });
  return true;
}
