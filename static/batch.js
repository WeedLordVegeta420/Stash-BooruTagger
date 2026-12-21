"use strict";

const $ = (id) => document.getElementById(id);
const state = { settings: null, defaults: null, jobs: [], selected: null, job: null, tab: "queued", items: [], offset: 0, pickers: null };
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
const FILTER_LABELS = { untagged: "no tags", unorganized: "not organized", unmarked: "without marker tag", noperformers: "no performers", all: "all images" };
const isGalleries = (job) => job.kind === "galleries";
// A galleries copy job copies tags or performers (jobs from before 0.10 did both).
const perfJob = (job) => isGalleries(job) && job.rules?.tags === false;
const copies = (job) => perfJob(job) ? "performers" : isGalleries(job) && job.rules?.performers ? "tags and performers" : "tags";
// The form's kinds: "galleryperformers" is a galleries job that copies performers.
const formGalleries = (k) => k === "galleries" || k === "galleryperformers";
// Copy-tags jobs: image tags copied to galleries, studios or performers (kind = what they copy to).
const COPY_KINDS = ["galleries", "studios", "performers"];
const ONE = { galleries: "gallery", studios: "studio", performers: "performer" };
const isCopy = (job) => COPY_KINDS.includes(job.kind);
// Rating jobs: galleries, performers and studios rated from their rated images (app/autorate.py).
const isRating = (job) => job.kind === "ratings";
const RATE_KINDS = ["galleries", "series", "performers", "studios"];
const ownLoop = (job) => isCopy(job) || isRating(job);   // (no review queue)
const r10 = (r) => r == null ? "none" : (r / 10).toFixed(1);
function filterLabel(f, job) {
  if (job && isRating(job)) return f.kinds.join(", ") + (f.replace ? ", replacing ratings already there" : "");
  if (job && isCopy(job)) {
    if (f.scope === "job") return `${job.kind} of job #${f.job}'s images`;
    const by = [f.studio_name && `studio ${f.studio_name}`, f.performer_name && `performer ${f.performer_name}`].filter(Boolean);
    return `${job.kind} with tagged images` + (by.length ? `, ${by.join(", ")}` : "") + (f.q ? ` matching “${f.q}”` : "");
  }
  if (f.upto != null) return `new images (ids ${fmt(f.after + 1)}–${fmt(f.upto)})`; // (keeping new images tagged)
  return FILTER_LABELS[f.mode] + (f.gallery ? ` in gallery “${f.gallery_name || f.gallery}”` : "") + (f.q ? ` matching “${f.q}”` : "");
}
// A job the app started itself (Settings → Keep new images tagged).
const autoChip = (j) => j.origin === "auto" ? el("span", { class: "job-auto", title: "Started by Keep new images tagged" }, "Automatic") : null;
const isDry = (job) => job.mode === "dry_run";
const MODE_LABELS = { dry_run: "dry run", auto_review: "auto-apply + review", auto_only: "auto-apply only" };
const modeLabel = (j) => isRating(j) ? "ratings" + (isDry(j) ? " · dry run" : "") : isCopy(j) ? `${ONE[j.kind]} ${perfJob(j) ? "performers" : "tags"}` + (isDry(j) ? " · dry run" : "") : MODE_LABELS[j.mode];
const unit = (j) => isRating(j) ? "entries" : isCopy(j) ? j.kind : "images";
const STATUS_TEXT = { undo_pending: "undo queued", undoing: "undoing" };
const RECHECK_TEXT = { pending: "re-check queued", running: "re-checking", paused: "re-check paused" };
const statusText = (j) => (j.recheck && RECHECK_TEXT[j.status]) || STATUS_TEXT[j.status] || j.status;
const RECHECKABLE = new Set(["done", "cancelled", "paused"]);
const STATUS_LABELS = (job) => isRating(job)
  ? (isDry(job) ? { applied: "Would change", skipped: "Left as they are", failed: "Failed" }
    : { applied: "Changed", skipped: "Left as they are", failed: "Failed", undone: "Undone" })
  : isCopy(job)
  ? (isDry(job) ? { applied: `Would get ${perfJob(job) ? "performers" : "tags"}`, skipped: "Nothing to add", failed: "Failed" }
    : { applied: `Got ${perfJob(job) ? "performers" : "tags"}`, skipped: "Nothing to add", failed: "Failed", undone: "Undone" })
  : isDry(job)
  ? { applied: "Would auto-apply", queued: "Would queue for review", skipped: "Nothing to add", failed: "Failed" }
  : { applied: "Auto-applied", queued: "Queued for review", skipped: "Nothing to add", failed: "Failed", undone: "Undone" };

// ---------------------------------------------------------------- new job form
// A job started from a gallery's page covers only that gallery's images; Run again keeps it, and
// the form says so (× to cover every matching image instead).
function setFormGallery(g) {
  state.formGallery = g;
  const p = $("form-gallery");
  p.hidden = !g;
  if (g) p.replaceChildren("Only the images of gallery ", el("a", { href: `/library/gallery/${g.id}` }, `“${g.name}”`), " ",
    el("button", { type: "button", class: "link", onclick: () => { setFormGallery(null); updateEstimate(); } }, "× every matching image"));
}

function fillForm() {
  const f = $("new-job");
  const params = new URLSearchParams(location.search);
  setFormGallery(null);
  f.filter_mode.value = params.get("mode") || "untagged";
  f.q.value = params.get("q") || "";
  f.model.value = state.settings.model;
  // The default mode and limit from Settings (Tag images jobs).
  f.mode.value = state.settings.batch_mode || "dry_run";
  f.max_images.value = state.settings.batch_limit > 0 ? state.settings.batch_limit : "";
  setRules(state.defaults.rules);
  const marker = state.settings.marker_tag;
  $("opt-unmarked").disabled = !marker;
  $("opt-unmarked").textContent = marker ? `Without the "${marker}" tag` : "Without the marker tag (set one in Settings)";
  if (!marker && f.filter_mode.value === "unmarked") f.filter_mode.value = "untagged";
  f.elements.no_marker.disabled = !marker;
  $("no-marker-text").textContent = marker ? `Don't add the "${marker}" tag` : "Don't add the marker tag (none is set in Settings)";
  setGalleryRules(state.defaults.gallery_rules);
  setOwnerRules(state.defaults.owner_rules);
  f.g_q.value = "";
  f.max_galleries.value = "";
  f.g_mode.value = "dry_run";
  state.pickers.studio.set(null);
  state.pickers.performer.set(null);
  for (const k of RATE_KINDS) f.elements["r_" + k].checked = true;
  f.r_mode.value = "dry_run";
  f.r_replace.checked = false;
  f.kind.value = [...COPY_KINDS, "galleryperformers", "ratings"].includes(params.get("kind")) ? params.get("kind") : "images";
  if (f.kind.value === "galleryperformers") setGalleryRules(state.defaults.gallery_performer_rules);
  showKind();
}

