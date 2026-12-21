"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  settings: null,
  list: { page: 1, perPage: 30, count: 0, images: [], seed: null }, // seed: of the random order
  done: new Set(),        // image ids saved this session
  sel: [],                // selected images (1 = single mode, 2+ = multi mode)
  anchor: -1,             // list index Shift+click ranges start from
  work: null,             // { images: Map id -> image, preds: Map id -> predictions, errors: Map id -> msg }
  manual: new Map(),      // item key -> bool (user overrides of the suggestion ticks)
  removed: new Set(),     // "tag:<id>" / "performer:<id>" to remove from the selection
  extra: [],              // manually added items (see pending)
  threshold: 0.35,
  token: 0,               // bumps whenever the selection/model changes, to drop stale results
  organizedInitial: false,
  rating: { initial: null, value: null }, // rating100 (0-100), null = none, "mixed" = differs across the selection
};
const predCache = new Map(); // `${model}:${id}` -> { image, predictions }

// ---------------------------------------------------------------- helpers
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
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : Math.max(3000, msg.length * 60));
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) e.append(c);
  return e;
}

async function pool(items, size, fn) {
  const queue = [...items];
  await Promise.all(Array.from({ length: Math.min(size, queue.length) }, async () => {
    while (queue.length) await fn(queue.shift());
  }));
}

// Identifies a suggestion / pending item: "tag:12", "performer:7", "tag:new:long hair".
const itemKey = (kind, id, name) => `${kind}:${id || "new:" + name.toLowerCase()}`;
const predKey = (p) => itemKey(p.kind, p.match_id, p.display);
const fileUrl = (img, kind) => `/api/image/${img.id}/file?kind=${kind}`;
// Where the browser opens Stash (the app itself may reach it at another address, e.g. in Docker).
const stashLink = () => state.settings.stash_public_url || state.settings.stash_url;
const isMulti = () => state.sel.length > 1;

// ---------------------------------------------------------------- status/settings
async function checkStatus() {
  const s = $("status");
  try {
    const st = await api("/api/status");
    s.textContent = st.ok ? `Stash ${st.version}` : "Not connected";
    s.className = "status " + (st.ok ? "ok" : "err");
    s.title = st.ok ? st.url : st.error;
    return st.ok;
  } catch (e) {
    s.textContent = "Server error";
    s.className = "status err";
    s.title = e.message;
    return false;
  }
}

async function loadSettings() {
  state.settings = await api("/api/settings");
  applyBlur(state.settings.blur_images);
  state.threshold = state.settings.threshold;
  $("threshold").value = state.threshold;
  $("threshold-val").textContent = state.threshold.toFixed(2);
  $("model").value = state.settings.model;
  // The "without marker tag" filter only exists when a marker tag is set.
  const opt = $("mode-unmarked");
  const marker = state.settings.marker_tag;
  opt.hidden = opt.disabled = !marker;
  opt.textContent = marker ? `Without the "${marker}" tag` : "Without the marker tag";
  if (!marker && $("mode").value === "unmarked") $("mode").value = "untagged";
}

// In review, the first choice follows the job that queued each image: its model (the default model
// if that one is no longer offered). The server answers which model it used.
const JOB_MODEL = "";
async function loadModels() {
  const models = await api("/api/models");
  state.modelLabels = Object.fromEntries(models.map((m) => [m.key, m.label]));
  $("model").replaceChildren(el("option", { value: JOB_MODEL, id: "model-job", hidden: true }, "Each image's job model"),
    ...models.map((m) => el("option", { value: m.key }, m.label)));
}

// Following the job's model: which model the suggestions came from (and if the job only looked
// for characters and series, that only those are shown).
function jobModelNote(work) {
  if (!(isReview() && $("model").value === JOB_MODEL)) return "";
  const used = [...new Set(work.models.values())];
  const name = (k) => (state.modelLabels?.[k] || k).replace(/ \(.*\)$/, "");
  const chars = [...work.review.values()].some((r) => r.characters_only);
  return ` · ${used.length === 1 ? name(used[0]) : `${used.length} models`}` + (chars ? " (characters and series only)" : "");
}

// Entering review picks the job's model; leaving it goes back to the default model.
function showModelChoice() {
  const review = isReview();
  $("model-job").hidden = $("model-job").disabled = !review;
  if (review === state.reviewModel) return;
  state.reviewModel = review;
  if (review) $("model").value = JOB_MODEL;
  else if ($("model").value === JOB_MODEL) $("model").value = state.settings?.model || $("model").options[1]?.value;
}

// ---------------------------------------------------------------- image list
// The Batch page starts from whatever list is shown here (the link in the navigation bar).
function updateBatchLink() {
  $("nav-batch").href = "/batch?" + new URLSearchParams({ mode: $("mode").value, q: $("search").value.trim() });
}

const isReview = () => $("mode").value === "review";
const MODE_NAMES = { dry_run: "dry run", auto_review: "auto-apply + review", auto_only: "auto-apply only" };

// The review queue: images batch jobs queued, waiting until they are saved here.
async function loadReviewJobs(wanted) {
  const sel = $("review-job");
  let data;
  try {
    data = await api("/api/review/jobs");
  } catch {
    data = { all: 0, jobs: [] };
  }
  const keep = wanted ?? sel.value;
  sel.replaceChildren(
    el("option", { value: "" }, `All jobs (${data.all.toLocaleString()} waiting)`),
    ...data.jobs.map((j) => el("option", { value: String(j.id) },
      `Job #${j.id} · ${MODE_NAMES[j.mode] || j.mode} · ${j.waiting.toLocaleString()} waiting`)));
  if ([...sel.options].some((o) => o.value === String(keep ?? ""))) sel.value = String(keep ?? "");
  state.reviewJobs = data;
  updateReviewLabel();
}

// "Review queue (N)" counts the queue picked next to it: one job's (dry runs too) or All jobs'.
function updateReviewLabel() {
  const data = state.reviewJobs || { all: 0, jobs: [] };
  const job = data.jobs.find((j) => String(j.id) === $("review-job").value);
  $("mode-review").textContent = `Review queue (${(job ? job.waiting : data.all).toLocaleString()})`;
}

// What a re-check request started (POST /api/review/recheck), in words.
function recheckMessage(res) {
  const jobs = res.started.length;
  const left = res.skipped.map((s) => `job #${s.id} ${s.reason}`).join("; ");
  const msg = jobs
    ? `Re-checking ${res.images.toLocaleString()} images in ${jobs} job${jobs === 1 ? "" : "s"}: progress is on the Batch page.`
    : "Nothing to re-check.";
  return msg + (left ? ` Left out: ${left}.` : "");
}

async function recheckQueue() {
  const job = $("review-job").value;
  const scope = job ? `job #${job}'s review queue` : "the review queue of every job";
  if (!confirm(`Re-check ${scope} against Stash as it is now (tags and aliases you've added, Never suggest, Tag accuracy rules), with each job's own rules?\n\n` +
    "Images that now pass are written to Stash by their job (Undo job removes them too; dry runs write nothing). " +
    "The others stay queued with up-to-date reasons. An image waiting in several jobs is re-checked by the newest. Running jobs are left out.")) return;
  try {
    const res = await api("/api/review/recheck", { method: "POST", body: job ? { job: parseInt(job, 10) } : {} });
    toast(recheckMessage(res), !res.started.length && res.skipped.length > 0);
  } catch (e) {
    toast(e.message, true);
  }
}

// /tagging?mode=review&gallery=12 or ?mode=all&gallery=12 (a gallery's page in the Library): only
// that gallery's images (waiting ones, in review), shown as a chip that × removes.
function showReviewGallery() {
  const g = state.reviewGallery;
  $("review-gallery").hidden = !g;
  if (!g) return $("review-gallery").replaceChildren();
  $("review-gallery").replaceChildren(el("span", { class: "pick-chip", title: "Only this gallery's images" },
    el("span", { class: "muted small" }, "Gallery: "), g.name,
    el("button", { type: "button", class: "pick-x", title: "Every gallery", onclick: () => {
      state.reviewGallery = null;
      showReviewGallery();
      state.list.page = 1;
      loadList();
    } }, "×")));
}

