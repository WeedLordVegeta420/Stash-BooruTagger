"use strict";

const $ = (id) => document.getElementById(id);
const state = { settings: null, defaults: null, jobs: [], selected: null, job: null, tab: "queued", items: [], offset: 0 };
const ACTIVE = new Set(["pending", "running", "undo_pending", "undoing"]);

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

// replaceChildren() would show null/false (sections with no data) as text: drop them.
function setChildren(node, ...children) {
  node.replaceChildren(...children.flat().filter((c) => c != null && c !== false));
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

const fmt = (n) => (n ?? 0).toLocaleString();
const pct = (a, b) => (b ? `${((a / b) * 100).toFixed(0)}%` : "–");
function duration(sec) {
  if (sec == null || !isFinite(sec)) return "–";
  sec = Math.round(sec);
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${sec % 60}s`;
  return `${sec}s`;
}
const FILTER_LABELS = { untagged: "no tags", unorganized: "not organized", unmarked: "without marker tag", all: "all images" };
const filterLabel = (f) => FILTER_LABELS[f.mode] + (f.q ? ` matching “${f.q}”` : "");
const isDry = (job) => job.mode === "dry_run";
const MODE_LABELS = { dry_run: "dry run", auto_review: "auto-apply + review", auto_only: "auto-apply only" };
const STATUS_TEXT = { undo_pending: "undo queued", undoing: "undoing" };
const RECHECK_TEXT = { pending: "re-check queued", running: "re-checking", paused: "re-check paused" };
const statusText = (j) => (j.recheck && RECHECK_TEXT[j.status]) || STATUS_TEXT[j.status] || j.status;
const RECHECKABLE = new Set(["done", "cancelled", "paused"]);
const STATUS_LABELS = (job) => isDry(job)
  ? { applied: "Would auto-apply", queued: "Would queue for review", skipped: "Nothing to add", failed: "Failed" }
  : { applied: "Auto-applied", queued: "Queued for review", skipped: "Nothing to add", failed: "Failed", undone: "Undone" };

// ---------------------------------------------------------------- new job form
function fillForm() {
  const f = $("new-job");
  const params = new URLSearchParams(location.search);
  f.filter_mode.value = params.get("mode") || "untagged";
  f.q.value = params.get("q") || "";
  f.model.value = state.settings.model;
  setRules(state.defaults.rules);
  const marker = state.settings.marker_tag;
  $("opt-unmarked").disabled = !marker;
  $("opt-unmarked").textContent = marker ? `Without the "${marker}" tag` : "Without the marker tag (set one in Settings)";
  if (!marker && f.filter_mode.value === "unmarked") f.filter_mode.value = "untagged";
}

function setRules(rules) {
  const f = $("new-job");
  for (const [k, v] of Object.entries(rules)) {
    const input = f.elements[k];
    if (!input) continue;
    if (input.type === "checkbox") input.checked = !!v;
    else input.value = v ?? "";
  }
}

// "Run again…": copy a job's settings into the form to adjust (e.g. a dry run -> auto-apply).
function runAgain(j) {
  const f = $("new-job");
  if (j.filter.mode === "unmarked" && !state.settings.marker_tag) {
    toast("That job used the marker-tag filter, but no marker tag is set in Settings now.", true);
  }
  f.filter_mode.value = j.filter.mode;
  f.q.value = j.filter.q || "";
  if ([...f.model.options].some((o) => o.value === j.model)) f.model.value = j.model;
  f.mode.value = j.mode;
  f.max_images.value = j.max_images ?? "";
  setRules({ ...state.defaults.rules, ...j.rules });
  setChildren($("based-on"),
    el("span", {}, `Settings copied from job #${j.id} (${MODE_LABELS[j.mode]}). Change anything, then start.`),
    el("button", { type: "button", class: "link", onclick: resetForm }, "Reset to defaults"));
  $("based-on").hidden = false;
  $("sec-new").open = true;
  $("sec-new").scrollIntoView({ behavior: "smooth", block: "start" });
  f.classList.remove("flash");
  void f.offsetWidth; // restart the highlight animation
  f.classList.add("flash");
  updateEstimate();
}

function resetForm() {
  fillForm();
  $("new-job").mode.value = "dry_run";
  $("new-job").max_images.value = 200;
  $("based-on").hidden = true;
  updateEstimate();
}