const kind = () => $("new-job").kind.value;

function showKind() {
  const k = kind(), galleries = formGalleries(k), copy = galleries || COPY_KINDS.includes(k), perf = k === "galleryperformers";
  $("image-fields").hidden = k !== "images";
  $("gallery-fields").hidden = !copy;
  $("rating-fields").hidden = k !== "ratings";
  if (k === "ratings") {
    const s = state.settings;
    $("rating-rules").textContent = `From Settings: galleries need ${s.rating_min_pages} rated pages (weight ${s.rating_gallery_weight}),` +
      ` series, performers and studios ${s.rating_min_galleries} rated galleries (weight ${s.rating_owner_weight});` +
      ` boosts: favorite pages ${s.rating_favorite_boost}, O ${s.rating_o_boost}, reading ${s.rating_read_boost}, a favorite itself ${s.rating_self_favorite_boost}.`;
  }
  if (copy) {
    fillScopes();
    $("gallery-filters").hidden = !galleries || $("new-job").scope.value !== "tagged";
    $("gallery-rules").hidden = !galleries;
    $("owner-rules").hidden = galleries;
    $("copy-about").textContent = perf
      ? "Gives each gallery the performers on enough of its tagged images (a lower share than tags, by default). Only adds; the job can be undone."
      : galleries ? "Gives each gallery the tags most of its images share. Only adds; the job can be undone."
      : `Gives each ${ONE[k]} the tags most of its tagged images share. Only adds; the job can be undone.`;
    $("tag-pct-what").textContent = `Copy a ${perf ? "performer" : "tag"} on at least`;
    $("scope-label").textContent = galleries ? "Galleries" : k[0].toUpperCase() + k.slice(1);
    $("apply-label").textContent = perf ? "Add the performers to the galleries" : galleries ? "Add the tags to the galleries" : `Add the tags to the ${k}`;
    $("limit-label").textContent = `Limit (blank = every matching ${galleries ? "gallery" : ONE[k]})`;
  }
  updateEstimate();
}

function setOwnerRules(rules) {
  const f = $("new-job");
  for (const k of ["tag_pct", "min_tagged", "small_pct"]) f.elements["o_" + k].value = rules[k] ?? "";
}

function setGalleryRules(rules) {
  const f = $("new-job");
  for (const k of ["tag_pct", "tagged_pct", "min_tagged"]) f.elements[k].value = rules[k] ?? "";
}

// Choosing a kind: tags and performers jobs on galleries each start from their own defaults.
function kindChanged() {
  if (formGalleries(kind())) setGalleryRules(kind() === "galleryperformers" ? state.defaults.gallery_performer_rules : state.defaults.gallery_rules);
  showKind();
}

// The galleries a gallery job can cover: every gallery with tagged images, or those of one image
// job's images (writing jobs that tagged some).
function fillScopes() {
  const select = $("new-job").scope;
  const was = select.value;
  const k = ["images", "galleryperformers"].includes(kind()) ? "galleries" : kind(), K = k[0].toUpperCase() + k.slice(1);
  const sources = state.jobs.filter((j) => !ownLoop(j) && !isDry(j) && j.status !== "undone" && j.applied);
  select.replaceChildren(el("option", { value: "tagged" }, `${K} with tagged images`),
    ...sources.map((j) => el("option", { value: `job:${j.id}` },
      `${K} of job #${j.id}'s ${fmt(j.applied)} tagged images`)));
  if ([...select.options].some((o) => o.value === was)) select.value = was;
}

// Pick a studio or performer by typing (as in the Library's filters).
function picker(box, label, search) {
  let current = null, matches = [], timer;
  const render = () => {
    if (current) {
      box.replaceChildren(el("span", { class: "pick-chip" }, el("span", { class: "muted small" }, label + ": "), current.name,
        el("button", { type: "button", class: "pick-x", title: `Any ${label.toLowerCase()}`,
          onclick: () => { current = null; render(); updateEstimate(); } }, "×")));
      return;
    }
    const input = el("input", { type: "search", list: "pick-options", placeholder: `${label}…`, class: "picker-input" });
    const pick = () => matches.find((m) => m.name.toLowerCase() === input.value.trim().toLowerCase());
    input.addEventListener("input", (e) => {
      // Taken at once only when picked from the list, not while typing (a name can start with
      // another's): Enter takes an exact match typed in full.
      const chosen = !e.inputType || e.inputType === "insertReplacementText";
      if (chosen && pick()) { current = pick(); render(); updateEstimate(); return; }
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = input.value.trim();
        if (!q) return;
        matches = await api(`${search}?` + new URLSearchParams({ q, limit: 20 })).catch(() => []);
        if (document.activeElement === input) $("pick-options").replaceChildren(...matches.map((m) => el("option", { value: m.name })));
      }, 200);
    });
    input.addEventListener("focus", () => $("pick-options").replaceChildren());
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && pick()) { e.preventDefault(); current = pick(); render(); updateEstimate(); }
    });
    box.replaceChildren(input);
  };
  render();
  return { get: () => current, set(v) { current = v; render(); } };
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
  if (isRating(j)) {
    f.kind.value = "ratings";
    for (const k of RATE_KINDS) f.elements["r_" + k].checked = j.filter.kinds.includes(k);
    f.r_mode.value = j.mode;
    f.r_replace.checked = !!j.filter.replace;
    return showForm(`Settings copied from job #${j.id} (${modeLabel(j)}). Change anything, then start.`);
  }
  if (isCopy(j)) {
    f.kind.value = perfJob(j) ? "galleryperformers" : j.kind;
    fillScopes();
    const scope = j.filter.scope === "job" ? `job:${j.filter.job}` : "tagged";
    f.scope.value = [...f.scope.options].some((o) => o.value === scope) ? scope : "tagged";
    f.g_q.value = j.filter.q || "";
    state.pickers.studio.set(j.filter.studio ? { id: j.filter.studio, name: j.filter.studio_name || j.filter.studio } : null);
    state.pickers.performer.set(j.filter.performer ? { id: j.filter.performer, name: j.filter.performer_name || j.filter.performer } : null);
    f.g_mode.value = j.mode;
    f.max_galleries.value = j.max_images ?? "";
    if (isGalleries(j)) setGalleryRules(j.rules);
    else setOwnerRules(j.rules);
    return showForm(`Settings copied from job #${j.id} (${modeLabel(j)}). Change anything, then start.`);
  }
  f.kind.value = "images";
  setFormGallery(j.filter.gallery ? { id: j.filter.gallery, name: j.filter.gallery_name || j.filter.gallery } : null);
  if (j.filter.mode === "unmarked" && !state.settings.marker_tag) {
    toast("That job used the marker-tag filter, but no marker tag is set in Settings now.", true);
  }
  f.filter_mode.value = j.filter.mode;
  f.q.value = j.filter.q || "";
  if ([...f.model.options].some((o) => o.value === j.model)) f.model.value = j.model;
  f.mode.value = j.mode;
  f.max_images.value = j.max_images ?? "";
  setRules({ ...state.defaults.rules, ...j.rules });
  showForm(`Settings copied from job #${j.id} (${MODE_LABELS[j.mode]}). Change anything, then start.`);
}

