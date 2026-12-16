"use strict";

const $ = (id) => document.getElementById(id);
// groups: parent suggestions from the server; current: the parent key being edited.
// ticks: key -> Set of child ids ticked (to put under it); names: key -> edited name of a new parent;
// above: key -> {id, name} of the user's tag to put the parent itself under.
const state = { groups: [], current: null, ticks: new Map(), names: new Map(), above: new Map(), saving: false,
  source: "implications" };
// The tag groups source (taggroups.js) supplies its own endpoints, list text and editor.
const sources = {
  implications: {
    base: "/api/hierarchy",
    fetching: ["Asking Danbooru about your tags…", "Which tags imply which (cat ears → animal ears), and which were renamed. "],
    refreshConfirm: "Ask Danbooru about every tag again? It takes a minute or two. If it can't finish, the saved answers are still used.",
    empty: "Danbooru suggests no parents for your tags.",
    summary: (todo, tags) => `${plural(todo, "parent")} to review, placing ${plural(tags, "tag")}`,
    meta: (g) => `${plural(g.todo, "tag")} to place · ${plural(g.score, "image")}`,
    isNew: (g) => !g.id,
    matches: (g, q) => g.children.some((c) => c.name.toLowerCase().includes(q)),
    editor: () => renderImplicationEditor(),
    apply: () => applyImplication(),
  },
};
const src = () => sources[state.source];
const POLL_MS = 1500;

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
  for (const c of children.flat(Infinity)) if (c != null && c !== false) e.append(c);
  return e;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : Math.max(3000, msg.length * 60));
}

const fmt = (n) => (n ?? 0).toLocaleString();
const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? "" : "s"}`;
const byKey = (key) => state.groups.find((g) => g.key === key);
const wikiLink = (key) => el("a", { href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(key)}`,
  target: "_blank", rel: "noopener" }, key + " ↗");

// The children ticked for a group: at first every one not already under it and not unticked before.
function ticks(g) {
  if (!state.ticks.has(g.key)) {
    state.ticks.set(g.key, new Set(g.children.filter((c) => !c.linked && !c.unticked).map((c) => c.id)));
  }
  return state.ticks.get(g.key);
}

function visible() {
  const show = $("show").value;
  const q = $("filter").value.trim().toLowerCase();
  return state.groups.filter((g) => {
    const s = g.skipped ? "skipped" : g.done ? "done" : "todo";
    if (show !== "all" && show !== s) return false;
    return !q || g.name.toLowerCase().includes(q) || src().matches(g, q);
  });
}

// ---------------------------------------------------------------- loading
// Danbooru's answers are fetched once (in the background, with progress); then the list is built.
async function waitForDanbooru(force = false) {
  const source = state.source;
  let st;
  try {
    st = await api(src().base + (force ? "/refresh" : "/status"), force ? { method: "POST" } : {});
  } catch (e) {
    showMessage(el("p", { class: "err-text" }, e.message));
    return;
  }
  if (st.ready && !st.running) {
    $("refresh").disabled = false;
    if (source !== state.source) return; // switched while waiting
    await loadGroups();
    return;
  }
  $("refresh").disabled = true;
  if (st.running) {
    const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
    showMessage(
      el("h2", {}, src().fetching[0]),
      el("p", { class: "muted" }, src().fetching[1], "This is done once: ",
        "the answers are saved, so next time the page opens straight away."),
      el("div", { class: "bl-bar hi-progress" }, el("span", { style: `width:${pct}%` })),
      el("p", { class: "muted small" }, st.total ? `${fmt(st.done)} of about ${fmt(st.total)} requests (one a second)` : "Starting…"));
    setTimeout(() => { if (source === state.source) waitForDanbooru(); }, POLL_MS);
    return;
  }
  // Stopped with something still missing: Danbooru refused or couldn't be reached.
  $("refresh").disabled = false;
  showMessage(
    el("h2", {}, "Not everything could be fetched from Danbooru"),
    el("p", { class: st.error ? "err-text" : "muted" }, st.error || "Some answers are still missing."),
    el("div", { class: "row" },
      el("button", { type: "button", onclick: () => waitForDanbooru() }, "Try again"),
      el("button", { type: "button", onclick: loadGroups }, "Show what's fetched so far")));
}

