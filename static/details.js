"use strict";

const $ = (id) => document.getElementById(id);
// items: every entry in the list (from the server, filtered here); current: the id being edited.
// cache: id -> what's been loaded for it (entry, suggestion, image choices); drafts: id -> {text, pick}.
const state = { items: [], current: null, cache: new Map(), drafts: new Map(), saving: false, stash: "",
                autofill: null };
// Image choices: "confidence" (the model's surest, only images it has checked) or "random"
// (images with it in Stash, shuffled). The choice is remembered between visits.
state.imageMode = localStorage.getItem("details-image-mode") === "random" ? "random" : "confidence";
const PLAN_CHUNK = 50; // entries per auto-fill preview request
const FILL_CHUNK = 5;  // entries per auto-fill request (progress is shown between requests)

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
const kind = () => $("kind").value;
const noun = (n) => (kind() === "tag" ? "tag" : "performer") + (n === 1 ? "" : "s");
const pct = (score) => `${Math.round(score * 100)}%`;
const byId = (id) => state.items.find((it) => it.id === id);
const draft = (id) => {
  if (!state.drafts.has(id)) state.drafts.set(id, { text: null, pick: null });
  return state.drafts.get(id);
};
// Done for the current filter: whatever it was listed for has been filled in.
function complete(it) {
  const m = $("missing").value;
  return m === "description" ? it.has_text : m === "image" ? it.has_image : it.has_text && it.has_image;
}
function visible() {
  const q = $("filter").value.trim().toLowerCase();
  return state.items.filter((it) => ($("show-skipped").checked || !it.skipped) && (!q || it.name.toLowerCase().includes(q)));
}

// ---------------------------------------------------------------- loading
let listToken = 0;
async function loadList() {
  const token = ++listToken;
  $("list").replaceChildren(el("li", { class: "muted" }, el("span", { class: "spinner" }), " Loading…"));
  let data;
  try {
    data = await api("/api/details?" + new URLSearchParams({ kind: kind(), missing: $("missing").value }));
  } catch (e) {
    if (token === listToken) $("list").replaceChildren(el("li", { class: "err-text" }, e.message));
    return;
  }
  if (token !== listToken) return;
  state.items = data.items;
  state.cache.clear();
  renderList();
  const wanted = byId(new URLSearchParams(location.search).get("id") || "");  // a link to one entry
  select(wanted && visible().includes(wanted) ? wanted : visible().find((it) => !complete(it) && !it.skipped) || null);
}

// Everything the editor needs for an entry, loaded once and kept (also used to load the next one early).
function load(it) {
  let c = state.cache.get(it.id);
  if (c) return c;
  c = { entry: null, error: null, suggest: null, pics: {} }; // pics: mode -> {items, more, loading, error, seed}
  state.cache.set(it.id, c);
  const refresh = () => { if (state.current === it.id) renderEditor(); };
  api(`/api/details/${kind()}/${it.id}`).then((entry) => {
    c.entry = entry;
    if (!entry.has_text) {
      c.suggest = "loading";
      api(`/api/details/${kind()}/${it.id}/suggest`)
        .then((r) => { c.suggest = r.text ? r : "none"; })
        .catch((e) => { c.suggest = { error: e.message }; })
        .finally(refresh);
    }
    if (!entry.has_image) moreImages(it, c);  // in the current mode
    refresh();
  }).catch((e) => { c.error = e.message; refresh(); });
  return c;
}

const newSeed = () => Math.floor(Math.random() * 1e8);

// The choices shown in a mode, created (empty) on first use.
function pics(c, mode = state.imageMode) {
  c.pics[mode] ||= { items: null, more: false, loading: false, error: null, seed: newSeed() };
  return c.pics[mode];
}

// Loads the first (or next) set of choices in the current mode.
function moreImages(it, c) {
  const mode = state.imageMode;
  const p = pics(c, mode);
  if (p.loading) return;
  p.loading = true;
  p.error = null;
  const seed = p.seed;
  if (state.current === it.id) renderEditor();
  const q = new URLSearchParams({ mode, seed, offset: p.items ? p.items.length : 0 });
  api(`/api/details/${kind()}/${it.id}/images?${q}`)
    .then((r) => { if (p.seed === seed) { p.items = [...(p.items || []), ...r.items]; p.more = r.more; } })
    .catch((e) => { p.error = e.message; })
    .finally(() => { p.loading = false; if (state.current === it.id) renderEditor(); });
}