// The New job form is a popup: + New job opens it, and starting a job (or Cancel, Esc) closes it.
function openForm() {
  const d = $("new-job-dialog");
  if (!d.open) d.showModal();
  updateEstimate();
}

// Open the New job form with a note on where its settings came from.
function showForm(note) {
  const f = $("new-job");
  showKind();
  setChildren($("based-on"), el("span", {}, note),
    el("button", { type: "button", class: "link", onclick: resetForm }, "Reset to defaults"));
  $("based-on").hidden = false;
  openForm();
  f.classList.remove("flash");
  void f.offsetWidth; // restart the highlight animation
  f.classList.add("flash");
}

// The offer on a finished image job: copy tags, then performers, to its images' galleries, in two
// jobs with the defaults from Settings (as Keep new images tagged does).
async function galleriesFor(j) {
  const t = state.defaults.gallery_rules, p = state.defaults.gallery_performer_rules;
  if (!confirm(`Update the galleries of job #${j.id}'s images? Two jobs write to Stash, one after the other:\n\n` +
      `• tags on at least ${t.tag_pct}% of a gallery's tagged images\n• performers on at least ${p.tag_pct}% of them\n\n` +
      "They only add, and each can be undone. (To see what they'd add first, use Dry run….)")) return;
  const base = { mode: "apply", scope: "job", job: j.id, max_galleries: null };
  try {
    const tags = await api("/api/gallery-jobs", { method: "POST", body: { ...base, rules: { tags: true, performers: false } } });
    await api("/api/gallery-jobs", { method: "POST", body: { ...base, rules: { tags: false, performers: true } } });
    await loadJobs();
    selectJob(tags.id);
  } catch (e) {
    toast(e.message, true);
  }
}

// ...or the New job form, set up for a dry run of the tags job over them.
function galleriesForm(j) {
  const f = $("new-job");
  f.kind.value = "galleries";
  fillScopes();
  f.scope.value = `job:${j.id}`;
  f.g_mode.value = "dry_run";
  f.max_galleries.value = "";
  setGalleryRules(state.defaults.gallery_rules);
  showForm(`The galleries of job #${j.id}'s images. Start with a dry run to see what they'd get, or pick the second mode to add the tags now.`);
}

function resetForm() {
  const was = kind();
  fillForm();
  $("new-job").kind.value = was;
  showKind();
  $("based-on").hidden = true;
  updateEstimate();
}