let estimateTimer;
function updateEstimate() {
  clearTimeout(estimateTimer);
  estimateTimer = setTimeout(async () => {
    const f = $("new-job");
    const params = new URLSearchParams({ mode: f.filter_mode.value, q: f.q.value.trim(), per_page: 1 });
    try {
      const res = await api("/api/images?" + params);
      const limit = parseInt(f.max_images.value, 10);
      const n = limit > 0 ? Math.min(limit, res.count) : res.count;
      const done = state.jobs.filter((j) => j.rate && j.processed > 300);
      const rate = done.length ? done[0].rate : null;
      $("estimate").textContent = `${fmt(res.count)} images match; this job will process ${fmt(n)}.` +
        (rate ? ` At the last job's ${rate.toFixed(1)} images/s that is about ${duration(n / rate)}` +
                " (images with saved predictions are much faster)." : "");
    } catch (e) {
      $("estimate").textContent = e.message;
    }
  }, 300);
}

async function submitJob(e) {
  e.preventDefault();
  const f = $("new-job");
  const rules = {};
  for (const k of Object.keys(state.defaults.rules)) {
    const input = f.elements[k];
    rules[k] = input.type === "checkbox" ? input.checked : input.value;
  }
  const limit = parseInt(f.max_images.value, 10);
  if (f.mode.value !== "dry_run") {
    const n = limit > 0 ? `up to ${fmt(limit)}` : "all matching";
    const create = rules.auto_create_threshold === "" ? "Missing tags and performers will not be created."
      : `Missing tags and performers at ≥ ${rules.auto_create_threshold} will be created.`;
    const marker = state.settings.marker_tag ? ` Checked images also get the "${state.settings.marker_tag}" tag.` : "";
    if (!confirm(`This job writes to Stash: it adds tags and performers to ${n} images (${filterLabel({ mode: f.filter_mode.value, q: f.q.value.trim() })}). ${create}${marker}\n\nNothing is removed, and the job can be undone afterwards. Start it?`)) return;
  }
  const body = {
    mode: f.mode.value, filter_mode: f.filter_mode.value, q: f.q.value, model: f.model.value,
    rules, max_images: limit > 0 ? limit : null,
  };
  // Starting asks Stash how many images match, which can take a while on a big library:
  // lock the form and show that it's working until the job exists.
  const controls = [...f.elements];
  const wasDisabled = controls.map((c) => c.disabled);
  controls.forEach((c) => (c.disabled = true));
  f.setAttribute("aria-busy", "true");
  $("start-job").replaceChildren(el("span", { class: "spinner" }), "Starting…");
  $("form-msg").textContent = "Counting matching images in Stash…";
  $("form-msg").classList.add("working");
  try {
    const job = await api("/api/jobs", { method: "POST", body });
    $("form-msg").textContent = "";
    $("based-on").hidden = true;
    await loadJobs();
    selectJob(job.id);
  } catch (err) {
    $("form-msg").textContent = err.message;
  } finally {
    controls.forEach((c, i) => (c.disabled = wasDisabled[i]));
    f.removeAttribute("aria-busy");
    $("start-job").replaceChildren("Start job");
    $("form-msg").classList.remove("working");
  }
}

// ---------------------------------------------------------------- job list
async function loadJobs() {
  state.jobs = await api("/api/jobs");
  $("jobs").replaceChildren(...state.jobs.map((j) => el("li", {
      class: "job-row" + (j.id === state.selected ? " active" : ""), onclick: () => selectJob(j.id),
    },
    el("div", { class: "row" }, el("strong", {}, `#${j.id}`), el("span", { class: `jstatus ${j.status}` }, statusText(j)),
      el("span", { class: "muted small" }, MODE_LABELS[j.mode])),
    el("div", { class: "muted small" }, `${filterLabel(j.filter)} · ${fmt(j.processed)} / ${fmt(j.target)}`))));
  if (!state.jobs.length) $("jobs").append(el("li", { class: "muted small" }, "No jobs yet."));
  const active = state.jobs.find((j) => ACTIVE.has(j.status));
  $("jobs-hint").textContent = `${state.jobs.length}` + (active ? ` · #${active.id} ${statusText(active)}` : "");
}

// ---------------------------------------------------------------- job view
async function selectJob(id) {
  state.selected = id;
  state.tab = "queued";
  state.items = [];
  state.offset = 0;
  await refreshJob(true);
  loadJobs();
}