function setImageMode(it, c, mode) {
  state.imageMode = mode;
  localStorage.setItem("details-image-mode", mode);
  if (!pics(c).items) moreImages(it, c);
  renderEditor();
}

function shuffle(it, c) {
  c.pics.random = { items: null, more: false, loading: false, error: null, seed: newSeed() };
  moreImages(it, c);
}

// ---------------------------------------------------------------- list
function renderSummary() {
  const left = state.items.filter((it) => !it.skipped && !complete(it)).length;
  const skipped = state.items.filter((it) => it.skipped).length;
  $("summary").textContent = `${fmt(left)} ${noun(left)} to do`;
  $("skipped-count").textContent = `(${fmt(skipped)})`;
}

function listItem(it) {
  const marks = [];
  if (!it.has_text) marks.push(el("span", { class: "tagkind" }, "description"));
  if (!it.has_image) marks.push(el("span", { class: "tagkind" }, "image"));
  return el("li", {
    "data-id": it.id,
    class: [it.id === state.current && "active", complete(it) && "done", it.skipped && "skipped"].filter(Boolean).join(" "),
    onclick: () => select(it),
  },
  el("div", { class: "dl-name" }, complete(it) ? "✓ " : "", it.name),
  el("div", { class: "dl-meta muted small" }, `${fmt(it.images)} · `, complete(it) ? "done" : it.skipped ? "skipped" : ["needs ", marks]));
}

function renderList() {
  const items = visible();
  $("list").replaceChildren(...(items.length ? items.map(listItem)
    : [el("li", { class: "muted" }, $("filter").value.trim() ? "Nothing matches." : `Every ${noun(1)} has what it needs.`)]));
  renderSummary();
}

function updateListItem(it) {
  const li = $("list").querySelector(`li[data-id="${CSS.escape(it.id)}"]`);
  if (li) li.replaceWith(listItem(it));
  renderSummary();
}

function neighbour(it, step, todoOnly) {
  const items = visible();
  let i = items.findIndex((x) => x.id === it?.id);
  for (;;) {
    i += step;
    if (i < 0 || i >= items.length) return null;
    if (!todoOnly || (!complete(items[i]) && !items[i].skipped)) return items[i];
  }
}

function select(it) {
  state.current = it?.id ?? null;
  for (const li of $("list").querySelectorAll("li.active")) li.classList.remove("active");
  if (it) {
    const li = $("list").querySelector(`li[data-id="${CSS.escape(it.id)}"]`);
    li?.classList.add("active");
    li?.scrollIntoView({ block: "nearest" });
    load(it);
    const next = neighbour(it, 1, true);
    if (next) load(next); // ready by the time this one is saved
  }
  renderEditor();
}

// ---------------------------------------------------------------- editor
function currentText(it, c) {
  const d = draft(it.id);
  return d.text ?? (c.suggest?.text || "");
}

function pending(it, c) {
  if (!c.entry) return { text: null, image_id: null };
  const text = currentText(it, c).trim();
  return { text: !c.entry.has_text && text ? text : null, image_id: !c.entry.has_image ? draft(it.id).pick : null };
}

