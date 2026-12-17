"use strict";

const $ = (id) => document.getElementById(id);
// items: the entries on this page (filtered and paged by the server); meta: totals and paging.
// selected: key -> entry, kept across pages so bulk actions can cover several pages.
// working: what an action in progress is doing ("Creating 5 of 40…"); the page is locked meanwhile.
const state = { items: [], meta: null, page: 1, selected: new Map(), aliasing: null, busy: new Set(), working: null };
const LOCKED_WHILE_WORKING = ["scope", "show", "kind", "filter", "per-page", "check-all"]; // and the pagers
const KIND_LABELS = { tag: "tag", series: "series", performer: "performer" };
const CREATE_CHUNK = 5; // entries per create request (progress is shown between requests)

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
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : Math.max(3500, msg.length * 60));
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
    el("option", { value: "" }, "all jobs"), // count filled in by load(): this page includes dry runs
    ...data.jobs.map((j) => el("option", { value: String(j.id) }, `job #${j.id} (${fmt(j.waiting)} images)`)));
  if ([...$("scope").options].some((o) => o.value === wanted)) $("scope").value = wanted;
}

let loadToken = 0;
// inPlace (after an action on this page): keep the rows and the scroll position while reloading, so a
// handled entry just drops out and the ones below move up, instead of the list jumping to the top.
async function load({ inPlace = false } = {}) {
  const token = ++loadToken;
  if (!inPlace) {
    $("rows").replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "muted" }, el("span", { class: "spinner" }), " Loading…")));
  }
  const params = { show: $("show").value, kind: $("kind").value, q: $("filter").value.trim(),
                   page: state.page, per_page: $("per-page").value };
  if (scopeJob()) params.job = scopeJob();
  let data;
  try {
    data = await api("/api/missing?" + new URLSearchParams(params));
  } catch (e) {
    $("rows").replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "err-text" }, e.message)));
    return;
  }
  if (token !== loadToken) return; // a newer request (typing in the filter) replaced this one
  state.items = data.items;
  state.meta = data;
  state.page = data.page; // the server keeps the page in range
  if (!scopeJob()) $("scope").options[0].textContent = `all jobs (${fmt(data.waiting)} images)`;
  for (const it of state.items) if (it.state !== "missing") state.selected.delete(keyOf(it));
  const scroller = document.querySelector(".missing-main");
  const top = scroller.scrollTop;
  render();
  if (inPlace) scroller.scrollTop = top;
}

function goToPage(n) {
  const pages = state.meta?.pages || 1;
  const page = Math.min(pages, Math.max(1, Number.isFinite(n) ? Math.floor(n) : state.page));
  for (const p of pagers) p.input.value = page;
  if (page === state.page) return;
  state.page = page;
  load();
}

// The same pager above the list (in the sticky header) and below it.
function makePager(box) {
  const button = (text, title, go) => el("button", { type: "button", title, onclick: () => goToPage(go()) }, text);
  const p = {
    box,
    first: button("«", "First page", () => 1),
    prev: button("‹", "Previous page", () => state.page - 1),
    input: el("input", { type: "number", class: "page-input", min: 1, step: 1, inputmode: "numeric",
                         title: "Type a page number and press Enter" }),
    total: el("span", { class: "muted" }),
    next: button("›", "Next page", () => state.page + 1),
    last: button("»", "Last page", () => state.meta?.pages || 1),
    range: el("span", { class: "muted small" }),
  };
  p.input.onchange = () => goToPage(parseInt(p.input.value, 10));
  box.replaceChildren(p.first, p.prev, el("span", { class: "page-jump" }, p.input, p.total), p.next, p.last, p.range);
  return p;
}
const pagers = [makePager($("pager-top")), makePager($("pager-bottom"))];

// The sticky column headings sit under the sticky header, whose height changes (pager shown or not,
// wrapping on narrow windows).
new ResizeObserver(([e]) => {
  document.querySelector(".missing-main").style.setProperty("--head-h", `${e.borderBoxSize[0].blockSize}px`);
}).observe(document.querySelector(".missing-head"));