function updateListControls() {
  const review = isReview();
  showModelChoice();
  $("review-row").hidden = !review;
  $("review-gallery").hidden = !state.reviewGallery;
  // The queue is listed in image-id order from the app's database: no search or sort.
  const why = "Not available for the review queue: it is listed in image-id order from the app's database";
  for (const id of ["search", "sort", "direction"]) {
    $(id).disabled = review;
    $(id).title = review ? why : "";
  }
  $("shuffle").hidden = review || $("sort").value !== "random";
  if (!review) setDirection($("direction").value); // its own tooltip back
  $("search").placeholder = review ? "Search isn't available for the review queue" : "Search path / title…";
}

// What the list's images (and total) depend on.
function filterParams() {
  return {
    mode: $("mode").value,
    q: $("search").value.trim(),
    ...(isReview() && $("review-job").value ? { job: $("review-job").value } : {}),
    ...(state.reviewGallery ? { gallery: state.reviewGallery.id } : {}),
  };
}

// Random order uses a seed (Stash's "random_<seed>" sort), so it stays the same from page to page
// and across visits until you shuffle.
const newSeed = () => Math.floor(Math.random() * 1e8);

function sortParam() {
  if ($("sort").value !== "random") return $("sort").value;
  state.list.seed ??= newSeed();
  return `random_${state.list.seed}`;
}

function listParams(page = state.list.page) {
  return new URLSearchParams({
    page, per_page: state.list.perPage, ...filterParams(),
    sort: sortParam(), direction: $("direction").value,
    with_count: "false", // the total comes separately (see ensureCount): it's the slow half
  });
}

const filterKey = () => JSON.stringify(filterParams());
const pageKey = () => JSON.stringify([filterParams(), sortParam(), $("direction").value, state.list.perPage]);
const PER_PAGE_CHOICES = [30, 60, 100];

// The list filters (and page) are remembered across refreshes and visits to the Batch page.
const LIST_PREFS_KEY = "boorutagger.list";

function saveListPrefs() {
  try {
    localStorage.setItem(LIST_PREFS_KEY, JSON.stringify({
      mode: $("mode").value, q: $("search").value, sort: $("sort").value,
      direction: $("direction").value, page: state.list.page, reviewJob: $("review-job").value,
      perPage: state.list.perPage, seed: state.list.seed,
    }));
  } catch { /* storage unavailable (private mode): just don't remember */ }
}

// Sort direction is a toggle button: ↓ descending, ↑ ascending (its value is DESC / ASC).
function setDirection(dir) {
  const btn = $("direction");
  const asc = dir === "ASC";
  btn.value = asc ? "ASC" : "DESC";
  btn.textContent = asc ? "↑" : "↓";
  btn.title = asc ? "Ascending: click for descending" : "Descending: click for ascending";
  btn.setAttribute("aria-label", asc ? "Sort ascending" : "Sort descending");
}

function restoreListPrefs() {
  let prefs;
  try {
    prefs = JSON.parse(localStorage.getItem(LIST_PREFS_KEY) || "null");
  } catch { prefs = null; }
  if (!prefs) return;
  // Only accept values the dropdowns still offer.
  for (const [id, value] of [["mode", prefs.mode], ["sort", prefs.sort]]) {
    if ([...$(id).options].some((o) => o.value === value)) $(id).value = value;
  }
  if (prefs.direction === "ASC" || prefs.direction === "DESC") setDirection(prefs.direction);
  if (typeof prefs.q === "string") $("search").value = prefs.q;
  if (typeof prefs.reviewJob === "string") state.wantedReviewJob = prefs.reviewJob;
  if (Number.isInteger(prefs.page) && prefs.page > 0) state.list.page = prefs.page;
  if (PER_PAGE_CHOICES.includes(prefs.perPage)) state.list.perPage = prefs.perPage;
  if (Number.isInteger(prefs.seed) && prefs.seed >= 0) state.list.seed = prefs.seed;
  $("per-page").value = String(state.list.perPage);
}

// ---------------------------------------------------------------- list loading
// A page of images is fetched without its total: counting every match is the slow half of the
// query in Stash. The total is fetched alongside (see ensureCount), kept for a minute per filter,
// and lowered as saved images leave a filtered list. Meanwhile the next page is loaded in the
// background (see loadAhead), so moving on to it is instant. Within a minute of being loaded it's
// used as it is; older, it's shown at once and checked with Stash, which replaces it if it changed.
const COUNT_TTL = 60_000;
const AHEAD_FRESH = 60_000;
const countCache = new Map(); // filterKey -> { count, at, pending }
let listToken = 0;
let ahead = null; // { key, after (page it follows), images | null, at (when loaded) }

function firstUndone() {
  return state.list.images.findIndex((img) => !state.done.has(img.id));
}

// Is there a page after this one? Unknown total: a full page suggests so.
function hasMorePages() {
  const { page, perPage, count, images } = state.list;
  return count != null ? page * perPage < count : images.length >= perPage;
}

async function fetchPage(page) {
  const res = await api("/api/images?" + listParams(page));
  if (res.count != null) countCache.set(filterKey(), { count: res.count, at: Date.now() }); // the review queue counts for free
  return res.images;
}

// The list's total, from the cache or Stash. Shown as soon as it's known.
function ensureCount() {
  const key = filterKey();
  const hit = countCache.get(key);
  state.list.count = hit && hit.count != null ? hit.count : null;
  if (hit && (hit.pending || Date.now() - hit.at < COUNT_TTL)) return hit.pending || Promise.resolve(hit.count);
  const pending = api("/api/images/count?" + new URLSearchParams(filterParams()))
    .then((res) => {
      countCache.set(key, { count: res.count, at: Date.now() });
      if (filterKey() === key) {
        state.list.count = res.count;
        renderCounts();
      }
      return res.count;
    })
    .catch(() => {
      if (countCache.get(key)?.pending === pending) countCache.delete(key);
      if (filterKey() === key && state.list.count == null) {
        $("count").replaceChildren("Couldn't count the images in this list");
        $("page-total").textContent = "/ ?";
      }
      return null;
    });
  countCache.set(key, { count: hit?.count ?? null, at: hit?.at ?? 0, pending });
  return pending;
}

// Saved images that no longer match a filtered list leave the total.
function stillListed(img) {
  switch ($("mode").value) {
    case "untagged": return img.tags.length === 0;
    case "unorganized": return !img.organized;
    case "unmarked": {
      const marker = (state.settings?.marker_tag || "").toLowerCase();
      return !img.tags.some((t) => t.name.toLowerCase() === marker);
    }
    case "review": return false; // saving takes it out of the queue
    default: return true;
  }
}

function countSaved(images) {
  const gone = images.filter((img) => !stillListed(img)).length;
  if (!gone) return;
  const hit = countCache.get(filterKey());
  if (hit && hit.count != null) hit.count = Math.max(0, hit.count - gone);
  if (state.list.count != null) state.list.count = Math.max(0, state.list.count - gone);
  renderCounts();
}

// Load the page after this one in the background (not for "Date updated", which saving changes;
// random order is seeded, so it stays put).
function loadAhead(token) {
  ahead = null;
  if (isReview() || $("sort").value === "updated_at" || !hasMorePages()) return;
  const mine = { key: pageKey(), after: state.list.page, images: null };
  ahead = mine;
  setTimeout(async () => { // let the selected image's own requests go first
    if (token !== listToken || ahead !== mine) return;
    try {
      const images = await fetchPage(mine.after + 1);
      if (ahead !== mine) return;
      mine.images = images;
      mine.at = Date.now();
      for (const img of images.slice(0, 12)) new Image().src = fileUrl(img, "thumbnail"); // warm the browser cache
    } catch {
      if (ahead === mine) ahead = null; // just load it normally later
    }
  }, 800);
}