function textSection(it, c) {
  const e = c.entry;
  if (e.has_text) {
    return el("section", { class: "de-block" }, el("h3", {}, "Description"),
      el("div", { class: "de-existing" }, e.text), el("p", { class: "muted small" }, "Already has one in Stash: it's kept."));
  }
  const area = el("textarea", { id: "de-text", rows: 7, placeholder: "Type a description, or wait for Danbooru's." });
  area.value = currentText(it, c);
  area.addEventListener("input", () => { draft(it.id).text = area.value; renderFooter(it, c); });
  let note;
  if (c.suggest === "loading") note = [el("span", { class: "spinner" }), " Looking it up on Danbooru…"];
  else if (c.suggest === "none") note = "No Danbooru wiki page found: type one, or leave it empty.";
  else if (c.suggest?.error) note = el("span", { class: "err-text" }, c.suggest.error);
  else if (c.suggest?.booru) {
    note = ["From the Danbooru wiki page for ", el("a", { href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(c.suggest.booru)}`,
      target: "_blank", rel: "noopener" }, c.suggest.booru + " ↗"), ". Edit it as you like."];
  }
  return el("section", { class: "de-block" }, el("h3", {}, "Description"), area, el("p", { class: "muted small" }, note));
}

function imageSection(it, c) {
  const e = c.entry;
  if (e.has_image) {
    return el("section", { class: "de-block" }, el("h3", {}, "Image"),
      el("img", { class: `de-current ${kind()}`, src: e.image_url, alt: "" }),
      el("p", { class: "muted small" }, "Already has one in Stash: it's kept."));
  }
  const d = draft(it.id);
  const p = pics(c);
  const random = state.imageMode === "random";
  const choices = p.items || [];
  const grid = el("div", { class: "de-choices" }, choices.map((ch, i) => el("button", {
    type: "button", class: `de-choice${d.pick === ch.id ? " picked" : ""}`,
    title: (ch.score != null ? `The model is ${pct(ch.score)} sure` : "Has it in Stash") + (i < 9 ? ` · key ${i + 1}` : ""),
    onclick: () => pick(it, ch.id),
  }, el("img", { src: `/api/image/${ch.id}/file?kind=thumbnail`, loading: "lazy", alt: "" }),
     i < 9 ? el("span", { class: "de-key" }, String(i + 1)) : null,
     ch.score != null ? el("span", { class: "de-score" }, pct(ch.score)) : null)));
  let status = null;
  if (p.loading) status = el("p", { class: "muted small" }, el("span", { class: "spinner" }), " Finding pictures…");
  else if (p.error) status = el("p", { class: "err-text small" }, p.error);
  else if (p.items && !choices.length) {
    status = el("p", { class: "muted small" }, random
      ? "No pictures to choose from: it has no images in Stash, or only clips (which can't be used)."
      : ["None of its images have been checked by the model yet. ",
         el("button", { type: "button", class: "link", onclick: () => setImageMode(it, c, "random") }, "Show random ones"),
         " instead, or tag some of its images first."]);
  }
  const more = p.more && !p.loading
    ? el("button", { type: "button", class: "small-btn", onclick: () => moreImages(it, c) }, "More pictures…") : null;
  const modes = el("div", { class: "de-modes row" },
    el("div", { class: "seg", role: "group", "aria-label": "Which pictures" },
      el("button", { type: "button", class: random ? "" : "on", "aria-pressed": String(!random),
        title: "Images the model has checked, the ones it's surest show this first",
        onclick: () => setImageMode(it, c, "confidence") }, "Highest confidence"),
      el("button", { type: "button", class: random ? "on" : "", "aria-pressed": String(random),
        title: "Images that have this in Stash, in random order",
        onclick: () => setImageMode(it, c, "random") }, "Random")),
    random ? el("button", { type: "button", class: "small-btn", disabled: p.loading, title: "Show a different set (R)",
      onclick: () => shuffle(it, c) }, "🔀 Shuffle") : null);
  const preview = !d.pick && !choices.length ? null : el("div", { class: `de-preview ${kind()}` }, d.pick
    ? [el("img", { src: `/api/details/${kind()}/crop/${d.pick}`, alt: "" }), el("div", { class: "muted small" }, "As it will look")]
    : el("div", { class: "de-preview-empty muted small" }, choices.length ? "Pick a picture (1–9)" : ""));
  return el("section", { class: "de-block" }, el("h3", {}, "Image"), modes,
    el("div", { class: "de-image-row" }, el("div", { class: "de-image-choices" }, grid, status, more), preview));
}

function footer(it, c) {
  const p = pending(it, c);
  const saving = state.saving;
  const label = p.text || p.image_id ? "Save & next" : "Next";
  return el("div", { class: "de-footer", id: "de-footer" },
    it.skipped
      ? el("button", { type: "button", onclick: () => setSkip(it, false) }, "Unskip")
      : el("button", { type: "button", disabled: saving, title: "Leave it as it is and hide it from the list (S)",
        onclick: () => setSkip(it, true) }, "Skip"),
    el("span", { class: "muted small" }, "Enter saves (Ctrl+Enter while typing) · S skips · 1–9 pick · R shuffles · ↑↓ move"),
    el("div", { class: "spacer" }),
    saving ? el("span", { class: "spinner" }) : null,
    el("button", { type: "button", class: "primary", disabled: saving || !c.entry, onclick: saveAndNext }, label));
}

function renderFooter(it, c) {
  $("de-footer")?.replaceWith(footer(it, c));
}

function renderEditor() {
  const it = byId(state.current);
  const ed = $("de-editor");
  if (!it) {
    ed.replaceChildren(el("div", { class: "de-empty muted" }, state.items.length
      ? "Nothing left to do in this list." : `Every ${noun(1)} has what it needs.`));
    return;
  }
  const c = load(it);
  // Keep typing undisturbed when the editor redraws (a suggestion or pictures arriving).
  const active = document.activeElement?.id === "de-text" ? document.activeElement : null;
  const sel = active ? [active.selectionStart, active.selectionEnd] : null;
  const path = kind() === "tag" ? "tags" : "performers";
  const wiki = kind() === "tag" ? c.entry?.booru : c.suggest?.booru;
  const head = el("div", { class: "de-head" },
    el("h2", {}, it.name),
    el("div", { class: "muted small" }, `${fmt(it.images)} image${it.images === 1 ? "" : "s"} · `,
      el("a", { href: `${state.stash}/${path}/${it.id}`, target: "_blank", rel: "noopener" }, "Stash ↗"),
      wiki ? [" · ", el("a", { href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(wiki)}`, target: "_blank", rel: "noopener" }, "Danbooru ↗")] : null,
      it.skipped ? [" · ", el("b", {}, "skipped")] : null));
  if (c.error) {
    ed.replaceChildren(head, el("p", { class: "err-text" }, c.error));
    return;
  }
  if (!c.entry) {
    ed.replaceChildren(head, el("p", { class: "muted" }, el("span", { class: "spinner" }), " Loading…"));
    return;
  }
  ed.replaceChildren(head, el("div", { class: "de-body" }, textSection(it, c), imageSection(it, c)), footer(it, c));
  if (sel) {
    const area = $("de-text");
    if (area) { area.focus(); area.setSelectionRange(...sel); }
  }
}