function renderPager() {
  const { page, pages, matching, per_page: per } = state.meta;
  const from = matching ? (page - 1) * per + 1 : 0;
  for (const p of pagers) {
    p.input.max = pages;
    p.input.disabled = false;
    if (document.activeElement !== p.input) p.input.value = page;
    p.input.style.width = `${String(pages).length + 3}ch`;
    p.total.textContent = `/ ${fmt(pages)}`;
    p.first.disabled = p.prev.disabled = page <= 1;
    p.last.disabled = p.next.disabled = page >= pages;
    p.range.textContent = `${fmt(from)}–${fmt(Math.min(matching, page * per))} of ${fmt(matching)}`;
    p.box.hidden = matching <= per && page === 1;
  }
}

// ---------------------------------------------------------------- rendering
function render() {
  preview.hide(); // the thumbnail under the mouse is about to be replaced
  const rows = state.items;
  const m = state.meta;
  $("summary").textContent = `${fmt(m.waiting)} images waiting · ${fmt(m.missing)} still missing, ${fmt(m.handled)} handled`;
  $("rows").replaceChildren(...rows.map((it) => row(it, m.peak)));
  renderPager();
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = m.total
    ? "Nothing matches these filters."
    : "Nothing is missing: no image waiting for review needs a tag or performer that isn't in Stash.";
  const selectable = rows.filter((it) => it.state === "missing");
  $("check-all").checked = selectable.length > 0 && selectable.every((it) => state.selected.has(keyOf(it)));
  updateBulk();
}

function updateBulk() {
  const n = selectedItems().length;
  if (state.working) {
    setWorking();
  } else {
    $("sel-count").replaceChildren(n ? `${fmt(n)} selected` : "");
    $("sel-count").hidden = !n;
    $("sel-count").classList.remove("working");
  }
  $("clear-sel").hidden = !n || !!state.working;
  $("bulk-create").disabled = $("bulk-hide").disabled = !n || !!state.working || !!state.all?.running;
  // "Create all missing": everything still missing under the scope, kind and name filter.
  const all = state.meta?.missing_matching || 0;
  $("create-all").disabled = !all || !!state.working || !!state.all?.running;
  $("create-all").textContent = all ? `Create all ${fmt(all)} missing` : "Create all missing";
  // While working, nothing else can be changed; afterwards load() re-renders the pager as it should be.
  if (state.working) {
    for (const id of LOCKED_WHILE_WORKING) $(id).disabled = true;
    for (const p of pagers) for (const c of [p.first, p.prev, p.input, p.next, p.last]) c.disabled = true;
  }
  else for (const id of ["scope", "show", "kind", "filter", "per-page", "check-all"]) $(id).disabled = false;
  document.body.setAttribute("aria-busy", state.working ? "true" : "false");
}

// Spinner and progress text where the selection count is shown.
function setWorking(text) {
  if (text !== undefined) state.working = text;
  $("sel-count").replaceChildren(el("span", { class: "spinner" }), " ", state.working);
  $("sel-count").hidden = false;
  $("sel-count").classList.add("working");
}

function selectedItems() {
  return [...state.selected.values()];
}

function statusCell(it) {
  if (it.state === "hidden") return el("span", { class: "tagkind" }, "hidden");
  if (it.state === "exists") return el("span", { class: "tagkind on", title: "Now matches this Stash " + (it.kind === "performer" ? "performer" : "tag") }, "in Stash: " + it.existing.name);
  return el("span", { class: "tagkind new" }, "missing");
}