function showMessage(...children) {
  $("list").replaceChildren();
  $("summary").textContent = "";
  $("hi-editor").replaceChildren(el("div", { class: "hi-message" }, children));
}

async function loadGroups(keep) {
  const source = state.source;
  let data;
  try {
    data = await api(src().base);
    if (source !== state.source) return;
  } catch (e) {
    showMessage(el("p", { class: "err-text" }, e.message));
    return;
  }
  state.groups = data.groups;
  renderList();
  const items = visible();
  select((keep && items.find((g) => g.key === keep)) || items.find((g) => !g.done && !g.skipped) || items[0] || null);
}

// ---------------------------------------------------------------- list
function renderSummary() {
  const todo = state.groups.filter((g) => !g.done && !g.skipped);
  const tags = todo.reduce((n, g) => n + g.todo, 0);
  $("summary").textContent = src().summary(todo.length, tags);
}

function listItem(g) {
  return el("li", {
    "data-key": g.key,
    class: [g.key === state.current && "active", g.done && !g.skipped && "done", g.skipped && "skipped"].filter(Boolean).join(" "),
    onclick: () => select(g),
  },
  el("div", { class: "dl-name" }, g.done && !g.skipped ? "✓ " : "", g.name, " ", src().isNew(g) ? el("span", { class: "tagkind new" }, "new") : null),
  el("div", { class: "dl-meta muted small" }, g.skipped ? "skipped" : g.done ? "done" : src().meta(g)));
}

function renderList() {
  const items = visible();
  $("list").replaceChildren(...(items.length ? items.map(listItem)
    : [el("li", { class: "muted" }, $("filter").value.trim() ? "Nothing matches." : "Nothing here.")]));
  renderSummary();
}

function neighbour(g, step, todoOnly) {
  const items = visible();
  let i = items.findIndex((x) => x.key === g?.key);
  for (;;) {
    i += step;
    if (i < 0 || i >= items.length) return null;
    if (!todoOnly || (!items[i].done && !items[i].skipped)) return items[i];
  }
}

function select(g) {
  state.current = g?.key ?? null;
  for (const li of $("list").querySelectorAll("li.active")) li.classList.remove("active");
  if (g) {
    const li = $("list").querySelector(`li[data-key="${CSS.escape(g.key)}"]`);
    li?.classList.add("active");
    li?.scrollIntoView({ block: "nearest" });
  }
  renderEditor();
}

// ---------------------------------------------------------------- editor
function childRow(g, c) {
  const t = ticks(g);
  const note = [];
  if (c.also_under.length) note.push(el("span", { class: "muted small" }, "also under: " + c.also_under.join(", ")));
  if (c.linked) {
    return el("li", { class: "hi-child linked" }, el("span", { class: "hi-check" }, "✓"),
      el("span", { class: "hi-name" }, c.name), el("span", { class: "muted small" }, "already under it"), note);
  }
  const box = el("input", { type: "checkbox", checked: t.has(c.id), disabled: state.saving,
    onchange: (e) => { e.target.checked ? t.add(c.id) : t.delete(c.id); renderFooter(g); } });
  return el("li", { class: "hi-child" }, el("label", {}, box, el("span", { class: "hi-name" }, c.name),
    el("span", { class: "muted small" }, plural(c.images, "image"))), note);
}

function aboveSection(g) {
  const lines = [];
  if (g.id) lines.push(el("p", {}, g.parents.length ? `In Stash it's under ${g.parents.join(", ")}.` : "In Stash it has no parent yet."));
  if (g.danbooru_parents.length) {
    lines.push(el("p", {}, "Danbooru puts it under ",
      g.danbooru_parents.map((p, i) => [i ? ", " : "", el("b", {}, p.name), p.id ? "" : " (not in Stash)"]),
      g.id ? ": that's its own suggestion in this list." : ": once it's created, that's suggested too."));
  }
  const chosen = state.above.get(g.key);
  let matches = [];
  let timer;
  const input = el("input", { list: "tag-options", placeholder: "One of your tags…", disabled: state.saving });
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = input.value.trim();
      if (!q) return;
      matches = await api("/api/tags/search?" + new URLSearchParams({ q, limit: 20 })).catch(() => []);
      $("tag-options").replaceChildren(...matches.filter((m) => m.id !== g.id).map((m) => el("option", { value: m.name })));
      const hit = matches.find((m) => m.name.toLowerCase() === q.toLowerCase() && m.id !== g.id);
      if (hit) { state.above.set(g.key, hit); renderEditor(); }
    }, 200);
  });
  lines.push(el("div", { class: "row hi-above" }, el("span", {}, "Also put it under:"),
    chosen ? [el("span", { class: "chip" }, chosen.name,
      el("button", { type: "button", class: "chip-x", title: "Remove", onclick: () => { state.above.delete(g.key); renderEditor(); } }, "×"))]
      : input,
    el("span", { class: "muted small" }, "(optional: to place it in your own structure)")));
  return el("section", { class: "de-block" }, el("h3", {}, "Where it sits"), lines);
}