// ---------------------------------------------------------------- actions
function pick(it, imageId) {
  const d = draft(it.id);
  d.pick = d.pick === imageId ? null : imageId;
  renderEditor();
}

async function saveAndNext() {
  const it = byId(state.current);
  if (!it || state.saving) return;
  const c = load(it);
  if (!c.entry) return;
  const p = pending(it, c);
  if (p.text || p.image_id) {
    state.saving = true;
    renderFooter(it, c);
    try {
      const res = await api("/api/details/apply", { method: "POST", body: { kind: kind(), id: it.id, ...p } });
      c.entry = res;
      Object.assign(it, { has_text: res.has_text, has_image: res.has_image });
      state.drafts.delete(it.id);
      toast(res.done.length ? `${it.name}: saved the ${res.done.join(" and ")}` : `${it.name}: already filled in Stash, nothing changed`);
    } catch (e) {
      toast(e.message, true);
      return;
    } finally {
      state.saving = false;
      if (state.current === it.id) renderFooter(it, c);
    }
    updateListItem(it);
  }
  const next = neighbour(it, 1, true);
  if (next) select(next);
  else { select(it); toast("That was the last one in this list."); }
}

async function setSkip(it, skipped) {
  const next = skipped ? neighbour(it, 1, true) : null;
  try {
    await api("/api/details/skip", { method: "POST", body: { kind: kind(), id: it.id, skipped } });
  } catch (e) {
    toast(e.message, true);
    return;
  }
  it.skipped = skipped;
  if ($("show-skipped").checked) updateListItem(it);
  else renderList();
  if (skipped) select(next);
  else select(it);
}