// The page after this one, from the page loaded ahead: { images, fresh } or null if unusable.
// stayOnPage: saved images left a filtered list, so the same page number now holds what's still
// listed here, then the images that moved up from the next page.
function previewOfNext(stayOnPage) {
  if (!ahead || !ahead.images || ahead.key !== pageKey() || ahead.after !== state.list.page) return null;
  const keep = stayOnPage ? state.list.images.filter(stillListed) : [];
  const ids = new Set(keep.map((img) => img.id));
  const images = [...keep, ...ahead.images.filter((img) => !ids.has(img.id))].slice(0, state.list.perPage);
  if (!images.length) return null;
  return { images, fresh: Date.now() - ahead.at < AHEAD_FRESH };
}

// Have images on this page left a filtered list since it loaded? Then the next page number's
// contents have moved up by an amount only Stash knows.
const pageShifted = () => state.list.images.some((img) => state.done.has(img.id) && !stillListed(img));

// preview: { images, fresh } to show at once (see previewOfNext); a fresh one isn't asked for again.
async function loadList(selectFirst = false, preview = null) {
  updateListControls();
  updateBatchLink();
  saveListPrefs();
  const token = ++listToken;
  ahead = null;
  state.anchor = -1;
  ensureCount();
  if (preview) {
    state.list.images = preview.images;
    renderList();
    if (selectFirst) {
      const i = firstUndone();
      if (i >= 0) clickThumb(i);
      else preview = null; // nothing left to tag here: the real page decides (and may move on)
    }
    if (preview?.fresh) {
      loadAhead(token);
      return;
    }
  } else {
    $("grid").replaceChildren(el("div", { class: "muted" }, el("span", { class: "spinner" }), " Loading…"));
    renderCounts();
  }
  let images;
  try {
    images = await fetchPage(state.list.page);
  } catch (e) {
    if (token !== listToken) return;
    if (preview) toast("Couldn't check this page with Stash: " + e.message, true);
    else {
      $("grid").replaceChildren(el("div", { class: "muted" }, e.message));
      state.list.images = [];
    }
    return;
  }
  if (token !== listToken) return; // a newer load (filter change, page jump) took over
  // A remembered page can be past the end once the list has shrunk: go to the last page.
  if (!images.length && state.list.page > 1) {
    const count = await ensureCount();
    if (token !== listToken) return;
    const lastPage = Math.max(1, Math.ceil((count ?? 0) / state.list.perPage));
    if (state.list.page > lastPage) {
      state.list.page = lastPage;
      return loadList(selectFirst);
    }
  }
  const before = state.list.images.map((img) => img.id).join();
  state.list.images = images;
  if (preview) {
    // Stash's answer replaces the preview; usually they're the same and nothing visibly changes.
    if (images.map((img) => img.id).join() !== before) renderList();
  } else {
    renderList();
    if (selectFirst) {
      const i = firstUndone();
      if (i >= 0) clickThumb(i);
      else if (hasMorePages()) {
        state.list.page++;
        return loadList(true);
      } else toast("No more images in this list 🎉");
    }
  }
  loadAhead(token);
}

// Go to a page (clamped to the list); a non-number just restores the current page number.
function goToPage(n) {
  const known = state.list.count != null;
  if (n === Infinity && !known) return; // "last page" needs the total
  const pages = known ? Math.max(1, Math.ceil(state.list.count / state.list.perPage)) : Infinity;
  if (!Number.isFinite(n) && n !== Infinity) {
    $("page-input").value = state.list.page;
    return;
  }
  const page = Math.min(pages, Math.max(1, n === Infinity ? pages : Math.floor(n)));
  $("page-input").value = page;
  if (page === state.list.page) return;
  const preview = page === state.list.page + 1 && !pageShifted() ? previewOfNext(false) : null;
  state.list.page = page;
  loadList(false, preview);
}

// The total and the pager (the total may still be on its way: shown as "…").
function renderCounts() {
  const { page, perPage, count } = state.list;
  const known = count != null;
  const pages = known ? Math.max(1, Math.ceil(count / perPage)) : null;
  const sel = isMulti() ? ` · ${state.sel.length} selected` : "";
  if (known) $("count").replaceChildren(`${count.toLocaleString()} image${count === 1 ? "" : "s"}${sel}`);
  else $("count").replaceChildren(el("span", { class: "spinner", title: "Counting the images in this list…" }), ` counting images…${sel}`);
  const input = $("page-input");
  if (known) input.max = pages;
  else input.removeAttribute("max");
  if (document.activeElement !== input) input.value = page;
  input.style.width = `${String(pages ?? page).length + 3}ch`;
  $("page-total").textContent = known ? `/ ${pages.toLocaleString()}` : "/ …";
  $("first-page").disabled = $("prev-page").disabled = page <= 1;
  $("next-page").disabled = !hasMorePages();
  $("last-page").disabled = !known || page >= pages;
}

function renderList() {
  const { images } = state.list;
  renderCounts();
  const selected = new Set(state.sel.map((i) => i.id));
  $("grid").replaceChildren(
    ...images.map((img, i) =>
      el("div", {
          class: "thumb" + (selected.has(img.id) ? (isMulti() ? " selected" : " active") : "") +
                 (state.done.has(img.id) ? " done" : ""),
          title: img.title, onclick: (e) => clickThumb(i, e),
        },
        el("img", { src: fileUrl(img, "thumbnail"), loading: "lazy", alt: "" }),
        img.tags.length ? el("span", { class: "badge" }, img.tags.length) : null)
    )
  );
  if (!images.length) $("grid").append(el("div", { class: "muted" }, "No images match."));
  // Keep the selected image in view (Save & next, arrow keys, a new page); only scrolls if it's
  // out of view. Not with several selected: those were just clicked.
  $("grid").querySelector(".thumb.active")?.scrollIntoView({ block: "nearest" });
}

// ---------------------------------------------------------------- selection
function clickThumb(i, e = {}) {
  const img = state.list.images[i];
  if (!img) return;
  const additive = e.ctrlKey || e.metaKey;
  let sel;
  if (e.shiftKey && state.anchor >= 0) {
    const [a, b] = [Math.min(state.anchor, i), Math.max(state.anchor, i)];
    const range = state.list.images.slice(a, b + 1);
    sel = additive ? [...state.sel, ...range] : range;
  } else if (additive) {
    sel = state.sel.some((s) => s.id === img.id) ? state.sel.filter((s) => s.id !== img.id) : [...state.sel, img];
    state.anchor = i;
  } else {
    sel = [img];
    state.anchor = i;
  }
  select(sel, additive || e.shiftKey);
}

// Change the selection. keepChoices keeps the user's ticks/removals (Ctrl/Shift edits).
function select(images, keepChoices = false) {
  const order = new Map(state.list.images.map((img, i) => [img.id, i]));
  const seen = new Set();
  state.sel = images.filter((img) => !seen.has(img.id) && seen.add(img.id))
    .sort((a, b) => (order.get(a.id) ?? 1e9) - (order.get(b.id) ?? 1e9));
  if (!keepChoices) {
    state.manual.clear();
    state.removed.clear();
    state.extra = [];
  }
  renderList();
  if (!state.sel.length) {
    state.work = null;
    $("editor").hidden = true;
    $("empty").hidden = false;
    stopVideo();
    return;
  }
  $("empty").hidden = true;
  $("editor").hidden = false;
  // Another image (or set of them): the tags panel starts from its top again.
  const key = state.sel.map((img) => img.id).join(",");
  if (key !== state.selKey) document.querySelector("#editor .tags").scrollTop = 0;
  state.selKey = key;
  state.work = { images: new Map(state.sel.map((img) => [img.id, img])), preds: new Map(), errors: new Map(), review: new Map(), models: new Map() };
  const all = state.sel;
  const organized = all.every((img) => img.organized) || state.settings.mark_organized;
  $("organized").checked = state.organizedInitial = organized;
  const ratings = new Set(all.map((img) => img.rating100 ?? null));
  const r = ratings.size === 1 ? [...ratings][0] : "mixed";
  state.rating = { initial: r, value: r };
  renderRating();
  $("save-summary").textContent = "";
  $("save").textContent = isMulti() ? `Save ${all.length} & next` : "Save & next";
  renderViewer();
  runPredictions(false);
}