function pending(g) {
  const t = ticks(g);
  const open = g.children.filter((c) => !c.linked);
  return {
    child_ids: open.filter((c) => t.has(c.id)).map((c) => c.id),
    unticked_ids: open.filter((c) => !t.has(c.id)).map((c) => c.id),
    above: state.above.get(g.key) || null,
  };
}

function footer(g) {
  const p = pending(g);
  const untickChanged = p.unticked_ids.some((id) => !g.children.find((c) => c.id === id).unticked);
  const label = p.child_ids.length || p.above ? `Apply (${fmt(p.child_ids.length + (p.above ? 1 : 0))})` : untickChanged ? "Save" : "Next";
  return el("div", { class: "de-footer", id: "hi-footer" },
    g.skipped
      ? el("button", { type: "button", disabled: state.saving, onclick: () => setSkip(g, false) }, "Unskip")
      : el("button", { type: "button", disabled: state.saving, title: "Leave this parent out and hide it (S)", onclick: () => setSkip(g, true) }, "Skip"),
    el("span", { class: "muted small" }, "Enter applies · S skips · ↑↓ move"),
    el("div", { class: "spacer" }),
    state.saving ? el("span", { class: "spinner" }) : null,
    el("button", { type: "button", class: "primary", disabled: state.saving, onclick: applyAndNext }, label));
}

function renderFooter(g) {
  $("hi-footer")?.replaceWith(footer(g));
}

function renderEditor() {
  const g = byKey(state.current);
  if (!g) {
    $("hi-editor").replaceChildren(el("div", { class: "de-empty muted" }, state.groups.length
      ? "Nothing left to review in this list." : src().empty));
    return;
  }
  src().editor(g);
}

function renderImplicationEditor() {
  const g = byKey(state.current);
  const ed = $("hi-editor");
  const head = el("div", { class: "de-head" },
    el("h2", {}, g.id ? g.name : (state.names.get(g.key) ?? g.name), " ", g.id ? null : el("span", { class: "tagkind new" }, "new")),
    el("div", { class: "muted small" }, g.id ? `In Stash · ${plural(g.images, "image")} · ` : "Not in Stash yet: created when you apply · ",
      "Danbooru: ", wikiLink(g.key)));
  const body = [];
  if (!g.id) {
    const input = el("input", { type: "text", value: state.names.get(g.key) ?? g.name, disabled: state.saving });
    input.addEventListener("input", () => { state.names.set(g.key, input.value); head.querySelector("h2").firstChild.textContent = input.value || g.name; });
    body.push(el("section", { class: "de-block" }, el("h3", {}, "Name"),
      el("div", { class: "row" }, input, el("span", { class: "muted small" }, "With its Danbooru description, if it has one."))));
  }
  const open = g.children.filter((c) => !c.linked);
  const t = ticks(g);
  body.push(el("section", { class: "de-block" },
    el("h3", {}, "Put these under it"),
    open.length > 1 ? el("div", { class: "row small hi-all" },
      el("button", { type: "button", class: "link", disabled: state.saving, onclick: () => { open.forEach((c) => t.add(c.id)); renderEditor(); } }, "all"),
      el("button", { type: "button", class: "link", disabled: state.saving, onclick: () => { t.clear(); renderEditor(); } }, "none")) : null,
    el("ul", { class: "hi-children" }, g.children.map((c) => childRow(g, c))),
    el("p", { class: "muted small" }, "Danbooru says each of these implies ", el("b", {}, g.key),
      ". Their other parents are kept: Stash tags can have several.")));
  body.push(aboveSection(g));
  ed.replaceChildren(head, el("div", { class: "de-body" }, body), footer(g));
}