// ---------------------------------------------------------------- auto-fill
function autofillTargets() {
  const items = visible().filter((it) => !it.skipped && !complete(it));
  const start = Math.max(0, items.findIndex((it) => it.id === state.current));
  const ordered = [...items.slice(start), ...items.slice(0, start)]; // from the current entry on
  const scope = $("af-scope").value;
  return scope === "all" ? ordered : ordered.slice(0, parseInt(scope, 10));
}

function autofillReset() {
  const targets = autofillTargets();
  const text = $("af-text").checked ? targets.filter((it) => !it.has_text).length : 0;
  const image = $("af-image").checked ? targets.filter((it) => !it.has_image).length : 0;
  $("af-count").textContent = `(${fmt(targets.length)} ${noun(targets.length)}: ${fmt(text)} without a description, ${fmt(image)} without an image)`;
  $("af-preview").replaceChildren();
  $("af-status").textContent = "";
  $("af-run").disabled = true;
  $("af-plan").disabled = !(text || image);
  state.autofill = null;
}

async function autofillPlan() {
  const targets = autofillTargets();
  const wantText = $("af-text").checked, wantImage = $("af-image").checked;
  const imageIds = wantImage ? targets.filter((it) => !it.has_image).map((it) => it.id) : [];
  const plan = [];
  $("af-plan").disabled = true;
  try {
    for (let i = 0; i < imageIds.length; i += PLAN_CHUNK) {
      $("af-status").replaceChildren(el("span", { class: "spinner" }), ` Finding confident pictures: ${fmt(i)} of ${fmt(imageIds.length)}…`);
      const res = await api("/api/details/plan", { method: "POST", body: {
        kind: kind(), ids: imageIds.slice(i, i + PLAN_CHUNK), min_score: parseFloat($("af-score").value) } });
      plan.push(...res.images);
    }
  } catch (e) {
    $("af-status").textContent = "";
    toast(e.message, true);
    $("af-plan").disabled = false;
    return;
  }
  const texts = wantText ? targets.filter((it) => !it.has_text).length : 0;
  state.autofill = { targets, plan };
  const lines = [];
  if (wantText) lines.push(el("p", {}, `Descriptions: looked up for ${fmt(texts)} ${noun(texts)} as it goes (about ${fmt(Math.ceil(texts * 1.2 / 60))} min). Ones without a wiki page stay empty.`));
  if (wantImage) {
    lines.push(el("p", {}, `Images: ${fmt(plan.length)} of ${fmt(imageIds.length)} have a picture the model is at least ${pct($("af-score").value)} sure of.` +
      (plan.length < imageIds.length ? " The rest stay empty, to pick by hand." : "")));
    lines.push(el("div", { class: "af-grid" }, plan.map((p) => el("figure", {},
      el("img", { src: `/api/details/${kind()}/crop/${p.image_id}`, loading: "lazy", alt: "", title: `${pct(p.score)} sure` }),
      el("figcaption", { class: "small" }, p.name)))));
  }
  $("af-preview").replaceChildren(...lines);
  $("af-status").textContent = "";
  $("af-plan").disabled = false;
  $("af-run").disabled = !(texts || plan.length);
}