// Under the title: the file's folder (the file name is the title) and the galleries it's in, linking
// to their pages in the Library.
function renderPlace(img) {
  const path = (img.path || "").replace(/[\\/][^\\/]*$/, "");
  const pathEl = $("img-path");
  pathEl.replaceChildren(path ? document.createElement("bdi") : "");
  if (path) pathEl.firstChild.textContent = path;
  pathEl.title = img.path ? `${img.path}\nClick to copy` : "";
  pathEl.onclick = img.path ? () => navigator.clipboard.writeText(img.path).then(() => toast("Path copied"), () => {}) : null;
  const gal = img.galleries || [];
  $("img-galleries").replaceChildren(...(gal.length ? [gal.length === 1 ? "Gallery: " : "Galleries: ",
    ...gal.flatMap((g, i) => {
      const a = document.createElement("a");
      a.href = `/library/gallery/${g.id}`; // its page in the Library, in a new tab (this one keeps its place)
      a.target = "_blank";
      a.rel = "noopener";
      a.title = (g.path ? `${g.path}\n` : "") + "Open in the Library (new tab)";
      a.textContent = g.name + " ↗";
      return i ? [", ", a] : [a];
    })] : []));
}

function renderViewer() {
  const multi = isMulti();
  $("single-view").hidden = multi;
  $("multi-view").hidden = !multi;
  if (!multi) {
    const img = state.sel[0];
    showPreview(img);
    $("img-title").textContent = img.title || `Image ${img.id}`;
    $("img-info").textContent = [img.width && `${img.width}×${img.height}`, img.is_clip && "clip: tags are suggested from its thumbnail"].filter(Boolean).join(" · ");
    $("img-link").href = `${stashLink()}/images/${img.id}`;
    renderPlace(img);
    return;
  }
  stopVideo();
  $("multi-title").textContent = `${state.sel.length} images selected`;
  buildTiles();
}

// Tiles are built once per selection; updateTiles() only refreshes their status badges,
// so images are not reloaded every time a prediction finishes.
function buildTiles() {
  $("tiles").replaceChildren(...state.sel.map((img) => el("div", {
      class: "tile", "data-id": img.id,
      title: `${img.title}\nClick to open on its own`,
      onclick: () => { const i = state.list.images.findIndex((x) => x.id === img.id); if (i >= 0) state.anchor = i; select([img]); },
    },
    el("img", { src: fileUrl(img, "thumbnail"), alt: "", "data-kind": "thumbnail" }),
    el("span", { class: "tile-state" }),
    el("button", {
      class: "tile-x", type: "button", title: "Remove from selection",
      onclick: (e) => { e.stopPropagation(); select(state.sel.filter((s) => s.id !== img.id), true); },
    }, "×"))));
  layoutTiles();
  updateTiles();
}

function updateTiles() {
  if (!isMulti() || !state.work) return;
  for (const tile of $("tiles").children) {
    const id = tile.dataset.id;
    const img = state.work.images.get(id);
    if (!img) continue;
    const err = state.work.errors.get(id);
    const badge = tile.querySelector(".tile-state");
    badge.className = "tile-state" + (err ? " err" : "");
    badge.title = err || "";
    if (err) badge.textContent = "failed";
    else if (state.work.preds.has(id)) badge.textContent = img.is_clip ? "clip" : `${img.width || "?"}×${img.height || "?"}`;
    else badge.replaceChildren(el("span", { class: "spinner" }));
    tile.classList.toggle("done", state.done.has(id));
  }
}

const TILE_GAP = 8;   // keep in sync with .tiles gap
const MIN_TILE = 120; // below this, stop shrinking and scroll instead

// Pick the column count that shows the most total image area (each image is
// letterboxed into its cell with its own aspect ratio), filling the whole area.
function bestLayout(W, H, imgs) {
  let best = null;
  for (let c = 1; c <= imgs.length; c++) {
    const r = Math.ceil(imgs.length / c);
    const cw = (W - TILE_GAP * (c - 1)) / c;
    const ch = (H - TILE_GAP * (r - 1)) / r;
    if (cw <= 0 || ch <= 0) continue;
    let area = 0;
    for (const img of imgs) {
      const a = img.width && img.height ? img.width / img.height : 1;
      const w = Math.min(cw, ch * a);
      area += w * (w / a);
    }
    if (!best || area > best.area) best = { c, cw, ch, area, scroll: false };
  }
  if (!best || Math.min(best.cw, best.ch) < MIN_TILE) {
    const c = Math.max(1, Math.floor((W + TILE_GAP) / (MIN_TILE + TILE_GAP)));
    const cw = (W - TILE_GAP * (c - 1)) / c;
    return { c, cw, ch: cw, scroll: true };
  }
  return best;
}

function layoutTiles() {
  const box = $("tiles");
  if (!isMulti() || !box.children.length) return;
  const W = box.clientWidth, H = box.clientHeight;
  if (!W || !H) return;
  const L = bestLayout(W, H, state.sel);
  box.style.gridTemplateColumns = `repeat(${L.c}, minmax(0, 1fr))`;
  box.style.gridAutoRows = `${Math.floor(L.ch)}px`;
  box.style.overflowY = L.scroll ? "auto" : "hidden";
  // Stash thumbnails are small: switch big tiles to the full image (never back, to avoid reloads).
  const big = Math.max(L.cw, L.ch) * (window.devicePixelRatio || 1) > 640;
  if (!big) return;
  for (const tile of box.children) {
    const img = state.work?.images.get(tile.dataset.id);
    const pic = tile.querySelector("img");
    if (img && !img.is_clip && pic.dataset.kind === "thumbnail") {
      pic.dataset.kind = "image";
      pic.src = fileUrl(img, "image");
    }
  }
}

function stopVideo() {
  const vid = $("preview-video");
  if (!vid.getAttribute("src")) return;
  vid.pause();
  vid.removeAttribute("src");
  vid.removeAttribute("poster");
  vid.load(); // stop downloading the previous clip
}

// Clips (mp4/webm) play as a looping video; the model still tags their thumbnail.
function showPreview(img) {
  const pic = $("preview"), vid = $("preview-video");
  if (img.is_clip) {
    pic.hidden = true;
    pic.removeAttribute("src");
    vid.hidden = false;
    vid.poster = fileUrl(img, "thumbnail");
    vid.src = fileUrl(img, "image");
  } else {
    stopVideo();
    vid.hidden = true;
    pic.hidden = false;
    pic.src = fileUrl(img, "image");
  }
}

// ---------------------------------------------------------------- predictions
async function fetchPrediction(img, refresh) {
  const reviewJob = isReview() && $("review-job").value ? parseInt($("review-job").value, 10) : null;
  const follow = isReview() && $("model").value === JOB_MODEL;
  const model = follow ? null : $("model").value;
  const key = follow ? `job${reviewJob ?? ""}:${img.id}` : `${model}:${img.id}`;
  if (!refresh && predCache.has(key)) return predCache.get(key);
  const res = await api(`/api/image/${img.id}/predict`, { method: "POST", body: { model, refresh, review_job: reviewJob, follow_job: follow } });
  predCache.set(key, res);
  if (predCache.size > 400) predCache.delete(predCache.keys().next().value);
  return res;
}