async function refreshJob(reloadItems = false) {
  if (!state.selected) return;
  const before = state.job?.status;
  state.job = await api(`/api/jobs/${state.selected}`);
  renderJob();
  if (reloadItems || (before && ACTIVE.has(before) && !ACTIVE.has(state.job.status))) loadItems(true);
}

async function action(what) {
  let query = "";
  if (what === "undo") {
    const j = state.job;
    const created = j.stats?.created || {};
    const nCreated = Object.keys(created.tags || {}).length + Object.keys(created.performers || {}).length;
    if (!confirm(`Remove every tag and performer job #${j.id} added, from ${fmt(j.applied + j.skipped)} images? Tags that were already on an image before the job are kept.`)) return;
    if (nCreated && confirm(`The job created ${nCreated} tags/performers. Also delete the ones nothing else uses any more?\n\nOK = delete unused ones, Cancel = keep them.`)) query = "?delete_created=true";
  }
  if (what === "recheck") {
    const j = state.job;
    const write = isDry(j) ? "Nothing is written: images that now pass become “would auto-apply”."
      : "Images that now pass are written to Stash like the rest of the job (Undo job removes them too).";
    if (!confirm(`Re-check the ${fmt(j.waiting)} images waiting for review against Stash as it is now (tags and aliases you've added, Never suggest, Tag accuracy rules), with this job's rules?\n\n${write} The others stay queued with up-to-date reasons.`)) return;
  }
  try {
    await api(`/api/jobs/${state.selected}/${what}${query}`, { method: "POST" });
    await refreshJob();
    loadJobs();
  } catch (e) {
    toast(e.message, true);
  }
}

function statBlock(label, value, sub, cls = "") {
  return el("div", { class: "stat " + cls }, el("div", { class: "stat-value" }, value), el("div", { class: "stat-label" }, label),
    sub ? el("div", { class: "muted small" }, sub) : null);
}

function barList(title, entries, total, fmtName = (k) => k, max = 12) {
  if (!entries.length) return null;
  const top = entries.slice(0, max);
  const peak = Math.max(...top.map(([, v]) => v));
  return el("div", { class: "card" }, el("h2", {}, title),
    el("ul", { class: "barlist" }, top.map(([k, v]) => el("li", {},
      el("span", { class: "bl-name" }, fmtName(k)),
      el("span", { class: "bl-bar" }, el("span", { style: `width:${(v / peak) * 100}%` })),
      el("span", { class: "bl-val" }, total ? `${fmt(v)} · ${pct(v, total)}` : fmt(v))))));
}