async function autofillRun() {
  const { targets, plan } = state.autofill || {};
  if (!targets) return;
  const wantText = $("af-text").checked;
  const planned = new Set(plan.map((p) => p.id));
  // Only entries that will get something: a description to look up, or a planned picture.
  const ids = targets.filter((it) => (wantText && !it.has_text) || planned.has(it.id)).map((it) => it.id);
  const run = { stop: false };
  state.autofill.running = run;
  for (const id of ["af-run", "af-plan", "af-text", "af-image", "af-score", "af-scope"]) $(id).disabled = true;
  $("af-close").textContent = "Stop";
  let filled = 0, failed = 0, firstError = "";
  try {
    for (let i = 0; i < ids.length && !run.stop; i += FILL_CHUNK) {
      $("af-status").replaceChildren(el("span", { class: "spinner" }), ` Filling ${fmt(i)} of ${fmt(ids.length)}…`);
      const chunk = ids.slice(i, i + FILL_CHUNK);
      const res = await api("/api/details/fill", { method: "POST", body: {
        kind: kind(), ids: chunk, text: wantText, image: chunk.some((id) => planned.has(id)),
        min_score: parseFloat($("af-score").value) } });
      for (const r of res.results) {
        if (!r.ok) { failed++; firstError ||= r.error; continue; }
        const it = byId(r.id);
        if (it) Object.assign(it, { has_text: r.has_text, has_image: r.has_image });
        state.cache.delete(r.id);
        if (r.done.length) filled++;
      }
    }
  } catch (e) {
    failed++; firstError ||= e.message;
  }
  state.autofill.running = null;
  $("af-close").textContent = "Close";
  for (const id of ["af-text", "af-image", "af-score", "af-scope"]) $(id).disabled = false;
  renderList();
  select(byId(state.current) && !complete(byId(state.current)) ? byId(state.current) : visible().find((it) => !it.skipped && !complete(it)) || null);
  autofillReset();
  const msg = `Filled in ${fmt(filled)} ${noun(filled)}` + (run.stop ? " (stopped)" : "") + (failed ? `; ${fmt(failed)} failed: ${firstError}` : "");
  $("af-status").textContent = msg;
  toast(msg, failed > 0);
}

// ---------------------------------------------------------------- keys and init
function onKey(e) {
  if ($("autofill-dialog").open || e.altKey) return;
  const tag = e.target.tagName;
  const typing = tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT";
  const it = byId(state.current);
  if (e.key === "Enter" && !e.shiftKey && (tag === "TEXTAREA" ? e.ctrlKey || e.metaKey : !typing && tag !== "BUTTON" && tag !== "A")) {
    e.preventDefault();
    saveAndNext();
    return;
  }
  if (typing) {
    if (e.key === "Escape") e.target.blur();
    return;
  }
  if (e.ctrlKey || e.metaKey) return;
  if (!it) return;
  const c = state.cache.get(it.id);
  if (e.key === "s" || e.key === "S") { e.preventDefault(); setSkip(it, !it.skipped); }
  else if (/^[1-9]$/.test(e.key) && c && pics(c).items?.[Number(e.key) - 1]) { e.preventDefault(); pick(it, pics(c).items[Number(e.key) - 1].id); }
  else if ((e.key === "r" || e.key === "R") && c?.entry && !c.entry.has_image && state.imageMode === "random") { e.preventDefault(); shuffle(it, c); }
  else if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); const n = neighbour(it, 1, false); if (n) select(n); }
  else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); const n = neighbour(it, -1, false); if (n) select(n); }
}

async function init() {
  const params = new URLSearchParams(location.search);
  if (["tag", "performer"].includes(params.get("kind"))) $("kind").value = params.get("kind");
  const settings = await api("/api/settings").catch(() => ({}));
  state.stash = settings.stash_public_url || settings.stash_url || "";
  $("kind").onchange = () => {
    history.replaceState(null, "", kind() === "tag" ? location.pathname : `?kind=${kind()}`);
    state.drafts.clear();
    loadList();
  };
  $("missing").onchange = loadList;
  const relist = () => {
    renderList();
    const cur = byId(state.current);
    if (!cur || !visible().includes(cur)) select(visible().find((it) => !it.skipped && !complete(it)) || null);
  };
  let typing;
  $("filter").oninput = () => { clearTimeout(typing); typing = setTimeout(relist, 150); };
  $("show-skipped").onchange = relist;
  document.addEventListener("keydown", onKey);

  $("autofill").onclick = () => { autofillReset(); $("autofill-dialog").showModal(); };
  for (const id of ["af-text", "af-image", "af-score", "af-scope"]) $(id).onchange = autofillReset;
  $("af-plan").onclick = autofillPlan;
  $("af-run").onclick = autofillRun;
  $("af-close").onclick = () => {
    if (state.autofill?.running) state.autofill.running.stop = true; // stops after the current few
    else $("autofill-dialog").close();
  };
  $("autofill-dialog").addEventListener("cancel", (e) => { if (state.autofill?.running) e.preventDefault(); });
  await loadList();
}

init().catch((e) => toast(e.message, true));
