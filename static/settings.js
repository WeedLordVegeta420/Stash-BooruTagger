"use strict";
// The Settings page: one form for /api/settings. Save writes everything, then checks Stash again.

const $ = (id) => document.getElementById(id);
const form = $("settings-form");
let saved = null;   // the settings as last loaded or saved
let saving = false;

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((body && body.detail) || body || `HTTP ${r.status}`);
  return body;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : 3000);
}

async function checkStatus() {
  const s = $("status");
  s.textContent = "Checking Stash…";
  s.className = "status";
  try {
    const st = await api("/api/status");
    s.textContent = st.ok ? `Connected: Stash ${st.version}` : "Can't reach Stash";
    s.className = "status " + (st.ok ? "ok" : "err");
    s.title = st.ok ? st.url : st.error;
    $("settings-msg").textContent = st.ok ? "" : st.error;
    return st.ok;
  } catch (e) {
    s.textContent = "Server error";
    s.className = "status err";
    s.title = e.message;
    return false;
  }
}

// ---------------------------------------------------------------- the form
function fill(s) {
  for (const input of form.elements) {
    if (!input.name || !(input.name in s)) continue;
    if (input.type === "checkbox") input.checked = !!s[input.name];
    else if (Array.isArray(s[input.name])) input.value = s[input.name].join(", ");
    else input.value = s[input.name];
  }
  form.stash_api_key.value = "";
  form.stash_api_key.placeholder = s.has_api_key ? "•••••• (saved — leave blank to keep)" : "(Settings → Security in Stash)";
  form.clear_api_key.checked = false;
  // Settings fixed by environment variables (e.g. in docker-compose.yml) can't be changed here.
  const ENV_NAMES = { stash_url: "STASH_URL", stash_api_key: "STASH_API_KEY", stash_public_url: "STASH_PUBLIC_URL" };
  for (const [name, variable] of Object.entries(ENV_NAMES)) {
    const fixed = (s.env_overrides || []).includes(name);
    form[name].disabled = fixed;
    form[name].dataset.title ??= form[name].title;
    form[name].title = fixed ? `Set by the ${variable} environment variable` : form[name].dataset.title;
    if (name === "stash_api_key") {
      form.clear_api_key.disabled = fixed;
      if (fixed) form.stash_api_key.placeholder = `(set by ${variable})`;
    }
  }
  markDirty();
}

function values() {
  const data = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    data[input.name] = input.type === "checkbox" ? input.checked : input.value;
  }
  return data;
}

let clean = "";
function markDirty() {
  // The Dashboard's sections only matter while it's shown.
  $("dashboard-parts").classList.toggle("off", !form.library_dashboard.checked);
  const dirty = JSON.stringify(values()) !== clean;
  $("settings-save").disabled = !dirty || saving;
  $("settings-revert").disabled = !dirty || saving;
  document.title = (dirty ? "• " : "") + "Settings · Stash BooruTagger";
  return dirty;
}

// Changing the default model fills in its suggested thresholds (still to be saved; Revert undoes it).
const SUGGESTED_FIELDS = { threshold: "General threshold", character_threshold: "Character threshold",
  batch_auto_threshold: "Auto-apply tags", batch_auto_character_threshold: "Auto-apply performers" };
let models = [];
function suggest() {
  const m = models.find((x) => x.key === form.model.value);
  const note = $("model-suggested");
  if (!m?.suggested) { note.hidden = true; return; }
  const changed = [];
  for (const [name, label] of Object.entries(SUGGESTED_FIELDS)) {
    const v = m.suggested[name];
    if (v == null || +form[name].value === v) continue;
    changed.push(`${label} ${form[name].value || "never"} → ${v}`);
    form[name].value = v;
  }
  note.textContent = changed.length ? `Suggested for this model: ${changed.join(", ")}. Save to keep them, or change them first.`
    : "These already are the suggested values for this model.";
  note.hidden = false;
  markDirty();
}

async function load() {
  const s = await Promise.all([api("/api/models"), api("/api/settings")]).then(([m, s]) => { models = m; return s; });
  $("model-suggested").hidden = true;
  form.model.replaceChildren(...models.map((m) => Object.assign(document.createElement("option"), { value: m.key, textContent: m.label })));
  saved = s;
  applyBlur(s.blur_images);
  fill(s);
  clean = JSON.stringify(values());
  markDirty();
  ratingsStatus();
}

// How keeping ratings up to date is going (app/autorate.py).
async function ratingsStatus() {
  const box = $("ratings-status");
  try {
    const r = await api("/api/ratings/status");
    const when = (t) => new Date(t * 1000).toLocaleString();
    box.replaceChildren(!r.started
      ? "Not yet: they're kept up to date once a ratings job has written them (Batch jobs → New job → Ratings)."
      : !r.active ? "Off."
      : r.last?.error ? `Last update failed (${when(r.last.at)}): ${r.last.error}`
      : r.last ? `Last updated ${when(r.last.at)}: ${r.last.changed} changed (${r.last.why}).`
      : "On; no update needed yet.");
  } catch (e) {
    box.textContent = e.message;
  }
}

async function save() {
  if (saving || !markDirty()) return;
  saving = true;
  markDirty();
  $("settings-msg").textContent = "Saving…";
  try {
    await api("/api/settings", { method: "POST", body: values() });
    await load();
    $("settings-msg").textContent = "";
    const ok = await checkStatus();
    toast(ok ? "Settings saved" : "Saved, but Stash is not reachable: " + $("status").title, !ok);
  } catch (e) {
    $("settings-msg").textContent = e.message;
  } finally {
    saving = false;
    markDirty();
  }
}

// ---------------------------------------------------------------- wiring
form.model.addEventListener("change", suggest);
form.addEventListener("input", markDirty);
form.addEventListener("change", markDirty);
form.addEventListener("submit", (e) => { e.preventDefault(); save(); });
$("settings-save").onclick = save;
$("settings-revert").onclick = () => { fill(saved); $("model-suggested").hidden = true; };
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "Enter")) { e.preventDefault(); save(); }
});
// Leaving with unsaved changes asks first.
window.addEventListener("beforeunload", (e) => { if (markDirty()) { e.preventDefault(); e.returnValue = ""; } });

(async () => {
  try {
    await load();
  } catch (e) {
    $("settings-msg").textContent = e.message;
  }
  await checkStatus();
})();
