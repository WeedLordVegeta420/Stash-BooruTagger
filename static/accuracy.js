"use strict";

const $ = (id) => document.getElementById(id);
const state = { data: null, editing: null };

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((body && body.detail) || body || `HTTP ${r.status}`);
  return body;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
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
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : 3500);
}

const fmt = (n) => (n ?? 0).toLocaleString();
const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);
const display = (tag) => tag.replace(/_/g, " ");
const baseThreshold = (kind) => kind === "tag" ? state.data.thresholds.general
  : Math.max(state.data.thresholds.general, state.data.thresholds.character);

// ---------------------------------------------------------------- data
async function load() {
  const model = $("model").value;
  try {
    state.data = await api("/api/accuracy?" + new URLSearchParams(model ? { model } : {}));
  } catch (e) {
    toast(e.message, true);
    return;
  }
  const d = state.data;
  const known = new Set(d.models.map((m) => m.model));
  const options = [...d.models];
  if (!known.has(d.model)) options.unshift({ model: d.model, decisions: 0, images: 0 });
  $("model").replaceChildren(...options.map((m) =>
    el("option", { value: m.model }, `${m.model} (${fmt(m.decisions)} decisions, ${fmt(m.images)} images)`)));
  $("model").value = d.model;
  render();
}

function visible() {
  const show = $("show").value, q = $("filter").value.trim().toLowerCase().replace(/ /g, "_");
  return state.data.tags.filter((t) =>
    (show === "all" || (show === "recommended" && t.recommendation) ||
     (show === "rules" && (Object.keys(t.rule).length || t.hidden)) || (show === "blind" && t.blind_spot)) &&
    (!q || t.tag.includes(q)));
}

// ---------------------------------------------------------------- rendering
function render() {
  const d = state.data;
  const recs = d.tags.filter((t) => t.recommendation).length;
  const decisions = d.models.find((m) => m.model === d.model)?.decisions || 0;
  $("summary").textContent = `${fmt(decisions)} decisions · ${fmt(d.tags.length)} tags · ${fmt(recs)} recommendation${recs === 1 ? "" : "s"}`;
  const rows = visible();
  $("rows").replaceChildren(...rows.map(row));
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = !d.tags.length
    ? "No saves recorded for this model yet. Every save in the tagger from now on adds to this page."
    : $("show").value === "recommended"
      ? `No recommendations yet: a tag needs at least 10 kept-or-dropped saves first. Pick "All tags with saves" to see progress.`
      : "Nothing matches.";
}

// Kept and dropped confidence ranges (min–max, tick at the median) on a 0–1 scale.
function rangeBar(t) {
  const span = (r, cls) => r ? el("span", { class: `range ${cls}`, style: `left:${r[0] * 100}%;width:${Math.max(0.8, (r[2] - r[0]) * 100)}%` },
    el("i", { style: `left:${((r[1] - r[0]) / Math.max(0.001, r[2] - r[0])) * 100}%` })) : null;
  const thr = t.rule.threshold ?? baseThreshold(t.kind);
  return el("div", { class: "rangebar", title:
      [t.kept_range && `Kept: ${t.kept_range.map((x) => x.toFixed(2)).join(" / ")} (min / median / max)`,
       t.dropped_range && `Dropped: ${t.dropped_range.map((x) => x.toFixed(2)).join(" / ")}`,
       `Threshold ${thr.toFixed(2)}`].filter(Boolean).join("\n") },
    span(t.dropped_range, "dropped"), span(t.kept_range, "kept"),
    el("span", { class: "range-mark", style: `left:${thr * 100}%` }));
}

function settingCell(t) {
  const parts = [];
  if (t.hidden) parts.push(el("span", { class: "tagkind" }, "never suggested"));
  if (t.rule.threshold != null) parts.push(el("span", { class: "tagkind on" }, `threshold ${t.rule.threshold.toFixed(2)}`));
  if (t.rule.no_auto) parts.push(el("span", { class: "tagkind new" }, "no auto-apply"));
  const buttons = [];
  if (state.editing === t.key) return thresholdForm(t);
  buttons.push(el("button", { type: "button", class: "small-btn", onclick: () => { state.editing = t.key; render(); } }, "Threshold…"));
  buttons.push(t.rule.no_auto
    ? el("button", { type: "button", class: "small-btn", onclick: () => act(t, "auto") }, "Allow auto")
    : el("button", { type: "button", class: "small-btn", onclick: () => act(t, "no_auto") }, "No auto"));
  if (Object.keys(t.rule).length) buttons.push(el("button", { type: "button", class: "small-btn", onclick: () => act(t, "reset") }, "Reset"));
  return el("div", { class: "setting" }, el("div", { class: "row" }, parts), el("div", { class: "row" }, buttons));
}