// ---------------------------------------------------------------- actions
function applyAndNext() {
  return src().apply();
}

async function applyImplication() {
  const g = byKey(state.current);
  if (!g || state.saving) return;
  const p = pending(g);
  const untickChanged = p.unticked_ids.some((id) => !g.children.find((c) => c.id === id).unticked);
  const next = neighbour(g, 1, true);
  if (!p.child_ids.length && !p.above && !untickChanged) {
    if (next) select(next);
    return;
  }
  state.saving = true;
  renderEditor();
  try {
    const res = await api("/api/hierarchy/apply", { method: "POST", body: {
      key: g.key, parent_id: g.id, new_name: state.names.get(g.key) ?? g.name,
      child_ids: p.child_ids, unticked_ids: p.unticked_ids, also_parent_id: p.above?.id ?? null } });
    const bits = [];
    if (res.created) bits.push("created it");
    if (res.added) bits.push(`put ${plural(res.added, "tag")} under it`);
    if (res.placed_under) bits.push(`put it under ${res.placed_under}`);
    const skipped = res.left_out.length ? ` (${res.left_out.map((x) => `${x.name || x.id} ${x.reason}`).join("; ")})` : "";
    toast(`${res.parent ? res.parent.name : g.name}: ${bits.join(", ") || "saved"}${skipped}`, res.left_out.length > 0);
    state.ticks.delete(g.key);
    state.names.delete(g.key);
    state.above.delete(g.key);
  } catch (e) {
    toast(e.message, true);
    state.saving = false;
    renderEditor();
    return;
  }
  state.saving = false;
  await loadGroups(next?.key);
}

async function setSkip(g, skipped) {
  const next = skipped ? neighbour(g, 1, true) : null;
  try {
    await api("/api/hierarchy/skip", { method: "POST", body: { key: g.key, skipped } });
  } catch (e) {
    toast(e.message, true);
    return;
  }
  g.skipped = skipped;
  renderList();
  select(skipped ? next : g);
}

// ---------------------------------------------------------------- keys and init
function onKey(e) {
  if (e.altKey || e.ctrlKey || e.metaKey) return;
  const tag = e.target.tagName;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") {
    if (e.key === "Escape") e.target.blur();
    return;
  }
  const g = byKey(state.current);
  if (!g) return;
  if (e.key === "Enter" && tag !== "BUTTON" && tag !== "A") { e.preventDefault(); applyAndNext(); }
  else if (e.key === "s" || e.key === "S") { e.preventDefault(); setSkip(g, !g.skipped); }
  else if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); const n = neighbour(g, 1, false); if (n) select(n); }
  else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); const n = neighbour(g, -1, false); if (n) select(n); }
}

function init() {
  const relist = () => {
    renderList();
    const cur = byKey(state.current);
    if (!cur || !visible().includes(cur)) select(visible()[0] || null);
  };
  $("show").onchange = relist;
  let typing;
  $("filter").oninput = () => { clearTimeout(typing); typing = setTimeout(relist, 150); };
  $("refresh").onclick = () => {
    if (confirm(src().refreshConfirm)) waitForDanbooru(true);
  };
  for (const b of $("source").querySelectorAll("button")) b.onclick = () => setSource(b.dataset.source);
  document.addEventListener("keydown", onKey);
  const want = new URLSearchParams(location.search).get("source") || localStorage.getItem("hierarchy-source");
  setSource(sources[want] ? want : "implications");
}

// Switches between suggestions from implications and from tag groups (kept in the URL).
function setSource(source) {
  state.source = source;
  localStorage.setItem("hierarchy-source", source);
  const url = new URL(location.href);
  if (source === "implications") url.searchParams.delete("source"); else url.searchParams.set("source", source);
  history.replaceState(null, "", url);
  for (const b of $("source").querySelectorAll("button")) b.classList.toggle("on", b.dataset.source === source);
  state.groups = [];
  state.current = null;
  $("filter").placeholder = source === "groups" ? "Filter by group or tag name…" : "Filter by tag name…";
  showMessage(el("p", { class: "muted" }, "Loading…"));
  waitForDanbooru();
}

// Started by taggroups.js once it has added its source (it loads after this script).