async function runPredictions(refresh) {
  const token = ++state.token;
  const work = state.work;
  const total = state.sel.length;
  const progress = () => {
    const n = work.preds.size + work.errors.size;
    if (n < total) {
      $("pred-status").replaceChildren(el("span", { class: "spinner" }),
        total > 1 ? ` Analysing ${n}/${total} images…` : " Running model (first run downloads it)…");
    }
  };
  $("save").disabled = true;
  progress();
  renderTags();
  await pool(state.sel, 3, async (img) => {
    try {
      const res = await fetchPrediction(img, refresh);
      if (token !== state.token) return;
      work.images.set(img.id, res.image);
      Object.assign(img, res.image); // keep list/thumbnail data fresh
      work.preds.set(img.id, res.predictions);
      work.models.set(img.id, res.model);
      if (res.review) work.review.set(img.id, res.review);
      if (res.device) state.device = res.device;
    } catch (e) {
      if (token !== state.token) return;
      work.errors.set(img.id, e.message);
      if (total === 1) toast(e.message, true);
    }
    progress();
    updateTiles();
    renderTags();
  });
  if (token !== state.token) return;
  const failed = work.errors.size;
  $("pred-status").textContent = failed
    ? `${failed} image${failed > 1 ? "s" : ""} failed — they will still be saved`
    : `${computeView().suggestions.length} candidates` + (state.device ? ` · ${state.device}` : "") + jobModelNote(work);
  $("save").disabled = false;
  renderTags();
  // Warm the cache for the image after the selection.
  if (!isMulti()) {
    const i = state.list.images.findIndex((x) => x.id === state.sel[0].id);
    const nextImg = state.list.images[i + 1];
    if (nextImg) fetchPrediction(nextImg, false).catch(() => {});
  }
}

// Combine the selected images into: existing tags/performers (with counts) and the
// suggestions every analysed image shares, scored by their lowest confidence.
function computeView() {
  const work = state.work;
  const images = [...work.images.values()];
  const n = images.length;
  const existing = { tag: new Map(), performer: new Map() };
  for (const img of images) {
    for (const t of img.tags) existing.tag.set(t.id, { ...t, count: (existing.tag.get(t.id)?.count || 0) + 1 });
    for (const p of img.performers) existing.performer.set(p.id, { ...p, count: (existing.performer.get(p.id)?.count || 0) + 1 });
  }
  const lists = images.map((img) => work.preds.get(img.id)).filter(Boolean);
  let suggestions = [];
  if (lists.length) {
    const maps = lists.map((preds) => new Map(preds.map((p) => [predKey(p), p])));
    for (const [key, p] of maps[0]) {
      const scores = maps.map((m) => m.get(key)?.score);
      if (scores.some((s) => s === undefined)) continue; // not suggested for every image
      const onCount = p.match_id ? existing[p.kind].get(p.match_id)?.count || 0 : 0;
      const auto = maps.every((m) => m.get(key)?.auto);
      suggestions.push({ ...p, key, auto, score: Math.min(...scores), maxScore: Math.max(...scores), onCount, onAll: onCount === n });
    }
    suggestions.sort((a, b) => b.score - a.score);
  }
  return { n, analysed: lists.length, existing, suggestions };
}

// ---------------------------------------------------------------- tag panel
// Characters and the series derived from them use the (stricter) character threshold.
function threshFor(p) {
  if (p.own_threshold != null) return p.own_threshold; // set on the Tag accuracy page
  return p.category === "character" || p.category === "copyright"
    ? Math.max(state.threshold, state.settings.character_threshold) : state.threshold;
}

function isChecked(it) {
  if (it.onAll) return !state.removed.has(`${it.kind}:${it.match_id}`);
  if (state.manual.has(it.key)) return state.manual.get(it.key);
  return it.score >= threshFor(it);
}

function toggle(it) {
  if (it.onAll) {
    const k = `${it.kind}:${it.match_id}`;
    state.removed.has(k) ? state.removed.delete(k) : state.removed.add(k);
  } else {
    const on = !isChecked(it);
    state.manual.set(it.key, on);
    if (on && it.match_id) state.removed.delete(`${it.kind}:${it.match_id}`);
  }
  renderTags();
}

function suggestionRow(it, n) {
  const checked = isChecked(it);
  const kinds = [];
  if (it.kind === "performer") kinds.push(el("span", { class: "tagkind performer" }, "performer"));
  else if (it.category === "rating") kinds.push(el("span", { class: "tagkind rating" }, "rating"));
  else if (it.category === "copyright") kinds.push(el("span", { class: "tagkind series" }, "series"));
  if (it.onAll) kinds.push(el("span", { class: "tagkind on" }, n > 1 ? "on all" : "on image"));
  else if (it.onCount) kinds.push(el("span", { class: "tagkind on" }, `on ${it.onCount}/${n}`));
  else if (!it.match_id) kinds.push(el("span", { class: "tagkind new" }, "new"));
  if (it.auto && !it.onAll) kinds.push(el("span", { class: "tagkind auto" }, "auto"));
  const pct = (x) => `${(x * 100).toFixed(0)}%`;
  const meta = [
    `Model tag: ${it.name}`,
    n > 1 ? `Confidence: lowest ${pct(it.score)}, highest ${pct(it.maxScore)}` : `Confidence: ${pct(it.score)}`,
    it.kind === "performer" ? "Character → Stash performer" : null,
    it.category === "copyright"
      ? `Series of ${(it.via || []).join(", ")}: on ${pct(it.frequency || 0)} of the character's Danbooru posts. Confidence is the character's.`
      : null,
    it.onCount && !it.onAll ? `On ${it.onCount} of ${n} images; ticking adds it to the rest` : null,
    !it.match_id ? `Not in Stash yet: will be created as a new ${it.kind}` : null,
    it.auto ? "The batch job's rules would have applied this automatically" : null,
    it.history ? `Your saves: kept ${it.history.kept} of ${it.history.kept + it.history.dropped} times` : null,
    it.own_threshold != null ? `Own threshold ${it.own_threshold.toFixed(2)} (Tag accuracy page)` : null,
    it.no_auto ? "Never auto-applied by batch jobs" : null,
  ];
  return el("li", { class: checked ? "" : "unchecked", onclick: () => toggle(it),
      ...hoverAttrs(it.kind, it.match_id, it.name, it.display, meta) },
    el("input", { type: "checkbox", checked, tabindex: -1, onclick: (e) => e.preventDefault() }),
    el("span", { class: "name" }, it.display),
    el("span", { class: "row" }, kinds),
    el("span", { class: "score" }, (it.score * 100).toFixed(0) + "%",
      el("span", { class: "bar", style: `width:${Math.round(it.score * 100)}%` })));
}

// What saving will do: items to add to every selected image, and keys to remove from all.
function pending(view) {
  const add = [];
  const seen = new Set();
  const push = (item) => {
    if (seen.has(item.key)) return;
    seen.add(item.key);
    add.push(item);
  };
  for (const it of view.suggestions) {
    if (it.onAll || !isChecked(it)) continue;
    push({ kind: it.kind, category: it.category, name: it.display, match_id: it.match_id, new_name: it.new_name,
           new_disambiguation: it.new_disambiguation, alias: it.name, key: it.key, onCount: it.onCount });
  }
  for (const x of state.extra) {
    const onCount = x.match_id ? view.existing[x.kind].get(x.match_id)?.count || 0 : 0;
    if (onCount < view.n) push({ ...x, onCount });
  }
  const addedIds = new Set(add.filter((a) => a.match_id).map((a) => `${a.kind}:${a.match_id}`));
  const removed = [...state.removed].filter((k) => !addedIds.has(k));
  return { add, removed };
}

