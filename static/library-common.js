"use strict";
// Shared by the library pages (library.js, gallery.js, reader.js).

const $ = (id) => document.getElementById(id);
const fmt = (n) => (n ?? 0).toLocaleString();

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  const detail = body && body.detail;
  if (!r.ok) throw new Error((typeof detail === "string" ? detail : detail && JSON.stringify(detail)) || body || `HTTP ${r.status}`);
  return body;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) e.append(c);
  return e;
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

const imageUrl = (id, kind = "image") => `/api/image/${id}/file?kind=${kind}`;

// Ratings are entered as the Settings choose (5 stars, 10 stars or 0.0-10.0); Stash stores 0-100.
function ratingText(r100, system) {
  if (r100 == null) return "";
  if (system === "stars5") return "★".repeat(Math.round(r100 / 20)) + "☆".repeat(5 - Math.round(r100 / 20));
  if (system === "stars10") return `${Math.round(r100 / 10)}/10 ★`;
  return `${(r100 / 10).toFixed(1)} ★`;
}
function ratingChoices(system) {
  if (system === "stars5") return [1, 2, 3, 4, 5].map((n) => [n * 20, "★".repeat(n)]);
  if (system === "stars10") return [...Array(10)].map((_, i) => [(i + 1) * 10, `${i + 1}/10`]);
  return [...Array(10)].map((_, i) => [(i + 1) * 10, `${i + 1}.0`]);
}

// "Page 14 of 26" / "Finished · Read 2 Times" / "Finished · Rereading (Page 5 of 26)".
function progressText(p) {
  if (!p) return "";
  const at = `Page ${fmt(p.page + 1)} of ${fmt(p.pages)}`;
  if (!p.finished) return at;
  return ["Finished", p.reads > 1 ? `Read ${fmt(p.reads)} Times` : "", p.rereading ? `Rereading (${at})` : ""]
    .filter(Boolean).join(" · ");
}
// Where reading goes on from: a first read under way, or a reread of a finished gallery.
const inProgress = (p) => !!p && (!p.finished || p.rereading);

// A box to pick one studio, performer or tag by typing (searching Stash), shown as a removable chip
// once picked. onChange(value) with {id, name} or null.
function entityPicker(box, { label, search, value, onChange }) {
  let current = value;
  let matches = [];
  let timer;
  const render = () => {
    if (current) {
      box.replaceChildren(el("span", { class: "pick-chip", title: label },
        el("span", { class: "muted small" }, label + ": "), current.name,
        el("button", { type: "button", class: "pick-x", title: `Any ${label.toLowerCase()}`,
                       onclick: () => { current = null; render(); onChange(null); } }, "×")));
      return;
    }
    const input = el("input", { type: "search", list: "pick-options", placeholder: `${label}…`, class: "picker-input" });
    const pick = () => matches.find((m) => m.name.toLowerCase() === input.value.trim().toLowerCase());
    input.addEventListener("input", () => {
      const found = pick();
      if (found) { current = found; render(); onChange(found); return; }
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = input.value.trim();
        if (!q) return;
        matches = await api(`${search}?` + new URLSearchParams({ q, limit: 20 })).catch(() => []);
        if (document.activeElement === input) {
          $("pick-options").replaceChildren(...matches.map((m) => el("option", { value: m.name })));
        }
      }, 200);
    });
    input.addEventListener("focus", () => $("pick-options").replaceChildren());
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && pick()) { current = pick(); render(); onChange(current); }
    });
    box.replaceChildren(input);
  };
  render();
  return { set(v) { current = v; render(); } };
}

async function loadSettings() {
  const s = await api("/api/settings");
  if (window.applyBlur) applyBlur(s.blur_images);
  return s;
}

// A thumbnail size slider (the input, with − and + buttons a step at a time): sets --thumb (px) on
// grid, and remembers it under storageKey.
function sizeSlider({ slider, smaller, larger, grid, storageKey, fallback }) {
  const set = (px) => {
    px = Math.min(+slider.max, Math.max(+slider.min, Math.round(px / 10) * 10));
    slider.value = px;
    grid.style.setProperty("--thumb", `${px}px`);
    localStorage.setItem(storageKey, px);
  };
  set(parseInt(localStorage.getItem(storageKey), 10) || fallback);
  slider.oninput = () => set(+slider.value);
  smaller.onclick = () => set(+slider.value - 30);
  larger.onclick = () => set(+slider.value + 30);
}