function renderJob() {
  const j = state.job;
  const labels = STATUS_LABELS(j);
  const target = j.target || 0;
  const progress = target ? Math.min(1, j.processed / target) : 0;
  const buttons = [];
  if (j.status === "running" || j.status === "pending") buttons.push(el("button", { type: "button", onclick: () => action("pause") }, "Pause"));
  if (j.status === "paused") buttons.push(el("button", { type: "button", class: "primary", onclick: () => action("resume") }, "Resume"));
  if (["running", "pending", "paused"].includes(j.status)) buttons.push(el("button", { type: "button", onclick: () => action("cancel") }, "Cancel"));
  if (j.waiting && RECHECKABLE.has(j.status) && !j.recheck && !j.retry_failed) buttons.push(el("button", { type: "button", title: "Run this job's rules again on the images waiting for review, against Stash as it is now", onclick: () => action("recheck") }, "Re-check queue"));
  else if (j.waiting && ["running", "pending"].includes(j.status) && !j.recheck) buttons.push(el("button", { type: "button", disabled: true, title: "Pause the job to re-check its queue" }, "Re-check queue"));
  if (["done", "cancelled", "paused"].includes(j.status) && j.failed && !j.recheck) buttons.push(el("button", { type: "button", onclick: () => action("retry") }, `Retry ${fmt(j.failed)} failed`));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", title: "Copy this job's settings into the New job form to adjust and start", onclick: () => runAgain(j) }, "Run again…"));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", class: "danger", title: "Remove this job and its results from the app (nothing in Stash changes)", onclick: () => deleteJob(j) }, "Delete"));
  if (j.waiting && j.status !== "undone") buttons.unshift(el("a", { class: "button primary", href: `/tagging?mode=review&job=${j.id}` }, `Review ${fmt(j.waiting)} waiting`));
  if (!isDry(j) && ["done", "cancelled", "paused", "failed"].includes(j.status)) buttons.push(el("button", { type: "button", class: "danger", onclick: () => action("undo") }, "Undo job"));

  const r = j.rules;
  const ruleText = [
    `existing tags ≥ ${r.auto_threshold}`, `performers ≥ ${r.auto_character_threshold}`,
    r.auto_create_threshold != null ? `create missing ≥ ${r.auto_create_threshold}` : "never create",
    r.review_min_confident ? `queue if < ${r.review_min_confident} confident` : null,
  ].filter(Boolean).join(" · ");

  const stats = j.stats || {};
  const reasons = Object.entries(stats.reasons || {}).sort((a, b) => b[1] - a[1]);
  const top = Object.entries(stats.top || {}).sort((a, b) => b[1] - a[1]);
  const missing = Object.entries(stats.missing || {}).sort((a, b) => b[1] - a[1]);

  setChildren($("job-view"),
    el("div", { class: "card job-head" },
      el("div", { class: "row" },
        el("h2", { class: "big" }, `Job #${j.id}`), el("span", { class: `jstatus ${j.status}` }, statusText(j)),
        j.phase ? el("span", { class: "muted small" }, j.phase) : null,
        el("div", { class: "spacer" }), ...buttons),
      el("div", { class: "muted small" },
        `${isDry(j) ? "Dry run (nothing is written to Stash)" : MODE_LABELS[j.mode] + " (writes to Stash)"} · ${filterLabel(j.filter)} · model ${j.model} · started ${new Date(j.created * 1000).toLocaleString()}`),
      el("div", { class: "muted small" }, "Rules: " + ruleText),
      j.error ? el("div", { class: "err-text" }, j.error) : null,
      j.stats?.undo ? el("div", { class: "muted" }, undoText(j.stats.undo)) : null,
      j.recheck ? el("div", {}, recheckText(j, j.recheck.counts, `Re-check${j.status === "paused" ? " paused" : ""}: `)) : null,
      !j.recheck && j.stats?.last_recheck ? el("div", { class: "muted" }, recheckText(j, j.stats.last_recheck,
        `Last re-check (${new Date(j.stats.last_recheck.at * 1000).toLocaleString()}${j.stats.last_recheck.finished ? "" : ", stopped early"}): `)) : null,
      el("div", { class: "progress" }, el("span", { style: `width:${progress * 100}%` })),
      el("div", { class: "row small" },
        el("span", {}, `${fmt(j.processed)} of ${fmt(target)} images (${pct(j.processed, target)})`),
        el("span", { class: "muted" }, j.rate ? `${j.rate.toFixed(1)} images/s` : ""),
        el("span", { class: "muted" }, ACTIVE.has(j.status) && j.eta_seconds != null ? `about ${duration(j.eta_seconds)} left` : ""),
        el("span", { class: "muted" }, `running time ${duration(j.run_seconds)}`))),
    el("div", { class: "stats" },
      statBlock(labels.applied, fmt(j.applied), pct(j.applied, j.processed), "ok"),
      statBlock(labels.queued, fmt(j.queued), pct(j.queued, j.processed), "warn"),
      statBlock(labels.skipped, fmt(j.skipped), pct(j.skipped, j.processed)),
      statBlock(labels.failed, fmt(j.failed), pct(j.failed, j.processed), j.failed ? "bad" : "")),
    el("div", { class: "batch-columns" },
      barList("Why images were queued", reasons, j.queued),
      barList("Most common missing tags / performers", missing, null,
        (k) => { const [kind, ...rest] = k.split(":"); return `${rest.join(":")} (${kind})`; }, 15),
      barList(isDry(j) ? "Tags that would be auto-applied most" : "Most auto-applied tags", top, j.processed)),
    createdCard(j),
    missing.length ? el("p", { class: "muted small" },
      "Missing tags are queued instead of created. ",
      j.waiting ? el("a", { href: `/missing?job=${j.id}` }, "Manage this job's missing tags") : "Manage them on the Missing tags page",
      ": create them in Stash, alias them to existing tags, or hide them. Or set an auto-create threshold.") : null,
    j.log?.length ? el("details", { class: "card" }, el("summary", {}, "Activity log"),
      el("pre", { class: "log" }, j.log.join("\n"))) : null,
    renderResults(j));
}