let estimateTimer;
function updateEstimate() {
  clearTimeout(estimateTimer);
  estimateTimer = setTimeout(async () => {
    const f = $("new-job");
    if (kind() === "ratings") {
      $("estimate").textContent = "The job reads every rated image once (a few seconds), then works out the ratings.";
      return;
    }
    if (kind() !== "images") return galleryEstimate();
    const params = new URLSearchParams({ mode: f.filter_mode.value, q: f.q.value.trim(), per_page: 1, gallery: state.formGallery?.id || "" });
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

async function galleryEstimate() {
  const f = $("new-job");
  const [scope, job] = f.scope.value.split(":");
  const limit = parseInt(f.max_galleries.value, 10);
  const k = formGalleries(kind()) ? "galleries" : kind();
  try {
    if (scope === "job") {
      const res = await api("/api/gallery-jobs/estimate?" + new URLSearchParams({ scope, job }));
      $("estimate").textContent = `Job #${job} tagged ${fmt(res.images)} images; the job looks up their ${k} first.`;
      return;
    }
    if (k !== "galleries") {
      $("estimate").textContent = `Looking for ${k} with tagged images…`;
      const res = await api("/api/owner-jobs/estimate?" + new URLSearchParams({ kind: k, min_tagged: f.o_min_tagged.value }));
      if (kind() !== k) return;  // (changed meanwhile)
      const n = limit > 0 ? Math.min(limit, res.count) : res.count;
      $("estimate").textContent = `${fmt(res.count)} ${k} have enough tagged images to check; this job will check ${fmt(n)}.`;
      return;
    }
    const res = await api("/api/gallery-jobs/estimate?" + new URLSearchParams({
      scope, q: f.g_q.value.trim(), studio: state.pickers.studio.get()?.id || "", performer: state.pickers.performer.get()?.id || "" }));
    const n = limit > 0 ? Math.min(limit, res.galleries) : res.galleries;
    $("estimate").textContent = `${fmt(res.galleries)} galleries hold tagged images; this job will check ${fmt(n)}.`;
  } catch (e) {
    $("estimate").textContent = e.message;
  }
}

function galleryBody() {
  const f = $("new-job");
  const [scope, job] = f.scope.value.split(":");
  const rules = kind() === "galleryperformers" ? { tags: false, performers: true } : { tags: true, performers: false };
  for (const k of ["tag_pct", "tagged_pct", "min_tagged"]) rules[k] = f.elements[k].value;
  const limit = parseInt(f.max_galleries.value, 10);
  const studio = state.pickers.studio.get(), performer = state.pickers.performer.get();
  return {
    mode: f.g_mode.value, scope, job: job ? parseInt(job, 10) : null, rules, max_galleries: limit > 0 ? limit : null,
    ...(scope === "tagged" ? { q: f.g_q.value.trim(), studio: studio?.id, studio_name: studio?.name,
                               performer: performer?.id, performer_name: performer?.name } : {}),
  };
}

function ownerBody() {
  const f = $("new-job");
  const [scope, job] = f.scope.value.split(":");
  const rules = {};
  for (const k of ["tag_pct", "min_tagged", "small_pct"]) rules[k] = f.elements["o_" + k].value;
  const limit = parseInt(f.max_galleries.value, 10);
  return { kind: kind(), mode: f.g_mode.value, scope, job: job ? parseInt(job, 10) : null, rules, limit: limit > 0 ? limit : null };
}

async function submitJob(e) {
  e.preventDefault();
  const f = $("new-job");
  if (kind() === "ratings") {
    const body = { mode: f.r_mode.value, replace: f.r_replace.checked,
                   kinds: RATE_KINDS.filter((k) => f.elements["r_" + k].checked) };
    if (!body.kinds.length) return toast("Pick galleries, series, performers or studios to rate", true);
    if (body.mode !== "dry_run" && !confirm(`This job writes ratings to Stash (a series' to the app): ${body.kinds.join(", ")} with enough rated images get the rating worked out from them` +
        (body.replace ? ", replacing the ratings already there (yours too)." : ", where they have none or the app set the one there. Ratings you set are left alone.") +
        `\n\nUndo job puts back the old ratings. From then on the app keeps its ratings up to date (Settings → Ratings). Start it?`)) return;
    return startJob("/api/rating-jobs", body, "Reading rated images…");
  }
  if (kind() === "studios" || kind() === "performers") {
    const body = ownerBody();
    if (body.mode !== "dry_run") {
      const which = body.scope === "job" ? `the ${body.kind} of job #${body.job}'s images` : `${body.kind} with tagged images`;
      if (!confirm(`This job writes to Stash: it adds tags to ${which}, where at least ${body.rules.tag_pct}% of their tagged images have them.\n\nNothing is removed, and the job can be undone afterwards. Start it?`)) return;
    }
    return startJob("/api/owner-jobs", body, `Starting (the job lists the ${body.kind} first)…`);
  }
  if (formGalleries(kind())) {
    const body = galleryBody();
    if (body.mode !== "dry_run") {
      const which = body.scope === "job" ? `the galleries of job #${body.job}'s images` : "galleries with tagged images";
      if (!confirm(`This job writes to Stash: it adds ${body.rules.performers ? "performers" : "tags"} to ${which}, where at least ${body.rules.tag_pct}% of a gallery's tagged images have them.\n\nNothing is removed, and the job can be undone afterwards. Start it?`)) return;
    }
    return startJob("/api/gallery-jobs", body, "Counting galleries in Stash…");
  }
  const rules = {};
  for (const k of Object.keys(state.defaults.rules)) {
    const input = f.elements[k];
    rules[k] = input.type === "checkbox" ? input.checked : input.value;
  }
  const limit = parseInt(f.max_images.value, 10);
  if (f.mode.value !== "dry_run") {
    const n = limit > 0 ? `up to ${fmt(limit)}` : "all matching";
    const never = [(rules.auto_threshold === "" || rules.characters_only) && "tags", rules.auto_character_threshold === "" && "performers"].filter(Boolean);
    const create = (never.length === 1 && !rules.characters_only ? `It never applies ${never[0]} by itself (they're only queued for review). ` : "") +
      (rules.auto_create_threshold === "" || never.length === 2 ? "Missing tags and performers will not be created."
        : `Missing tags and performers at ≥ ${rules.auto_create_threshold} will be created.`);
    const marker = state.settings.marker_tag ? ` Checked images also get the "${state.settings.marker_tag}" tag.` : "";
    const what = rules.characters_only && never.length === 1
      ? `it adds characters (as performers) and their series to ${n} images (${filterLabel({ mode: f.filter_mode.value, q: f.q.value.trim(), gallery: state.formGallery?.id, gallery_name: state.formGallery?.name })}), and no other tags`
      : never.length === 2 ? `it checks ${n} images (${filterLabel({ mode: f.filter_mode.value, q: f.q.value.trim(), gallery: state.formGallery?.id, gallery_name: state.formGallery?.name })}) and queues them for review instead of applying anything`
      : `it adds tags and performers to ${n} images (${filterLabel({ mode: f.filter_mode.value, q: f.q.value.trim(), gallery: state.formGallery?.id, gallery_name: state.formGallery?.name })})`;
    if (!confirm(`This job writes to Stash: ${what}. ${create}${marker}\n\nNothing is removed, and the job can be undone afterwards. Start it?`)) return;
  }
  const body = {
    mode: f.mode.value, filter_mode: f.filter_mode.value, q: f.q.value, model: f.model.value,
    rules, max_images: limit > 0 ? limit : null,
    ...(state.formGallery ? { gallery: state.formGallery.id, gallery_name: state.formGallery.name } : {}),
  };
  return startJob("/api/jobs", body, "Counting matching images in Stash…");
}

// Starting asks Stash how many images (or galleries) match, which can take a while on a big library:
// lock the form and show that it's working until the job exists.
async function startJob(path, body, working) {
  const f = $("new-job");
  const controls = [...f.elements];
  const wasDisabled = controls.map((c) => c.disabled);
  controls.forEach((c) => (c.disabled = true));
  f.setAttribute("aria-busy", "true");
  $("start-job").replaceChildren(el("span", { class: "spinner" }), "Starting…");
  $("form-msg").textContent = working;
  $("form-msg").classList.add("working");
  try {
    const job = await api(path, { method: "POST", body });
    $("form-msg").textContent = "";
    $("based-on").hidden = true;
    $("new-job-dialog").close();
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
      autoChip(j), el("span", { class: "muted small" }, modeLabel(j))),
    el("div", { class: "muted small" }, `${filterLabel(j.filter, j)} · ${fmt(j.processed)} / ${j.target == null ? "…" : fmt(j.target)}`))));
  fillScopes();
  if (!state.jobs.length) $("jobs").append(el("li", { class: "muted small" }, "No jobs yet."));
  const active = state.jobs.find((j) => ACTIVE.has(j.status));
  $("jobs-hint").textContent = `${state.jobs.length}` + (active ? ` · #${active.id} ${statusText(active)}` : "");
}