function chipsFor(kind, view, plan) {
  const removedSet = new Set(plan.removed);
  const chips = [...view.existing[kind].values()].map((t) => {
    const k = `${kind}:${t.id}`;
    const removed = removedSet.has(k);
    const partial = t.count < view.n;
    return el("span", {
        class: "chip" + (kind === "performer" ? " perf" : "") + (partial ? " partial" : "") + (removed ? " removed" : ""),
        ...hoverAttrs(kind, t.id, "", t.name, [partial ? `On ${t.count} of ${view.n} selected images` : null]),
      }, t.name, partial ? el("span", { class: "count" }, `${t.count}/${view.n}`) : null,
      el("button", {
        type: "button", title: removed ? "Keep" : view.n > 1 ? "Remove from all selected" : "Remove",
        onclick: () => {
          if (removed) state.removed.delete(k);
          else {
            state.removed.add(k);
            if (state.manual.has(k)) state.manual.set(k, false); // untick a matching suggestion too
            state.extra = state.extra.filter((x) => x.key !== k);
          }
          renderTags();
        },
      }, removed ? "↺" : "×"));
  });
  for (const a of plan.add.filter((a) => a.kind === kind)) {
    chips.push(el("span", {
        class: "chip added" + (a.match_id ? "" : " new"),
        ...hoverAttrs(kind, a.match_id, a.alias || "", a.name,
          [a.match_id ? (view.n > 1 ? "Will be added to every selected image" : "Will be added") : `Will be created in Stash as a new ${kind}`]),
      }, a.name,
      el("button", { type: "button", title: "Don't add", onclick: () => unAdd(a) }, "×")));
  }
  if (!chips.length) chips.push(el("span", { class: "muted small" }, kind === "performer" ? "No performers" : "No tags"));
  return chips;
}

function renderReviewBox() {
  const box = $("review-box");
  const reviews = [...state.work.review.entries()];
  if (!reviews.length) {
    box.hidden = true;
    return;
  }
  const n = state.sel.length;
  const counts = new Map();
  for (const [, r] of reviews) for (const reason of r.reasons) counts.set(reason, (counts.get(reason) || 0) + 1);
  const jobs = [...new Set(reviews.map(([, r]) => r.job_id))];
  box.hidden = false;
  box.replaceChildren(
    el("h2", {}, n > 1 ? `Queued for review: ${reviews.length} of ${n} images` : "Queued for review",
      el("a", { class: "muted small", href: `/batch?job=${jobs[0]}` }, ` · job ${jobs.map((j) => "#" + j).join(", ")}`)),
    el("ul", { class: "reasons" }, [...counts].map(([reason, c]) =>
      el("li", {}, reason, n > 1 ? el("span", { class: "muted" }, ` (${c} image${c > 1 ? "s" : ""})`) : null))),
    el("div", { class: "muted small" }, "Suggestions marked auto would have been applied by the job. Saving removes the image from the queue."));
}

function renderTags() {
  if (!state.work) return;
  renderReviewBox();
  const view = computeView();
  const plan = pending(view);
  const count = (kind) => {
    const kept = [...view.existing[kind].keys()].filter((id) => !plan.removed.includes(`${kind}:${id}`)).length;
    const adds = plan.add.filter((a) => a.kind === kind && !a.onCount).length;
    return `(${kept}${adds ? ` + ${adds}` : ""})`;
  };
  $("current-perfs").replaceChildren(...chipsFor("performer", view, plan));
  $("current").replaceChildren(...chipsFor("tag", view, plan));
  $("perf-count").textContent = count("performer");
  $("current-count").textContent = count("tag");
  $("suggest-title").textContent = view.n > 1 ? "Shared suggestions" : "Suggested";
  $("suggest-title").title = view.n > 1 ? "Only tags suggested for every selected image, ranked by their lowest confidence" : "";

  const high = [], low = [];
  for (const it of view.suggestions) {
    (it.onAll || isChecked(it) || it.score >= state.threshold ? high : low).push(suggestionRow(it, view.n));
  }
  $("suggestions").replaceChildren(...high);
  if (!view.suggestions.length && view.analysed === view.n && view.n > 1) {
    $("suggestions").append(el("li", { class: "muted small" }, "No tags are suggested for all of the selected images."));
  }
  $("suggestions-low").replaceChildren(...low);
  $("more-count").textContent = low.length;
  $("more").hidden = !low.length;
}

function unAdd(a) {
  const before = state.extra.length;
  state.extra = state.extra.filter((x) => x.key !== a.key);
  if (state.extra.length === before) state.manual.set(a.key, false);
  renderTags();
}

const searchUrl = (kind, q, limit = 15) =>
  `/api/${kind === "performer" ? "performers" : "tags"}/search?` + new URLSearchParams({ q, limit });

async function addManual() {
  const input = $("add-tag");
  const kind = $("add-kind").value;
  const name = input.value.trim();
  if (!name || !state.work) return;
  let hit = null;
  try {
    const hits = await api(searchUrl(kind, name, 50));
    hit = hits.find((t) => t.name.toLowerCase() === name.toLowerCase()) || null;
  } catch { /* offline: treat as new */ }
  const key = itemKey(kind, hit?.id, hit ? hit.name : name);
  if (hit) state.removed.delete(`${kind}:${hit.id}`);
  state.manual.set(key, true); // in case it is also a suggestion that was unticked
  if (!state.extra.some((x) => x.key === key)) {
    state.extra.push({ kind, name: hit ? hit.name : name, match_id: hit?.id || null, new_name: name, key });
  }
  input.value = "";
  renderTags();
}

let searchTimer;
function autocomplete() {
  clearTimeout(searchTimer);
  const q = $("add-tag").value.trim();
  if (q.length < 2) return;
  searchTimer = setTimeout(async () => {
    try {
      const hits = await api(searchUrl($("add-kind").value, q));
      $("tag-suggestions").replaceChildren(...hits.map((t) => el("option", { value: t.name })));
    } catch { /* ignore */ }
  }, 200);
}

// ---------------------------------------------------------------- hover cards
// Elements with data-hover show a card with the Stash (or Danbooru wiki) description.
function hoverAttrs(kind, id, booru, name, meta = []) {
  return {
    "data-hover": true, "data-kind": kind, "data-id": id || "", "data-booru": booru || "",
    "data-name": name, "data-meta": meta.filter(Boolean).join("\n"),
  };
}

const infoCache = new Map();
let hoverTarget = null, hoverTimer = 0;

function infoFor(d) {
  const key = `${d.kind}:${d.id}:${d.booru || d.name}`;
  if (!infoCache.has(key)) {
    const params = new URLSearchParams({ kind: d.kind, id: d.id, booru: d.booru, name: d.name });
    const p = api("/api/info?" + params).catch((e) => { infoCache.delete(key); throw e; });
    infoCache.set(key, p);
  }
  return infoCache.get(key);
}

function hideCard() {
  clearTimeout(hoverTimer);
  hoverTarget = null;
  $("hovercard").hidden = true;
}

function placeCard(target) {
  const card = $("hovercard");
  const r = target.getBoundingClientRect();
  const w = card.offsetWidth, h = card.offsetHeight;
  let left = r.left - w - 12;                       // the tag panel is on the right: prefer the left side
  if (left < 8) left = Math.min(r.right + 12, innerWidth - w - 8);
  const top = Math.max(8, Math.min(r.top, innerHeight - h - 8));
  card.style.left = `${left}px`;
  card.style.top = `${top}px`;
}

function renderCard(target, d, info, error) {
  const card = $("hovercard");
  const metaLines = d.meta ? d.meta.split("\n") : [];
  let body;
  if (error) body = el("p", { class: "hc-desc muted" }, "Couldn't load details: " + error);
  else if (!info) body = el("p", { class: "hc-desc muted" }, el("span", { class: "spinner" }), " Loading…");
  else body = [
    info.image ? el("img", { class: "hc-img", src: info.image, alt: "", onload: () => hoverTarget === target && placeCard(target) }) : null,
    info.description
      ? el("p", { class: "hc-desc" }, info.description)
      : el("p", { class: "hc-desc muted" }, state.settings.danbooru_descriptions
          ? "No description in Stash or on the Danbooru wiki."
          : "No description in Stash."),
    info.source ? el("div", { class: "hc-source" }, info.source === "stash" ? "Description from Stash" : "Description from the Danbooru wiki") : null,
    info.aliases?.length ? el("div", { class: "hc-meta" }, "Aliases: " + info.aliases.slice(0, 8).join(", ") + (info.aliases.length > 8 ? "…" : "")) : null,
  ];
  // replaceChildren() would stringify arrays and nulls, so flatten and drop empties first.
  card.replaceChildren(...[
    el("div", { class: "hc-head" }, el("strong", {}, info?.name || d.name), el("span", { class: "tagkind " + (d.kind === "performer" ? "performer" : "") }, d.kind)),
    body,
    metaLines.length ? el("div", { class: "hc-meta" }, metaLines.map((l) => el("div", {}, l))) : null,
  ].flat().filter(Boolean));
  card.hidden = false;
  placeCard(target);
}