async function deleteJob(j) {
  const lines = [`Delete job #${j.id} (${MODE_LABELS[j.mode]}, ${fmt(j.processed)} images) and its results?`, ""];
  const wrote = !isDry(j) && j.status !== "undone" && (j.applied || j.skipped);
  if (wrote) {
    lines.push(`It wrote to Stash. Those tags and performers stay, but the job can no longer be undone: the record of what it added is deleted with it.`);
  }
  if (j.waiting) {
    lines.push(`${fmt(j.waiting)} image${j.waiting === 1 ? "" : "s"} still waiting for review will leave the review queue.`);
  }
  if (!wrote && !j.waiting) lines.push("Nothing in Stash changes.");
  if (!confirm(lines.join("\n"))) return;
  try {
    await api(`/api/jobs/${j.id}`, { method: "DELETE" });
  } catch (e) {
    toast(e.message, true);
    return;
  }
  toast(`Deleted job #${j.id}`);
  state.selected = null;
  state.job = null;
  await loadJobs();
  if (state.jobs.length) selectJob(state.jobs[0].id);
  else setChildren($("job-view"), el("div", { class: "empty" }, "No jobs yet. Start one on the left."));
}

function recheckText(j, c, prefix) {
  const done = c.applied + c.skipped + c.queued + c.gone + c.failed;
  const parts = [
    `${fmt(c.applied)} ${isDry(j) ? "would be auto-applied" : "auto-applied"}`,
    c.skipped ? `${fmt(c.skipped)} with nothing to add` : null,
    `${fmt(c.queued)} still waiting`,
    c.gone ? `${fmt(c.gone)} no longer in Stash` : null,
    c.failed ? `${fmt(c.failed)} failed` : null,
  ].filter(Boolean).join(" · ");
  const of = j.recheck ? ` (${fmt(done)} of ${fmt(j.recheck.total)} images)` : "";
  return prefix + parts + of;
}

function undoText(u) {
  const del = u.deleted || {};
  const n = (del.tags?.length || 0) + (del.performers?.length || 0);
  return `Undone ${new Date(u.at * 1000).toLocaleString()}: removed this job's tags/performers from ${fmt(u.images)} images` +
    (n ? `, deleted ${n} unused tags/performers it had created.` : ".");
}

function createdCard(j) {
  const c = j.stats?.created || {};
  const tags = Object.values(c.tags || {}), perfs = Object.values(c.performers || {});
  if (!tags.length && !perfs.length) return null;
  const deleted = new Set([...(j.stats.undo?.deleted?.tags || []), ...(j.stats.undo?.deleted?.performers || [])]);
  const chipFor = (name, cls) => chip(name, cls + (deleted.has(name) ? " deleted" : ""), deleted.has(name) ? "Deleted by undo" : "");
  return el("div", { class: "card" }, el("h2", {}, `Created in Stash by this job (${tags.length + perfs.length})`),
    el("div", { class: "chips" }, perfs.map((n) => chipFor(n, "perf new")), tags.map((n) => chipFor(n, "new"))));
}

// ---------------------------------------------------------------- results
function renderResults(j) {
  const labels = STATUS_LABELS(j);
  const counts = { ...j, undone: j.stats?.undo?.images };
  const tabs = ["queued", "applied", "skipped", "failed", ...(j.stats?.undo ? ["undone"] : [])].map((st) => el("button", {
    type: "button", class: "tab" + (state.tab === st ? " active" : ""),
    onclick: () => { state.tab = st; loadItems(true); },
  }, `${labels[st]} (${fmt(counts[st])})`));
  const box = el("div", { class: "card", id: "results" },
    el("div", { class: "row" }, el("h2", {}, "Results"), el("div", { class: "spacer" }),
      el("button", { type: "button", onclick: () => loadItems(true) }, "Refresh")),
    el("div", { class: "tabs" }, tabs),
    el("div", { class: "results", id: "result-grid" }, state.items.map(resultCard)),
    state.items.length && state.items.length % 40 === 0
      ? el("button", { type: "button", onclick: () => loadItems(false) }, "Load more") : null);
  if (!state.items.length) box.querySelector("#result-grid").append(el("p", { class: "muted small" }, "Nothing here (yet)."));
  return box;
}

async function loadItems(reset) {
  if (!state.selected) return;
  if (reset) {
    state.items = [];
    state.offset = 0;
  }
  const res = await api(`/api/jobs/${state.selected}/items?` + new URLSearchParams({ status: state.tab, limit: 40, offset: state.offset }));
  state.items.push(...res.items);
  state.offset += res.items.length;
  const old = $("results");
  if (old && state.job) old.replaceWith(renderResults(state.job));
}