function thresholdForm(t) {
  const input = el("input", { type: "number", min: 0.05, max: 0.99, step: 0.01, value: (t.rule.threshold ?? baseThreshold(t.kind)).toFixed(2) });
  const ok = () => act(t, "threshold", parseFloat(input.value));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") ok();
    if (e.key === "Escape") { state.editing = null; render(); }
  });
  setTimeout(() => input.focus());
  return el("div", { class: "row threshold-form" }, input,
    el("button", { type: "button", class: "primary small-btn", onclick: ok }, "Set"),
    el("button", { type: "button", class: "small-btn", onclick: () => { state.editing = null; render(); } }, "Cancel"));
}

function recCell(t) {
  const r = t.recommendation;
  const out = [];
  if (r) {
    const label = { never: "Never suggest", threshold: `Raise threshold to ${r.value?.toFixed(2)}`,
                    lower: `Lower threshold to ${r.value?.toFixed(2)}`, no_auto: "Don't auto-apply" }[r.rec];
    const action = { never: "never", threshold: "threshold", lower: "threshold", no_auto: "no_auto" }[r.rec];
    out.push(el("div", {}, el("b", {}, label)), el("div", { class: "muted small" }, r.text),
      el("div", { class: "row" },
        el("button", { type: "button", class: "primary small-btn", onclick: () => act(t, action, r.value) }, "Apply"),
        el("button", { type: "button", class: "small-btn", onclick: () => act(t, "dismiss", null, r.rec) }, "Dismiss")));
  }
  if (t.blind_spot) out.push(el("div", { class: "muted small" }, "ℹ " + t.blind_spot));
  return out;
}

function row(t) {
  const n = t.kept + t.dropped;
  return el("tr", { class: t.hidden ? "handled" : "" },
    el("td", {}, el("div", { class: "mname" }, display(t.tag)),
      el("a", { class: "muted small", href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(t.tag)}`, target: "_blank", rel: "noopener" }, t.tag + " ↗")),
    el("td", {}, el("span", { class: `tagkind ${t.kind === "tag" ? "" : t.kind}` }, t.kind)),
    el("td", { class: "num", title: Object.entries(t.counts).map(([k, v]) => `${k.replace("_", " ")}: ${v}`).join("\n") }, fmt(n + (t.counts.missed || 0))),
    el("td", { class: "num" }, n ? `${pct(t.kept_rate)}` : "–", el("div", { class: "muted small" }, n ? `${t.kept} / ${n}` : "")),
    el("td", {}, rangeBar(t)),
    el("td", {}, settingCell(t)),
    el("td", {}, recCell(t)));
}

// ---------------------------------------------------------------- actions
async function act(t, action, value = null, rec = null) {
  if (action === "never" && !confirm(`Add ${t.tag} to Never suggest? It stops being suggested anywhere (undo in Settings).`)) return;
  if (action === "threshold" && !(value > 0 && value < 1)) {
    toast("Threshold must be between 0 and 1", true);
    return;
  }
  try {
    await api("/api/accuracy/apply", { method: "POST", body: { model: state.data.model, key: t.key, action, value, rec } });
  } catch (e) {
    toast(e.message, true);
    return;
  }
  state.editing = null;
  toast({ never: `${t.tag} won't be suggested any more`, threshold: `${t.tag}: own threshold ${value?.toFixed(2)}`,
          no_auto: `Batch jobs won't auto-apply ${t.tag}`, auto: `Batch jobs may auto-apply ${t.tag} again`,
          reset: `${t.tag} uses the normal thresholds again`, dismiss: "Dismissed" }[action]);
  await load();
}

// ---------------------------------------------------------------- init
$("model").onchange = load;
$("show").onchange = render;
$("filter").oninput = render;
load();
