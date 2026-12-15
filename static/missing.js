"use strict";

const $ = (id) => document.getElementById(id);
const state = { items: [], waiting: 0, selected: new Set(), aliasing: null, busy: new Set() };
const KIND_LABELS = { tag: "tag", series: "series", performer: "performer" };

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
const keyOf = (it) => `${it.kind}:${it.name.toLowerCase()}`;
const payload = (it) => ({ kind: it.kind, name: it.name, booru: it.booru });
const scopeJob = () => $("scope").value;

// ---------------------------------------------------------------- data
async function loadScopes() {
  const data = await api("/api/review/jobs");
  const wanted = new URLSearchParams(location.search).get("job") || $("scope").value || "";
  $("scope").replaceChildren(
    el("option", { value: "" }, `all jobs (${fmt(data.all)} images)`),
    ...data.jobs.map((j) => el("option", { value: String(j.id) }, `job #${j.id} (${fmt(j.waiting)} images)`)));
  if ([...$("scope").options].some((o) => o.value === wanted)) $("scope").value = wanted;
}

async function load() {
  $("rows").replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "muted" }, el("span", { class: "spinner" }), " Loading…")));
  try {
    const data = await api("/api/missing?" + new URLSearchParams(scopeJob() ? { job: scopeJob() } : {}));
    state.items = data.items;
    state.waiting = data.waiting;
  } catch (e) {
    $("rows").replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "err-text" }, e.message)));
    return;
  }
  const keys = new Set(state.items.map(keyOf));
  for (const k of [...state.selected]) if (!keys.has(k)) state.selected.delete(k);
  render();
}

function visible() {
  const show = $("show").value, kind = $("kind").value, q = $("filter").value.trim().toLowerCase();
  return state.items.filter((it) =>
    (show === "all" || (show === "missing" ? it.state === "missing" : it.state !== "missing")) &&
    (!kind || it.kind === kind) &&
    (!q || it.name.toLowerCase().includes(q) || it.booru.includes(q.replace(/ /g, "_"))));
}

// ---------------------------------------------------------------- rendering
function render() {
  const rows = visible();
  const open = state.items.filter((it) => it.state === "missing");
  $("summary").textContent = `${fmt(state.waiting)} images waiting · ${fmt(open.length)} still missing, ` +
    `${fmt(state.items.length - open.length)} handled`;
  const peak = Math.max(1, ...rows.map((it) => it.images));
  $("rows").replaceChildren(...rows.map((it) => row(it, peak)));
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = state.items.length
    ? "Nothing matches these filters."
    : "Nothing is missing: no image waiting for review needs a tag or performer that isn't in Stash.";
  const selectable = rows.filter((it) => it.state === "missing");
  $("check-all").checked = selectable.length > 0 && selectable.every((it) => state.selected.has(keyOf(it)));
  updateBulk();
}

function updateBulk() {
  const n = selectedItems().length;
  $("sel-count").textContent = n ? `${n} selected` : "";
  $("bulk-create").disabled = $("bulk-hide").disabled = !n;
}

function selectedItems() {
  return state.items.filter((it) => state.selected.has(keyOf(it)) && it.state === "missing");
}

function statusCell(it) {
  if (it.state === "hidden") return el("span", { class: "tagkind" }, "hidden");
  if (it.state === "exists") return el("span", { class: "tagkind on", title: "Now matches this Stash " + (it.kind === "performer" ? "performer" : "tag") }, "in Stash: " + it.existing.name);
  return el("span", { class: "tagkind new" }, "missing");
}