function showCard(target) {
  const d = { ...target.dataset };
  renderCard(target, d, null);
  infoFor(d).then(
    (info) => { if (hoverTarget === target) renderCard(target, d, info); },
    (e) => { if (hoverTarget === target) renderCard(target, d, null, e.message); },
  );
}

function wireHoverCards() {
  document.addEventListener("mouseover", (e) => {
    const t = e.target.closest?.("[data-hover]") || null;
    if (t === hoverTarget) return;
    hideCard();
    if (!t) return;
    hoverTarget = t;
    hoverTimer = setTimeout(() => hoverTarget === t && showCard(t), 350);
  });
  for (const ev of ["mousedown", "keydown", "wheel"]) document.addEventListener(ev, hideCard, { passive: true, capture: true });
}

// ---------------------------------------------------------------- save / navigation
// What you kept or dropped, per image, for the Tag accuracy page (see app/feedback.py).
const fbKind = (it) => (it.kind === "performer" ? "performer" : it.category === "copyright" ? "series" : "tag");
const booruOf = (name) => {
  const prefix = state.settings.tag_prefix || "";
  const n = prefix && name.toLowerCase().startsWith(prefix.toLowerCase()) ? name.slice(prefix.length) : name;
  return n.trim().toLowerCase().replace(/ /g, "_");
};

function buildFeedback(view, plan) {
  const out = [];
  const removed = new Set(plan.removed);
  const work = state.work;
  for (const it of view.suggestions) {
    const thr = threshFor(it);
    for (const img of work.images.values()) {
      const p = work.preds.get(img.id)?.find((x) => predKey(x) === it.key);
      if (!p) continue;
      const list = it.kind === "performer" ? img.performers : img.tags;
      const has = it.match_id && list.some((x) => x.id === it.match_id);
      let decision = null;
      if (has) decision = removed.has(`${it.kind}:${it.match_id}`) ? "removed" : null;
      else if (isChecked(it)) decision = p.score >= thr ? "accepted" : "added_low";
      else if (p.score >= thr) decision = "rejected";
      if (decision) out.push({ image_id: img.id, kind: fbKind(it), tag: it.name, score: p.score, decision });
    }
  }
  // Added by hand and not among the suggestions at all: the model missed it.
  const suggested = new Set(view.suggestions.map((it) => it.key));
  for (const x of state.extra) {
    if (suggested.has(x.key)) continue;
    for (const img of work.images.values()) {
      out.push({ image_id: img.id, kind: x.kind === "performer" ? "performer" : "tag", tag: booruOf(x.name), score: null, decision: "missed" });
    }
  }
  return out;
}

// ---------------------------------------------------------------- rating
// Entered as 5 stars, 10 stars or a decimal 0.0-10.0 (Settings); Stash stores rating100.
function ratingSteps() {
  return { stars5: 5, stars10: 10 }[state.settings?.rating_system] || 0; // 0 = decimal
}

function ratingText(v) {
  if (v === "mixed") return "mixed";
  if (v == null) return "not rated";
  const steps = ratingSteps();
  return steps ? `${+(v / (100 / steps)).toFixed(2)} / ${steps}` : (v / 10).toFixed(1);
}

function setRating(v) {
  state.rating.value = v;
  renderRating();
}

function renderRating() {
  const box = $("rating");
  const { value, initial } = state.rating;
  const steps = ratingSteps();
  const changed = value !== initial;
  const label = el("span", { class: "rating-label small" + (changed ? " changed" : " muted") },
    ratingText(value) + (changed ? " *" : ""));
  const reset = changed
    ? el("button", { type: "button", class: "rating-clear", title: `Undo (back to ${ratingText(initial)})`, onclick: () => setRating(initial) }, "↺") : null;
  if (steps) {
    const step = 100 / steps;
    const filled = typeof value === "number" ? Math.round(value / step) : 0;
    const stars = [];
    for (let i = 1; i <= steps; i++) {
      stars.push(el("button", {
        type: "button", class: "star" + (i <= filled ? " on" : ""), title: `${i} / ${steps}` + (i === filled ? " (click again to clear)" : ""),
        onclick: () => setRating(i === filled && typeof value === "number" ? null : Math.round(i * step)),
        onmouseenter: () => {
          box.querySelectorAll(".star").forEach((s, j) => s.classList.toggle("hover", j < i));
          // (The label shows what a click would set: "clear" on the current one.)
          label.textContent = i === filled && typeof value === "number" ? "clear" : ratingText(Math.round(i * step));
          label.classList.add("preview");
        },
      }, "★"));
    }
    const shown = label.textContent;
    box.replaceChildren(...[el("span", { class: "stars" + (steps > 5 ? " many" : ""),
      onmouseleave: () => {
        box.querySelectorAll(".star").forEach((s) => s.classList.remove("hover"));
        label.textContent = shown;
        label.classList.remove("preview");
      } }, stars), label, reset]
      .filter(Boolean)); // replaceChildren would show a missing button as "null"
  } else {
    const input = el("input", {
      type: "number", min: 0, max: 10, step: 0.1, class: "rating-input",
      placeholder: value === "mixed" ? "mixed" : "–", title: "Rating 0.0 – 10.0 (empty the box to clear it)",
      value: typeof value === "number" ? (value / 10).toFixed(1) : "",
    });
    input.addEventListener("change", () => {
      const v = parseFloat(input.value);
      // (Emptied: cleared; a mixed selection left as it was stays mixed, so type a rating first to clear them all.)
      setRating(input.value.trim() === "" ? (value === "mixed" ? "mixed" : null) : Math.round(Math.min(10, Math.max(0, v)) * 10));
    });
    box.replaceChildren(...[el("span", { class: "small muted" }, "Rating"), input, el("span", { class: "muted small" }, "/ 10"), reset]
      .filter(Boolean));
  }
}