// ---------------------------------------------------------------- job view
async function selectJob(id) {
  state.selected = id;
  const picked = state.jobs.find((j) => j.id === id);
  state.tab = picked && ownLoop(picked) ? "applied" : "queued";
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
    if (isRating(j)) {
      if (!confirm(`Put back the ratings job #${j.id} changed, on ${fmt(j.applied)} entries? Any changed again since are left as they are.`)) return;
    } else if (isCopy(j)) {
      const what = perfJob(j) ? "performer" : isGalleries(j) && j.rules.performers ? "tag and performer" : "tag";
      if (!confirm(`Remove every ${what} job #${j.id} added, from ${fmt(j.applied)} ${j.kind}? Tags that were already on a ${ONE[j.kind]} before the job are kept.`)) return;
    } else if (!confirm(`Remove every tag and performer job #${j.id} added, from ${fmt(j.applied + j.skipped)} images? Tags that were already on an image before the job are kept.`)) return;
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

// A job's Activity log. The job view is redrawn every couple of seconds while it runs: the log
// stays open once opened (for any job, until closed), and keeps its place, or follows the end
// when that's where it was.
let logOpen = false;
function activityLog(j) {
  if (!j.log?.length) return null;
  const old = document.querySelector("#job-view .log");
  const atEnd = !old || old.scrollTop + old.clientHeight >= old.scrollHeight - 4;
  const top = old ? old.scrollTop : 0;
  const pre = el("pre", { class: "log" }, j.log.join("\n"));
  const box = el("details", { class: "card", open: logOpen, ontoggle: () => {
    logOpen = box.open;
    if (box.open) pre.scrollTop = pre.scrollHeight;
  } }, el("summary", {}, "Activity log"), pre);
  requestAnimationFrame(() => { pre.scrollTop = atEnd ? pre.scrollHeight : top; });
  return box;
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
  if (isRating(state.job)) return renderRatingJob();
  if (isCopy(state.job)) return renderGalleryJob();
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
    r.characters_only ? "characters and series only" : r.auto_threshold != null ? `existing tags ≥ ${r.auto_threshold}` : "never apply tags",
    r.auto_character_threshold != null ? `performers ≥ ${r.auto_character_threshold}` : "never apply performers",
    r.auto_create_threshold != null ? `create missing ≥ ${r.auto_create_threshold}` : "never create",
    r.review_min_confident && !r.characters_only ? `queue if < ${r.review_min_confident} confident` : null,
    r.gallery_performers ? `performers most of the gallery has${r.gallery_performer_threshold != null ? ` (≥ ${r.gallery_performer_threshold})` : ""}` : null,
    r.no_marker ? "no marker tag" : null,
  ].filter(Boolean).join(" · ");

  const stats = j.stats || {};
  const reasons = Object.entries(stats.reasons || {}).sort((a, b) => b[1] - a[1]);
  const top = Object.entries(stats.top || {}).sort((a, b) => b[1] - a[1]);
  const missing = Object.entries(stats.missing || {}).sort((a, b) => b[1] - a[1]);

  setChildren($("job-view"),
    el("div", { class: "card job-head" },
      el("div", { class: "row" },
        el("h2", { class: "big" }, `Job #${j.id}`), el("span", { class: `jstatus ${j.status}` }, statusText(j)), autoChip(j),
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
    stats.gallery_performers ? el("p", { class: "muted small" },
      `${fmt(stats.gallery_performers)} performers ${isDry(j) ? "would be" : "were"} accepted below the auto threshold because most of their gallery has them.`) : null,
    createdCard(j),
    galleryOffer(j),
    missing.length ? el("p", { class: "muted small" },
      "Missing tags are queued instead of created. ",
      j.waiting ? el("a", { href: `/missing?job=${j.id}` }, "Manage this job's missing tags") : "Manage them on the Missing tags page",
      ": create them in Stash, alias them to existing tags, or hide them. Or set an auto-create threshold.") : null,
    activityLog(j),
    renderResults(j));
}

// After an image job has tagged images: offer to copy the tags up to their galleries.
function galleryOffer(j) {
  if (isDry(j) || !j.applied || !["done", "cancelled"].includes(j.status)) return null;
  const after = state.jobs.filter((x) => isGalleries(x) && x.filter.scope === "job" && x.filter.job === j.id).slice(0, 4);
  const open = (x) => el("a", { href: "#", onclick: (e) => { e.preventDefault(); selectJob(x.id); } },
    `#${x.id} (${copies(x)}${isDry(x) ? ", dry run" : ""})`);
  return el("div", { class: "card gallery-offer row" },
    el("span", {}, after.length
      ? ["Gallery jobs for these images: ", ...after.flatMap((x, i) => [i ? ", " : "", open(x)])]
      : "Copy the tags and performers this job added up to the galleries of its images?"),
    el("div", { class: "spacer" }),
    el("button", { type: "button", title: "Copy them in two jobs (tags, then performers), with the defaults from Settings", onclick: () => galleriesFor(j) },
      after.length ? "Again…" : "Update galleries…"),
    el("button", { type: "button", title: "Set up the New job form for a dry run of copying tags to these galleries", onclick: () => galleriesForm(j) }, "Dry run…"));
}

function renderGalleryJob() {
  const j = state.job;
  const labels = STATUS_LABELS(j);
  const target = j.target || 0;
  const progress = target ? Math.min(1, j.processed / target) : 0;
  const buttons = [];
  if (j.status === "running" || j.status === "pending") buttons.push(el("button", { type: "button", onclick: () => action("pause") }, "Pause"));
  if (j.status === "paused") buttons.push(el("button", { type: "button", class: "primary", onclick: () => action("resume") }, "Resume"));
  if (["running", "pending", "paused"].includes(j.status)) buttons.push(el("button", { type: "button", onclick: () => action("cancel") }, "Cancel"));
  if (["done", "cancelled", "paused"].includes(j.status) && j.failed) buttons.push(el("button", { type: "button", onclick: () => action("retry") }, `Retry ${fmt(j.failed)} failed`));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", title: "Copy this job's settings into the New job form to adjust and start", onclick: () => runAgain(j) }, "Run again…"));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", class: "danger", title: "Remove this job and its results from the app (nothing in Stash changes)", onclick: () => deleteJob(j) }, "Delete"));
  if (!isDry(j) && ["done", "cancelled", "paused", "failed"].includes(j.status)) buttons.push(el("button", { type: "button", class: "danger", onclick: () => action("undo") }, "Undo job"));
  const r = j.rules, noun = j.kind, one = ONE[j.kind], galleries = isGalleries(j);
  const ruleText = galleries
    ? `${perfJob(j) ? "performers" : "tags"} on ≥ ${r.tag_pct}% of a gallery's tagged images · galleries with ≥ ${r.tagged_pct}% of their images tagged (at least ${r.min_tagged})` +
      (perfJob(j) ? "" : r.performers ? " · performers too" : "")
    : `tags on ≥ ${r.tag_pct}% of a ${one}'s tagged images · ${noun} with ≥ ${r.min_tagged} tagged images (or ${r.small_pct}% of theirs, when that's fewer)`;
  const stats = j.stats || {};
  const sorted = (o) => Object.entries(o || {}).sort((a, b) => b[1] - a[1]);
  setChildren($("job-view"),
    el("div", { class: "card job-head" },
      el("div", { class: "row" },
        el("h2", { class: "big" }, `Job #${j.id}`), el("span", { class: `jstatus ${j.status}` }, statusText(j)), autoChip(j),
        j.phase ? el("span", { class: "muted small" }, j.phase) : null,
        el("div", { class: "spacer" }), ...buttons),
      el("div", { class: "muted small" },
        `Copy image ${perfJob(j) ? "performers" : "tags"} to ${noun} · ${isDry(j) ? "dry run (nothing is written to Stash)" : "writes to Stash"} · ${filterLabel(j.filter, j)} · started ${new Date(j.created * 1000).toLocaleString()}`),
      el("div", { class: "muted small" }, "Rules: " + ruleText),
      j.error ? el("div", { class: "err-text" }, j.error) : null,
      stats.undo ? el("div", { class: "muted" }, `Undone ${new Date(stats.undo.at * 1000).toLocaleString()}: removed this job's ${copies(j)} from ${fmt(stats.undo.galleries ?? stats.undo.images)} ${noun}.`) : null,
      el("div", { class: "progress" }, el("span", { style: `width:${progress * 100}%` })),
      el("div", { class: "row small" },
        el("span", {}, `${fmt(j.processed)} of ${j.target == null ? "…" : fmt(target)} ${noun}` + (target ? ` (${pct(j.processed, target)})` : "")),
        el("span", { class: "muted" }, j.rate ? `${j.rate.toFixed(1)} ${noun}/s` : ""),
        el("span", { class: "muted" }, ACTIVE.has(j.status) && j.eta_seconds != null ? `about ${duration(j.eta_seconds)} left` : ""),
        el("span", { class: "muted" }, `running time ${duration(j.run_seconds)}`))),
    el("div", { class: "stats" },
      statBlock(labels.applied, fmt(j.applied), pct(j.applied, j.processed), "ok"),
      statBlock(labels.skipped, fmt(j.skipped), stats.few ? `${fmt(stats.few)} with too few tagged images` : pct(j.skipped, j.processed)),
      statBlock(labels.failed, fmt(j.failed), pct(j.failed, j.processed), j.failed ? "bad" : "")),
    el("div", { class: "batch-columns" },
      perfJob(j) ? null : barList(isDry(j) ? `Tags ${noun} would get most` : "Tags added most", sorted(stats.top), j.applied),
      galleries && r.performers ? barList(isDry(j) ? "Performers galleries would get most" : "Performers added most", sorted(stats.top_performers), j.applied) : null,
      stats.top_removed ? barList(isDry(j) ? "Never-copy tags that would come off most" : "Never-copy tags taken off most", sorted(stats.top_removed), j.applied) : null),
    activityLog(j),
    renderResults(j));
}

async function deleteJob(j) {
  const lines = [`Delete job #${j.id} (${modeLabel(j)}, ${fmt(j.processed)} ${unit(j)}) and its results?`, ""];
  const wrote = !isDry(j) && j.status !== "undone" && (j.applied || (!ownLoop(j) && j.skipped));
  if (wrote) {
    lines.push(isRating(j) ? "It wrote ratings to Stash. They stay, but the job can no longer be undone."
      : `It wrote to Stash. Those tags and performers stay, but the job can no longer be undone: the record of what it added is deleted with it.`);
  }
  if (ownLoop(j)) {
    if (!wrote) lines.push("Nothing in Stash changes.");
    if (!confirm(lines.join("\n"))) return;
    return removeJob(j);
  }
  if (j.waiting) {
    lines.push(`${fmt(j.waiting)} image${j.waiting === 1 ? "" : "s"} still waiting for review will leave the review queue.`);
  }
  if (!wrote && !j.waiting) lines.push("Nothing in Stash changes.");
  if (!confirm(lines.join("\n"))) return;
  return removeJob(j);
}

async function removeJob(j) {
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
  else setChildren($("job-view"), el("div", { class: "empty" }, "No jobs yet. Start one with + New job."));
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
  const tabs = [...(ownLoop(j) ? [] : ["queued"]), "applied", "skipped", "failed", ...(j.stats?.undo ? ["undone"] : [])].map((st) => el("button", {
    type: "button", class: "tab" + (state.tab === st ? " active" : ""),
    onclick: () => { state.tab = st; loadItems(true); },
  }, `${labels[st]} (${fmt(counts[st])})`));
  const box = el("div", { class: "card", id: "results" },
    el("div", { class: "row" }, el("h2", {}, "Results"), el("div", { class: "spacer" }),
      el("button", { type: "button", onclick: () => loadItems(true) }, "Refresh")),
    el("div", { class: "tabs" }, tabs),
    el("div", { class: "results", id: "result-grid" }, state.items.map(isRating(j) ? ratingResult : isGalleries(j) ? galleryResult : isCopy(j) ? ownerResult : resultCard)),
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
      chips.length ? el("div", { class: "chips" }, chips) : it.error ? null
        : it.trimmed && state.job?.stats?.plans_trimmed && it.status !== "failed"
          ? el("span", { class: "muted small", title: "Settings → Storage trims a finished job's plans; Undo job still works" }, "Details trimmed (the job has finished)")
          : el("span", { class: "muted small" }, "No tags to apply")));
}

// Never-copy tags a copy job takes off (with the remove option): ones earlier copy jobs added.
const removedChips = (p) => (p.removed || []).map((x) => chip(x.name, "removed",
  "A never-copy tag an earlier copy job added: taken off (Undo job puts it back)"));

function galleryResult(it) {
  const p = it.plan || {};
  const href = `/library/gallery/${it.image_id}`;
  const share = (x) => `${Math.round(x.share * 100)}%`;
  const chips = [
    ...(p.performers || []).map((x) => chip(`${x.name} ${share(x)}`, "perf added", "Performer, on this share of its tagged images")),
    ...(p.tags || []).map((x) => chip(`${x.name} ${share(x)}`, "added", "On this share of its tagged images")),
    ...removedChips(p),
  ];
  const note = (label, list) => list?.length ? el("div", { class: "muted small" }, `${label}: ${list.map((x) => x.name).join(", ")}`) : null;
  return el("div", { class: "result" },
    el("a", { href, title: "Open the gallery's page" },
      p.cover ? el("img", { src: `/api/image/${p.cover}/file?kind=thumbnail`, loading: "lazy", alt: "" }) : el("span", { class: "result-nocover" })),
    el("div", { class: "result-body" },
      el("div", { class: "row small" }, el("a", { href, class: "result-name" }, p.name || `Gallery #${it.image_id}`),
        el("a", { class: "muted", href: `${state.settings.stash_public_url || state.settings.stash_url}/galleries/${it.image_id}`, target: "_blank", rel: "noopener" }, "Stash ↗")),
      p.images != null ? el("div", { class: "muted small" }, `${fmt(p.tagged)} of ${fmt(p.images)} images tagged`) : null,
      it.error ? el("div", { class: "err-text small" }, it.error) : null,
      it.reasons?.length ? el("ul", { class: "reasons" }, it.reasons.map((r) => el("li", {}, r))) : null,
      chips.length ? el("div", { class: "chips" }, chips) : (it.error || p.few ? null : el("span", { class: "muted small" }, "Nothing new to add")),
      note("Already on it", p.already), note("Left out (never copied)", p.left_out)));
}

// A studio's or performer's result in a copy-tags job.
function ownerResult(it) {
  const p = it.plan || {}, k = state.job.kind, one = ONE[k];
  const href = `/library/${one}/${it.image_id}`;
  const share = (x) => `${Math.round(x.share * 100)}%`;
  const chips = [...(p.tags || []).map((x) => chip(`${x.name} ${share(x)}`, "added", `On this share of its tagged images${p.sampled ? " (sampled)" : ""}`)),
    ...removedChips(p)];
  const note = (label, list) => list?.length ? el("div", { class: "muted small" }, `${label}: ${list.map((x) => x.name).join(", ")}`) : null;
  return el("div", { class: "result" },
    el("a", { href, title: `Open the ${one}'s page` },
      el("img", { src: `/api/library/picture/${one}/${it.image_id}`, loading: "lazy", alt: "", onerror: (e) => e.target.replaceWith(el("span", { class: "result-nocover" })) })),
    el("div", { class: "result-body" },
      el("div", { class: "row small" }, el("a", { href, class: "result-name" }, p.name || `${one} #${it.image_id}`),
        el("a", { class: "muted", href: `${state.settings.stash_public_url || state.settings.stash_url}/${k}/${it.image_id}`, target: "_blank", rel: "noopener" }, "Stash ↗")),
      p.images != null ? el("div", { class: "muted small" }, `${fmt(p.tagged)} of ${fmt(p.images)} images tagged` +
        (p.sampled ? ` · a sample of ${fmt(p.counted)} counted` : "")) : null,
      it.error ? el("div", { class: "err-text small" }, it.error) : null,
      it.reasons?.length ? el("ul", { class: "reasons" }, it.reasons.map((r) => el("li", {}, r))) : null,
      chips.length ? el("div", { class: "chips" }, chips) : (it.error || p.few ? null : el("span", { class: "muted small" }, "Nothing new to add")),
      note("Already on it", p.already), note("Left out (never copied)", p.left_out)));
}

// A rating job: its counts by kind, and each entry's old and new rating with what it came from.
function renderRatingJob() {
  const j = state.job, labels = STATUS_LABELS(j), stats = j.stats || {};
  const target = j.target || 0, progress = target ? Math.min(1, j.processed / target) : 0;
  const buttons = [];
  if (j.status === "running" || j.status === "pending") buttons.push(el("button", { type: "button", onclick: () => action("pause") }, "Pause"));
  if (j.status === "paused") buttons.push(el("button", { type: "button", class: "primary", onclick: () => action("resume") }, "Resume"));
  if (["running", "pending", "paused"].includes(j.status)) buttons.push(el("button", { type: "button", onclick: () => action("cancel") }, "Cancel"));
  if (["done", "cancelled", "paused"].includes(j.status) && j.failed) buttons.push(el("button", { type: "button", onclick: () => action("retry") }, `Retry ${fmt(j.failed)} failed`));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", title: "Copy this job's settings into the New job form to adjust and start", onclick: () => runAgain(j) }, "Run again…"));
  if (!ACTIVE.has(j.status)) buttons.push(el("button", { type: "button", class: "danger", title: "Remove this job and its results from the app (nothing in Stash changes)", onclick: () => deleteJob(j) }, "Delete"));
  if (!isDry(j) && ["done", "cancelled", "paused", "failed"].includes(j.status)) buttons.push(el("button", { type: "button", class: "danger", onclick: () => action("undo") }, "Undo job"));
  const r = j.rules;
  const by = stats.by_kind || {};
  const kindLine = (k) => {
    const b = by[k];
    if (!b) return null;
    const parts = [b.new && `${fmt(b.new)} newly rated`, b.up && `${fmt(b.up)} up`, b.down && `${fmt(b.down)} down`,
      b.same && `${fmt(b.same)} unchanged`, b.yours && `${fmt(b.yours)} rated by you, left alone`].filter(Boolean);
    return el("li", {}, el("strong", {}, k[0].toUpperCase() + k.slice(1) + ": "), parts.join(" · ") || "nothing");
  };
  setChildren($("job-view"),
    el("div", { class: "card job-head" },
      el("div", { class: "row" },
        el("h2", { class: "big" }, `Job #${j.id}`), el("span", { class: `jstatus ${j.status}` }, statusText(j)),
        j.phase ? el("span", { class: "muted small" }, j.phase) : null,
        el("div", { class: "spacer" }), ...buttons),
      el("div", { class: "muted small" },
        `Rate ${filterLabel(j.filter, j)} · ${isDry(j) ? "dry run (nothing is written to Stash)" : "writes to Stash"} · started ${new Date(j.created * 1000).toLocaleString()}`),
      el("div", { class: "muted small" }, `Rules: galleries with ≥ ${r.min_pages} rated pages (weight ${r.gallery_weight}) · series, performers and studios with ≥ ${r.min_galleries} rated galleries (weight ${r.owner_weight})` +
        ` · boosts: favorite pages ${r.favorite_boost}, O ${r.o_boost}, reading ${r.read_boost}` + (r.self_favorite_boost != null ? `, a favorite itself ${r.self_favorite_boost}` : "") + (stats.mean != null ? ` · library average ${stats.mean.toFixed(2)}` : "")),
      j.error ? el("div", { class: "err-text" }, j.error) : null,
      stats.undo ? el("div", { class: "muted" }, `Undone ${new Date(stats.undo.at * 1000).toLocaleString()}: put back ${fmt(stats.undo.put_back)} ratings` +
        (stats.undo.kept ? `; ${fmt(stats.undo.kept)} changed since were left as they were` : "") + ".") : null,
      el("div", { class: "progress" }, el("span", { style: `width:${progress * 100}%` })),
      el("div", { class: "row small" },
        el("span", {}, `${fmt(j.processed)} of ${j.target == null ? "…" : fmt(target)} entries` + (target ? ` (${pct(j.processed, target)})` : "")),
        el("span", { class: "muted" }, `running time ${duration(j.run_seconds)}`))),
    el("div", { class: "stats" },
      statBlock(labels.applied, fmt(j.applied), pct(j.applied, j.processed), "ok"),
      statBlock(labels.skipped, fmt(j.skipped), pct(j.skipped, j.processed)),
      statBlock(labels.failed, fmt(j.failed), pct(j.failed, j.processed), j.failed ? "bad" : "")),
    Object.keys(by).length ? el("div", { class: "card" }, el("ul", { class: "rating-kinds" }, RATE_KINDS.map(kindLine))) : null,
    activityLog(j),
    renderResults(j));
}

const BOOST_NAMES = { favorites: "favorite pages", o: "O count", reading: "times read" };
function ratingResult(it) {
  const p = it.plan || {}, one = p.kind === "series" ? "series" : ONE[p.kind] || "gallery";
  const href = `/library/${one}/${p.id}`;
  const pic = one === "gallery" || one === "series" ? (p.cover ? `/api/image/${p.cover}/file?kind=thumbnail` : "") : `/api/library/picture/${one}/${p.id}`;
  const boosts = Object.entries(p.boosts || {}).map(([k, b]) =>
    k === "favorite" ? `+${b.points.toFixed(2)} as a favorite` : `+${b.points.toFixed(2)} for ${fmt(b.count)} ${BOOST_NAMES[k] || k}`);
  const change = p.old === p.new ? `${r10(p.new)} (unchanged)` : `${r10(p.old)} → ${r10(p.new)}`;
  return el("div", { class: "result" },
    el("a", { href, title: `Open the ${one}'s page` }, pic
      ? el("img", { src: pic, loading: "lazy", alt: "", onerror: (e) => e.target.replaceWith(el("span", { class: "result-nocover" })) })
      : el("span", { class: "result-nocover" })),
    el("div", { class: "result-body" },
      el("div", { class: "row small" }, el("a", { href, class: "result-name" }, p.name || `${one} #${p.id}`),
        el("span", { class: "muted" }, one)),
      el("div", { class: "rating-change" }, change),
      el("div", { class: "muted small" }, `${fmt(p.votes)} ${p.unit || "ratings"} · ${p.average?.toFixed(2)} after mixing in the average (${p.mean?.toFixed(2)})` +
        (boosts.length ? ` · ${boosts.join(", ")}` : "")),
      it.error ? el("div", { class: "err-text small" }, it.error) : null,
      it.reasons?.length ? el("ul", { class: "reasons" }, it.reasons.map((r) => el("li", {}, r))) : null));
}

// ---------------------------------------------------------------- automatic jobs
// Keeping new images tagged (app/keeptagged.py): its settings, saved with the app's settings, and how
// it's going. The fields are filled when the page opens and after saving, never while you edit them.
const AUTO_FIELDS = ["keep_tagged", "keep_tagged_every", "keep_tagged_quiet", "keep_tagged_from", "keep_tagged_until"];
let autoSaved = "";

function autoValues() {
  const f = $("auto-jobs");
  return Object.fromEntries(AUTO_FIELDS.map((n) => [n, f.elements[n].type === "checkbox" ? f.elements[n].checked : f.elements[n].value]));
}

function fillAuto(s) {
  const f = $("auto-jobs");
  for (const n of AUTO_FIELDS) {
    if (f.elements[n].type === "checkbox") f.elements[n].checked = !!s[n];
    else f.elements[n].value = s[n] ?? "";
  }
  autoSaved = JSON.stringify(autoValues());
  autoChanged();
}

function autoChanged() {
  $("auto-parts").classList.toggle("off", !$("auto-jobs").elements.keep_tagged.checked);
  $("auto-save").disabled = JSON.stringify(autoValues()) === autoSaved;
}

async function saveAuto(e) {
  e.preventDefault();
  const v = autoValues();
  $("auto-save").disabled = true;
  try {
    state.settings = await api("/api/settings", { method: "POST", body: {
      ...v, keep_tagged_every: parseInt(v.keep_tagged_every, 10), keep_tagged_quiet: parseInt(v.keep_tagged_quiet, 10) } });
    fillAuto(state.settings);
    toast(v.keep_tagged ? "Saved: automatic jobs are on" : "Saved: automatic jobs are off");
  } catch (err) {
    toast(err.message, true);
    autoChanged();
  }
  loadAutoStatus();
}

function autoNow(k) {
  if (k.paused) return "Paused: not looking for new images";
  if (k.error) return `Couldn't check Stash: ${k.error}`;
  if (k.job) {
    const link = el("a", { href: "#", onclick: (e) => { e.preventDefault(); selectJob(k.job.id); } }, `job #${k.job.id}`);
    return k.job.status === "paused" ? ["Paused: ", link, k.in_window ? "" : ` (until ${k.window[0]})`] : ["Tagging new images: ", link];
  }
  if (k.waiting) return `${fmt(k.waiting)} new image${k.waiting === 1 ? "" : "s"} waiting` +
    (k.in_window ? " (starting once none have arrived for a while)" : ` (from ${k.window[0]})`);
  return k.checked ? "Up to date" : "Starting…";
}

let autoTimer;
async function loadAutoStatus() {
  clearTimeout(autoTimer);
  let k;
  try {
    k = await api("/api/keep-tagged");
  } catch { return; }
  $("auto-hint").textContent = !k.enabled ? "Off" : k.paused ? "Paused" : "On";
  $("auto-status").hidden = $("auto-pause").hidden = !k.enabled;
  if (k.enabled) {
    const week = k.week.jobs ? `This week: ${fmt(k.week.tagged)} tagged` + (k.week.queued ? `, ${fmt(k.week.queued)} for review` : "") : null;
    $("auto-status").replaceChildren(
      el("div", { class: k.error && !k.paused ? "err" : "" }, autoNow(k)),
      el("div", { class: "muted" }, [k.checked ? `Checked ${new Date(k.checked * 1000).toLocaleTimeString()}` : null, week].filter(Boolean).join(" · ")));
    $("auto-pause").textContent = k.paused ? "Resume" : "Pause";
    $("auto-pause").title = k.paused ? "Look for new images again (catching up on any added meanwhile)"
      : "Stop looking for new images for now (a running job carries on)";
    $("auto-pause").onclick = async () => {
      await api("/api/keep-tagged", { method: "POST", body: { paused: !k.paused } }).catch((e) => toast(e.message, true));
      loadAutoStatus();
    };
  }
  autoTimer = setTimeout(loadAutoStatus, 15000);
}

// ---------------------------------------------------------------- collapsible sections
// The sidebar's sections fold away (click the heading); open/closed is remembered.

// ---------------------------------------------------------------- init
async function init() {
  const [settings, defaults, models, status] = await Promise.all([
    api("/api/settings"), api("/api/batch/defaults"), api("/api/models"), api("/api/status").catch(() => ({})),
  ]);
  state.settings = settings;
  state.defaults = defaults;
  state.pickers = { studio: picker($("g-studio"), "Studio", "/api/studios/search"),
                    performer: picker($("g-performer"), "Performer", "/api/performers/search") };
  $("new-job").model.replaceChildren(...models.map((m) => el("option", { value: m.key }, m.label)));
  fillAuto(settings);
  $("auto-jobs").addEventListener("input", autoChanged);
  $("auto-jobs").addEventListener("submit", saveAuto);
  loadAutoStatus();
  const dev = status.device || defaults.device;
  $("device").textContent = dev ? `Model on ${dev}` : "Model not loaded yet";
  $("device").className = "status " + (dev && dev.startsWith("GPU") ? "ok" : "");
  if (defaults.db) $("dbinfo").textContent = `${fmt(defaults.db.predictions)} saved predictions · ${(defaults.db.bytes / 1e6).toFixed(1)} MB`;
  const f = $("new-job");
  await loadJobs();
  fillForm();
  f.addEventListener("submit", submitJob);
  for (const name of ["filter_mode", "q", "max_images", "g_q", "max_galleries", "o_min_tagged"]) f.elements[name].addEventListener("input", updateEstimate);
  f.kind.addEventListener("change", kindChanged);
  $("new-job-open").addEventListener("click", () => openForm());
  $("auto-open").addEventListener("click", () => $("auto-dialog").showModal());
  $("auto-close").addEventListener("click", () => $("auto-dialog").close());
  // Closed without saving (×, Esc): back to the saved values.
  $("auto-dialog").addEventListener("close", () => fillAuto(state.settings));
  $("new-job-close").addEventListener("click", () => $("new-job-dialog").close());
  $("new-job-cancel").addEventListener("click", () => $("new-job-dialog").close());
  f.scope.addEventListener("change", showKind);
  addFolderButton(f.elements.q);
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