function row(it, peak) {
  const k = keyOf(it);
  const busy = state.busy.has(k);
  const locked = busy || !!state.working;
  const job = scopeJob();
  const open = (id) => `/tagging?mode=review${job ? `&job=${job}` : ""}&image=${id}`;
  const actions = [];
  if (it.state === "missing") {
    actions.push(
      el("button", { type: "button", class: "primary small-btn", disabled: locked, onclick: () => create([it]) }, "Create"),
      el("button", { type: "button", class: "small-btn", disabled: locked, onclick: () => startAlias(it) }, "Alias…"),
      el("button", { type: "button", class: "small-btn", disabled: locked, onclick: () => hide([it]) }, "Hide"));
  } else if (it.state === "hidden") {
    actions.push(el("button", { type: "button", class: "small-btn", disabled: locked, onclick: () => unhide(it) }, "Unhide"));
  }
  if (busy) actions.unshift(el("span", { class: "spinner", title: "Working…" }));
  const tr = el("tr", { class: it.state !== "missing" ? "handled" : "" },
    el("td", {}, it.state === "missing" ? el("input", {
      type: "checkbox", checked: state.selected.has(k), disabled: !!state.working,
      onchange: (e) => { e.target.checked ? state.selected.set(k, it) : state.selected.delete(k); render(); },
    }) : null),
    el("td", {}, el("div", { class: "mname" }, it.name),
      el("a", { class: "muted small", href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(it.booru)}`,
        target: "_blank", rel: "noopener", title: "Danbooru wiki" }, it.booru + " ↗")),
    el("td", {}, el("span", { class: `tagkind ${it.kind === "performer" ? "performer" : it.kind === "series" ? "series" : ""}` }, KIND_LABELS[it.kind])),
    el("td", { class: "num" }, el("div", { class: "mcount" }, fmt(it.images)),
      el("div", { class: "bl-bar" }, el("span", { style: `width:${(it.images / peak) * 100}%` }))),
    el("td", {}, el("div", { class: "samples" }, it.sample_ids.map((id) =>
      el("a", { href: open(id), target: "_blank", rel: "noopener", title: `Image ${id}: open in the review queue (new tab)`,
        onpointerenter: (e) => { if (e.pointerType === "mouse") preview.show(e.currentTarget, id); },
        onpointerleave: () => preview.hide() },
        el("img", { src: `/api/image/${id}/file?kind=thumbnail`, loading: "lazy", alt: "" }))))),
    el("td", {}, statusCell(it)),
    el("td", {}, state.aliasing === k ? aliasForm(it) : el("div", { class: "row" }, actions)));
  return tr;
}

// ---------------------------------------------------------------- example previews
// Hovering an example shows it larger, after a short pause (so moving across to the buttons doesn't
// flash previews). The full file is loaded; if it isn't an image (a clip), it plays muted instead.
const preview = (() => {
  const box = el("div", { class: "sample-preview", hidden: true });
  document.body.append(box);
  let timer = null, shown = null;
  const SIZE = 420, GAP = 12;

  function place(anchor) {
    const r = anchor.getBoundingClientRect();
    const w = Math.min(SIZE, window.innerWidth - 2 * GAP), h = Math.min(SIZE, window.innerHeight - 2 * GAP);
    // Beside the thumbnail (left of it, as the examples sit right of the middle), else right of it.
    let left = r.left - GAP - w;
    if (left < GAP) left = Math.min(r.right + GAP, window.innerWidth - GAP - w);
    const top = Math.max(GAP, Math.min(r.top + r.height / 2 - h / 2, window.innerHeight - GAP - h));
    Object.assign(box.style, { left: `${left}px`, top: `${top}px`, width: `${w}px`, height: `${h}px` });
  }

  function show(anchor, id) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!anchor.isConnected) return; // the list was redrawn meanwhile
      shown = id;
      const src = `/api/image/${id}/file`;
      const img = el("img", { src, alt: "" });
      img.onerror = () => { // a clip: play it instead
        if (shown !== id) return;
        const video = el("video", { src, loop: true, playsinline: true });
        video.muted = true; // the property, so the browser lets it play by itself
        img.replaceWith(video);
        video.play().catch(() => {});
      };
      box.replaceChildren(el("div", { class: "spinner" }), img);
      img.onload = () => box.querySelector(".spinner")?.remove();
      place(anchor);
      box.hidden = false;
    }, 250);
  }

  function hide() {
    clearTimeout(timer);
    shown = null;
    box.hidden = true;
    box.replaceChildren(); // stops a playing clip
  }

  window.addEventListener("scroll", hide, true);
  return { show, hide };
})();

// ---------------------------------------------------------------- actions
async function run(items, fn, working) {
  if (state.working) return; // one action at a time
  const before = state.meta?.missing ?? 0;
  for (const it of items) state.busy.add(keyOf(it));
  state.working = working;
  render();
  try {
    await fn();
  } catch (e) {
    toast(e.message, true);
  } finally {
    for (const it of items) state.busy.delete(keyOf(it));
    state.working = null;
    await load({ inPlace: true });
  }
  // The last open entry was just handled: offer to re-check the images they held up.
  if (before > 0 && state.meta?.missing === 0 && state.meta.waiting > 0) await offerRecheck();
}

async function offerRecheck() {
  const job = scopeJob();
  const where = job ? `in job #${job}` : "in every job";
  if (!confirm(`All missing tags are handled. Re-check the ${fmt(state.meta.waiting)} images waiting for review ${where}, so the ones that now pass get tagged?\n\n` +
    "Images that now pass are written to Stash by their job (Undo job removes them too; dry runs write nothing). " +
    "The others stay queued with up-to-date reasons. Running jobs are left out.")) return;
  try {
    const res = await api("/api/review/recheck", { method: "POST",
      body: job ? { job: parseInt(job, 10) } : { include_dry_runs: true } }); // this page counts dry runs too
    const jobs = res.started.length;
    const left = res.skipped.map((s) => `job #${s.id} ${s.reason}`).join("; ");
    toast((jobs ? `Re-checking ${fmt(res.images)} images in ${jobs} job${jobs === 1 ? "" : "s"}: progress is on the Batch page.`
      : "Nothing to re-check.") + (left ? ` Left out: ${left}.` : ""), !jobs && !!left);
  } catch (e) {
    toast(e.message, true);
  }
}

async function create(items) {
  const kinds = new Set(items.map((it) => it.kind));
  if (items.length > 1 && !confirm(`Create ${items.length} ${kinds.size === 1 ? [...kinds][0] + (items.length > 1 ? "s" : "") : "tags/performers"} in Stash?`)) return;
  const label = (done) => items.length > 1 ? `Creating ${fmt(done)} of ${fmt(items.length)}…` : `Creating ${items[0].name}…`;
  await run(items, async () => {
    // A few at a time, to show progress: each new tag also fetches its Danbooru description
    // (spaced a second apart), so a long selection can take a while.
    const results = [];
    try {
      for (let i = 0; i < items.length; i += CREATE_CHUNK) {
        setWorking(label(i));
        const res = await api("/api/missing/create", { method: "POST", body: { items: items.slice(i, i + CREATE_CHUNK).map(payload) } });
        results.push(...res.results);
      }
    } finally {
      for (const r of results) if (r.ok) state.selected.delete(keyOf(r));
    }
    const ok = results.filter((r) => r.ok), bad = results.filter((r) => !r.ok);
    const described = ok.filter((r) => r.result.includes("description")).length;
    toast(`Created ${ok.length}` + (described ? ` (${described} with Danbooru descriptions)` : "") +
      (bad.length ? `; ${bad.length} failed: ${bad[0].result}` : ""), bad.length > 0);
  }, label(0));
}

// ---------------------------------------------------------------- create all (a job on the server)
// It goes on if the page is closed; the page shows its progress while it runs.
async function createAll() {
  const n = state.meta.missing_matching;
  const kind = $("kind").value, q = $("filter").value.trim();
  const what = [kind ? `${kind === "series" ? "series" : kind + "s"} only` : null, q ? `matching “${q}”` : null].filter(Boolean).join(", ");
  if (!confirm(`Create all ${fmt(n)} missing ${what ? `(${what}) ` : ""}in Stash?\n\n` +
    "Tags get their Danbooru description, as with Create. It runs in the background (one at a time, so a long " +
    "list takes a while) and goes on if you leave this page; Stop ends it after the one being created.")) return;
  try {
    state.all = await api("/api/missing/create-all", { method: "POST",
      body: { job: scopeJob() ? parseInt(scopeJob(), 10) : null, kind, q } });
  } catch (e) { toast(e.message, true); return; }
  state.selected.clear();
  watchAll();
}

let allTimer;
async function watchAll() {
  clearTimeout(allTimer);
  let s;
  try { s = await api("/api/missing/create-all"); } catch { allTimer = setTimeout(watchAll, 3000); return; }
  const was = state.all?.running;
  state.all = s;
  $("all-progress").hidden = !s.running;
  $("all-stop").hidden = !s.running;
  if (s.running) {
    $("all-progress").replaceChildren(el("span", { class: "spinner" }), ` Creating ${fmt(s.done)} of ${fmt(s.total)}` +
      (s.stopping ? " · stopping…" : s.last ? ` · ${s.last}` : ""));
    updateBulk();
    if (s.done && s.done % 10 === 0) load({ inPlace: true }); // (the list catches up now and then)
    allTimer = setTimeout(watchAll, 1000);
    return;
  }
  updateBulk();
  if (!was) return; // (nothing was running when the page opened)
  const before = state.meta?.missing ?? 0;
  toast(`Created ${fmt(s.created)}` + (s.done < s.total ? ` (stopped at ${fmt(s.done)} of ${fmt(s.total)})` : "") +
    (s.failed ? `; ${fmt(s.failed)} failed: ${s.error}` : ""), s.failed > 0);
  await load({ inPlace: true });
  if (before > 0 && state.meta?.missing === 0 && state.meta.waiting > 0) await offerRecheck();
}

async function hide(items) {
  await run(items, async () => {
    const res = await api("/api/missing/hide", { method: "POST", body: { items: items.map(payload) } });
    for (const it of items) state.selected.delete(keyOf(it));
    toast(`Added ${res.hidden} to Never suggest`);
  }, items.length > 1 ? `Hiding ${fmt(items.length)} entries…` : `Hiding ${items[0].name}…`);
}

async function unhide(it) {
  await run([it], async () => {
    await api("/api/missing/unhide", { method: "POST", body: { items: [payload(it)] } });
    toast(`Removed ${it.booru} from Never suggest`);
  }, `Unhiding ${it.name}…`);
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
    }, `Adding ${it.name} as an alias of ${target.name}…`);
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
  const restart = () => { state.page = 1; load(); };
  $("scope").onchange = () => {
    history.replaceState(null, "", scopeJob() ? `?job=${scopeJob()}` : location.pathname);
    state.selected.clear();
    restart();
  };
  for (const id of ["show", "kind", "per-page"]) $(id).onchange = restart;
  let typing;
  $("filter").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 300); };
  $("check-all").onchange = (e) => { // this page only; the selection is kept when changing pages
    for (const it of state.items.filter((x) => x.state === "missing")) {
      e.target.checked ? state.selected.set(keyOf(it), it) : state.selected.delete(keyOf(it));
    }
    render();
  };
  $("clear-sel").onclick = () => { state.selected.clear(); render(); };
  $("bulk-create").onclick = () => create(selectedItems());
  $("create-all").onclick = createAll;
  $("all-stop").onclick = async () => { state.all = await api("/api/missing/create-all/stop", { method: "POST" }).catch(() => state.all); watchAll(); };
  $("bulk-hide").onclick = () => {
    const items = selectedItems();
    if (confirm(`Add ${items.length} to Never suggest? They will stop being suggested anywhere.`)) hide(items);
  };
  await load();
  // A "create all" started earlier (or elsewhere) and still going: show it.
  state.all = await api("/api/missing/create-all").catch(() => null);
  if (state.all?.running) watchAll(); // (its summary shows when it ends)
}

init().catch((e) => toast(e.message, true));