async function save() {
  if (!state.work || $("save").disabled) return;
  const view = computeView();
  const plan = pending(view);
  const ids = (kind, pred) => plan.add.filter((a) => a.kind === kind && pred(a));
  const removedIds = (kind) => plan.removed.filter((k) => k.startsWith(kind + ":")).map((k) => k.slice(kind.length + 1));
  const checked = $("organized").checked;
  const body = {
    image_ids: state.sel.map((img) => img.id),
    add_tag_ids: ids("tag", (a) => a.match_id).map((a) => a.match_id),
    new_tags: ids("tag", (a) => !a.match_id).map((a) => a.name),
    series_tags: ids("tag", (a) => !a.match_id && a.category === "copyright").map((a) => a.name),
    // Danbooru tag behind each new tag, so Stash gets its wiki description
    tag_sources: Object.fromEntries(ids("tag", (a) => !a.match_id && a.alias).map((a) => [a.name, a.alias])),
    remove_tag_ids: removedIds("tag"),
    add_performer_ids: ids("performer", (a) => a.match_id).map((a) => a.match_id),
    new_performers: ids("performer", (a) => !a.match_id).map((a) => ({
      name: a.new_name || a.name, disambiguation: a.new_disambiguation || "", alias: a.alias || "",
    })),
    remove_performer_ids: removedIds("performer"),
    // Ticked: mark organized. Unticked by the user: unmark. Otherwise leave each image as it is.
    organized: checked ? true : checked !== state.organizedInitial ? false : null,
    // (the model whose suggestions were shown: in review, each image's job's)
    model: state.work.models.get(state.sel[0]?.id) || $("model").value || state.settings.model,
    feedback: buildFeedback(view, plan),
    // Only sent when changed ("mixed" left alone keeps each image's own rating).
    set_rating: state.rating.value !== state.rating.initial && state.rating.value !== "mixed",
    rating100: state.rating.value === "mixed" ? null : state.rating.value,
    // In review, following each image's job: an image from a job told not to add the marker tag
    // doesn't get it from this save either.
    review_job: isReview() && $("review-job").value ? parseInt($("review-job").value, 10) : null,
    follow_job: isReview() && $("model").value === JOB_MODEL,
  };
  $("save").disabled = true;
  try {
    const res = await api("/api/images/save", { method: "POST", body });
    const fresh = new Map(res.images.map((img) => [img.id, img]));
    for (const img of [...state.list.images, ...state.sel]) if (fresh.has(img.id)) Object.assign(img, fresh.get(img.id));
    countSaved(res.images.filter((img) => !state.done.has(img.id))); // first save of each: may leave the list
    for (const img of res.images) state.done.add(img.id);
    if (res.created.length) predCache.clear(); // "new" badges are stale now
    else for (const [k, v] of predCache) if (fresh.has(v.image.id)) predCache.set(k, { ...v, image: fresh.get(v.image.id) });
    let msg = res.images.length > 1 ? `Saved ${res.images.length} images` : `Saved ${res.images[0].tags.length} tags, ${res.images[0].performers.length} performers`;
    if (res.created.length) msg += `; created ${res.created.join(", ")}`;
    if (res.skipped.length) msg += `; skipped ${res.skipped.join(", ")}`;
    toast(msg);
    if (isReview()) loadReviewJobs();
    await next();
  } catch (e) {
    toast("Save failed: " + e.message, true);
    $("save").disabled = false;
  }
}

function lastSelectedIndex() {
  const ids = new Set(state.sel.map((img) => img.id));
  let last = -1;
  state.list.images.forEach((img, i) => { if (ids.has(img.id)) last = i; });
  return last;
}

async function next() {
  const from = lastSelectedIndex();
  const i = state.list.images.findIndex((img, j) => j > from && !state.done.has(img.id));
  if (i >= 0) return clickThumb(i);
  // End of page. In filtered modes saved images drop out of the list, so reload the same page.
  const filtered = $("mode").value !== "all";
  const stay = filtered && state.list.images.some((img) => state.done.has(img.id));
  if (!stay && !hasMorePages()) {
    toast("That was the last image in this list.");
    return;
  }
  const preview = previewOfNext(stay); // the page loaded ahead
  if (!stay) state.list.page++;
  await loadList(true, preview);
}

function prev() {
  const ids = new Set(state.sel.map((img) => img.id));
  const first = state.list.images.findIndex((img) => ids.has(img.id));
  if (first > 0) clickThumb(first - 1);
}

// ---------------------------------------------------------------- wiring
function wire() {
  wireHoverCards();
  let raf = 0;
  new ResizeObserver(() => { cancelAnimationFrame(raf); raf = requestAnimationFrame(layoutTiles); }).observe($("tiles"));
  $("review-recheck").onclick = recheckQueue;
  const relist = () => { state.list.page = 1; predCache.clear(); updateReviewLabel(); loadList(); };
  for (const id of ["mode", "sort", "review-job"]) $(id).onchange = relist;
  $("direction").onclick = () => { setDirection($("direction").value === "ASC" ? "DESC" : "ASC"); relist(); };
  $("shuffle").onclick = () => { state.list.seed = newSeed(); relist(); };
  $("per-page").onchange = () => { // keep the first image shown on the new page
    const per = parseInt($("per-page").value, 10);
    const first = (state.list.page - 1) * state.list.perPage;
    state.list.perPage = per;
    state.list.page = Math.floor(first / per) + 1;
    loadList();
  };
  let t;
  $("search").oninput = () => { clearTimeout(t); t = setTimeout(() => { state.list.page = 1; loadList(); }, 350); };
  $("prev-page").onclick = () => goToPage(state.list.page - 1);
  $("next-page").onclick = () => goToPage(state.list.page + 1);
  $("first-page").onclick = () => goToPage(1);
  $("last-page").onclick = () => goToPage(Infinity);
  const jump = () => goToPage(parseInt($("page-input").value, 10));
  $("page-input").onchange = jump; // Enter, or leaving the box after typing
  $("page-input").onkeydown = (e) => {
    if (e.key === "Escape") { $("page-input").value = state.list.page; $("page-input").blur(); }
  };
  $("model").onchange = () => state.work && runPredictions(false);
  $("retag").onclick = () => state.work && runPredictions(true);
  $("clear-sel").onclick = () => select([]);
  $("threshold").oninput = (e) => {
    state.threshold = parseFloat(e.target.value);
    $("threshold-val").textContent = state.threshold.toFixed(2);
    renderTags();
  };
  $("check-all").onclick = () => {
    if (!state.work) return;
    for (const it of computeView().suggestions) {
      if (it.onAll) state.removed.delete(`${it.kind}:${it.match_id}`);
      else if (it.score >= state.threshold) state.manual.set(it.key, true);
    }
    renderTags();
  };
  $("check-none").onclick = () => {
    if (!state.work) return;
    for (const it of computeView().suggestions) if (!it.onAll) state.manual.set(it.key, false);
    renderTags();
  };
  $("add-btn").onclick = addManual;
  $("add-tag").oninput = autocomplete;
  $("add-kind").onchange = () => { $("tag-suggestions").replaceChildren(); autocomplete(); };
  $("add-tag").onkeydown = (e) => { if (e.key === "Enter" && !e.ctrlKey) { e.preventDefault(); addManual(); } };
  $("save").onclick = save;
  $("skip").onclick = next;

  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); return; }
    if (e.target.matches("input, textarea, select")) return;
    if (e.key === "ArrowRight") next();
    else if (e.key === "ArrowLeft") prev();
    else if (e.key === "Escape" && isMulti()) select([state.sel[0]]);
  });
}

(async function init() {
  setDirection("DESC");
  wire();
  addFolderButton($("search"));
  restoreListPrefs(); // before loadSettings(), which drops the marker filter if no marker tag is set
  // /tagging?mode=review&job=5 (from the Batch page) opens that job's review queue.
  const params = new URLSearchParams(location.search);
  if (params.get("mode") === "review") {
    $("mode").value = "review";
    state.wantedReviewJob = params.get("job") || "";
    if (params.get("gallery")) state.reviewGallery = { id: params.get("gallery"), name: params.get("gallery_name") || `#${params.get("gallery")}` };
    showReviewGallery();
    state.list.page = 1;
  } else if (["untagged", "unorganized", "unmarked", "all"].includes(params.get("mode"))) {
    // /tagging?mode=untagged (from the dashboard) starts that list from its first page;
    // &q= searches it; &gallery= lists only that gallery's images (its page's "Open in Tagging").
    $("mode").value = params.get("mode");
    if (params.has("q")) $("search").value = params.get("q");
    if (params.get("gallery")) {
      state.reviewGallery = { id: params.get("gallery"), name: params.get("gallery_name") || `#${params.get("gallery")}` };
      showReviewGallery();
    }
    state.list.page = 1;
  }
  await loadReviewJobs(state.wantedReviewJob);
  await loadModels();
  await loadSettings();
  const ok = await checkStatus();
  if (!ok) {
    $("empty").replaceChildren("Can't reach Stash: " + $("status").title + ". ",
      el("a", { href: "/settings" }, "Check the Stash URL and API key in Settings"), ".");
    return;
  }
  await loadList();
  // /?image=123 (links from batch results) opens that image directly.
  const imageId = new URLSearchParams(location.search).get("image");
  if (imageId) {
    try {
      select([await api(`/api/image/${imageId}`)]);
    } catch (e) {
      toast(e.message, true);
    }
  }
})();