function row(it, peak) {
  const k = keyOf(it);
  const busy = state.busy.has(k);
  const job = scopeJob();
  const open = (id) => `/?mode=review${job ? `&job=${job}` : ""}&image=${id}`;
  const actions = [];
  if (it.state === "missing") {
    actions.push(
      el("button", { type: "button", class: "primary small-btn", disabled: busy, onclick: () => create([it]) }, "Create"),
      el("button", { type: "button", class: "small-btn", disabled: busy, onclick: () => startAlias(it) }, "Alias…"),
      el("button", { type: "button", class: "small-btn", disabled: busy, onclick: () => hide([it]) }, "Hide"));
  } else if (it.state === "hidden") {
    actions.push(el("button", { type: "button", class: "small-btn", disabled: busy, onclick: () => unhide(it) }, "Unhide"));
  }
  const tr = el("tr", { class: it.state !== "missing" ? "handled" : "" },
    el("td", {}, it.state === "missing" ? el("input", {
      type: "checkbox", checked: state.selected.has(k),
      onchange: (e) => { e.target.checked ? state.selected.add(k) : state.selected.delete(k); render(); },
    }) : null),
    el("td", {}, el("div", { class: "mname" }, it.name),
      el("a", { class: "muted small", href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(it.booru)}`,
        target: "_blank", rel: "noopener", title: "Danbooru wiki" }, it.booru + " ↗")),
    el("td", {}, el("span", { class: `tagkind ${it.kind === "performer" ? "performer" : it.kind === "series" ? "series" : ""}` }, KIND_LABELS[it.kind])),
    el("td", { class: "num" }, el("div", { class: "mcount" }, fmt(it.images)),
      el("div", { class: "bl-bar" }, el("span", { style: `width:${(it.images / peak) * 100}%` }))),
    el("td", {}, el("div", { class: "samples" }, it.sample_ids.map((id) =>
      el("a", { href: open(id), title: `Image ${id}: open in the review queue` },
        el("img", { src: `/api/image/${id}/file?kind=thumbnail`, loading: "lazy", alt: "" }))))),
    el("td", {}, statusCell(it)),
    el("td", {}, state.aliasing === k ? aliasForm(it) : el("div", { class: "row" }, actions)));
  return tr;
}

// ---------------------------------------------------------------- actions
async function run(items, fn) {
  for (const it of items) state.busy.add(keyOf(it));
  render();
  try {
    await fn();
  } catch (e) {
    toast(e.message, true);
  } finally {
    for (const it of items) state.busy.delete(keyOf(it));
    await load();
  }
}

async function create(items) {
  const kinds = new Set(items.map((it) => it.kind));
  if (items.length > 1 && !confirm(`Create ${items.length} ${kinds.size === 1 ? [...kinds][0] + (items.length > 1 ? "s" : "") : "tags/performers"} in Stash?`)) return;
  await run(items, async () => {
    const res = await api("/api/missing/create", { method: "POST", body: { items: items.map(payload) } });
    const ok = res.results.filter((r) => r.ok), bad = res.results.filter((r) => !r.ok);
    for (const r of ok) state.selected.delete(keyOf(r));
    const described = ok.filter((r) => r.result.includes("description")).length;
    toast(`Created ${ok.length}` + (described ? ` (${described} with Danbooru descriptions)` : "") +
      (bad.length ? `; ${bad.length} failed: ${bad[0].result}` : ""), bad.length > 0);
  });
}

async function hide(items) {
  await run(items, async () => {
    const res = await api("/api/missing/hide", { method: "POST", body: { items: items.map(payload) } });
    for (const it of items) state.selected.delete(keyOf(it));
    toast(`Added ${res.hidden} to Never suggest`);
  });
}

async function unhide(it) {
  await run([it], async () => {
    await api("/api/missing/unhide", { method: "POST", body: { items: [payload(it)] } });
    toast(`Removed ${it.booru} from Never suggest`);
  });
}

function startAlias(it) {
  state.aliasing = keyOf(it);
  render();
  document.querySelector(".alias-form input")?.focus();
}

// Pick an existing tag/performer by typing; the datalist holds the search results.
function aliasForm(it) {
  let matches = [];
  let timer;
  const input = el("input", { list: "alias-options", placeholder: `Existing ${it.kind === "performer" ? "performer" : "tag"}…` });
  const go = el("button", { type: "button", class: "primary small-btn", disabled: true }, "Alias");
  const pick = () => matches.find((m) => m.name.toLowerCase() === input.value.trim().toLowerCase());
  input.addEventListener("input", () => {
    go.disabled = !pick();
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = input.value.trim();
      if (!q) return;
      const path = it.kind === "performer" ? "/api/performers/search" : "/api/tags/search";
      matches = await api(`${path}?` + new URLSearchParams({ q, limit: 20 })).catch(() => []);
      $("alias-options").replaceChildren(...matches.map((m) => el("option", { value: m.name })));
      go.disabled = !pick();
    }, 200);
  });
  const submit = async () => {
    const target = pick();
    if (!target) return;
    state.aliasing = null;
    await run([it], async () => {
      const res = await api("/api/missing/alias", { method: "POST", body: { items: [payload(it)], target_id: target.id } });
      state.selected.delete(keyOf(it));
      toast(`"${it.kind === "performer" ? it.booru : it.name}" is now an alias of ${res.results[0].existing.name}`);
    });
  };
  go.addEventListener("click", submit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") submit();
    if (e.key === "Escape") { state.aliasing = null; render(); }
  });
  return el("div", { class: "row alias-form" }, input, go,
    el("button", { type: "button", class: "small-btn", onclick: () => { state.aliasing = null; render(); } }, "Cancel"));
}

// ---------------------------------------------------------------- init
async function init() {
  await loadScopes();
  $("scope").onchange = () => {
    history.replaceState(null, "", scopeJob() ? `?job=${scopeJob()}` : location.pathname);
    state.selected.clear();
    load();
  };
  for (const id of ["show", "kind"]) $(id).onchange = render;
  $("filter").oninput = render;
  $("check-all").onchange = (e) => {
    for (const it of visible().filter((x) => x.state === "missing")) {
      e.target.checked ? state.selected.add(keyOf(it)) : state.selected.delete(keyOf(it));
    }
    render();
  };
  $("bulk-create").onclick = () => create(selectedItems());
  $("bulk-hide").onclick = () => {
    const items = selectedItems();
    if (confirm(`Add ${items.length} to Never suggest? They will stop being suggested anywhere.`)) hide(items);
  };
  await load();
}

init().catch((e) => toast(e.message, true));