function chip(text, cls, title) {
  return el("span", { class: "chip " + cls, title }, text);
}

function resultCard(it) {
  const p = it.plan || {};
  const open = it.status === "queued" ? `/tagging?mode=review&job=${state.selected}&image=${it.image_id}` : `/tagging?image=${it.image_id}`;
  const chips = [
    ...(p.performers || []).map((x) => chip(x.name, "perf added", `Performer · ${(x.score * 100).toFixed(0)}%`)),
    ...(p.new_performers || []).map((x) => chip(x.display || x.name, "perf new", `New performer · ${(x.score * 100).toFixed(0)}%`)),
    ...(p.tags || []).map((x) => chip(x.name, "added", `${(x.score * 100).toFixed(0)}%`)),
    ...(p.new_tags || []).map((x) => chip(x.name, "new", `New ${x.series ? "series " : ""}tag · ${(x.score * 100).toFixed(0)}%`)),
  ];
  return el("div", { class: "result" },
    el("a", { href: open, title: "Open in the tagger" },
      el("img", { src: `/api/image/${it.image_id}/file?kind=thumbnail`, loading: "lazy", alt: "" })),
    el("div", { class: "result-body" },
      el("div", { class: "row small" }, el("a", { href: open }, `#${it.image_id}`),
        it.reviewed ? el("span", { class: "tagkind on" }, "reviewed") : null,
        el("a", { class: "muted", href: `${state.settings.stash_public_url || state.settings.stash_url}/images/${it.image_id}`, target: "_blank", rel: "noopener" }, "Stash ↗")),
      it.error ? el("div", { class: "err-text small" }, it.error) : null,
      it.reasons?.length ? el("ul", { class: "reasons" }, it.reasons.map((r) => el("li", {}, r))) : null,
      chips.length ? el("div", { class: "chips" }, chips) : (it.error ? null : el("span", { class: "muted small" }, "No tags to apply"))));
}

// ---------------------------------------------------------------- collapsible sections
// The sidebar's sections fold away (click the heading); open/closed is remembered.
const SECTIONS_KEY = "boorutagger.batchSections";

function wireSections() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(SECTIONS_KEY) || "{}"); } catch { /* ignore */ }
  for (const sec of document.querySelectorAll(".side-section")) {
    if (typeof saved[sec.id] === "boolean") sec.open = saved[sec.id];
    sec.addEventListener("toggle", () => {
      saved[sec.id] = sec.open;
      try { localStorage.setItem(SECTIONS_KEY, JSON.stringify(saved)); } catch { /* ignore */ }
    });
  }
}

// ---------------------------------------------------------------- init
async function init() {
  wireSections();
  const [settings, defaults, models, status] = await Promise.all([
    api("/api/settings"), api("/api/batch/defaults"), api("/api/models"), api("/api/status").catch(() => ({})),
  ]);
  state.settings = settings;
  state.defaults = defaults;
  $("new-job").model.replaceChildren(...models.map((m) => el("option", { value: m.key }, m.label)));
  const dev = status.device || defaults.device;
  $("device").textContent = dev ? `Model on ${dev}` : "Model not loaded yet";
  $("device").className = "status " + (dev && dev.startsWith("GPU") ? "ok" : "");
  if (defaults.db) $("dbinfo").textContent = `${fmt(defaults.db.predictions)} saved predictions · ${(defaults.db.bytes / 1e6).toFixed(1)} MB`;
  fillForm();
  const f = $("new-job");
  f.addEventListener("submit", submitJob);
  for (const name of ["filter_mode", "q", "max_images"]) f.elements[name].addEventListener("input", updateEstimate);
  addFolderButton(f.elements.q);
  await loadJobs();
  updateEstimate();
  const wanted = parseInt(new URLSearchParams(location.search).get("job"), 10);
  const running = state.jobs.find((j) => j.id === wanted) || state.jobs.find((j) => ACTIVE.has(j.status)) || state.jobs[0];
  if (running) selectJob(running.id);
  setInterval(() => {
    if (state.job && ACTIVE.has(state.job.status)) refreshJob().catch(() => {});
  }, 2000);
  setInterval(() => loadJobs().catch(() => {}), 5000);
}

init().catch((e) => toast(e.message, true));
