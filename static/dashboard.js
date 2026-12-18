"use strict";
// The dashboard (the homepage): tagging progress over the whole library, the work waiting on the
// other pages, and the batch jobs. Every figure is counted live; only the image counts are kept a few
// minutes by the server, as they take seconds on a large library.

const $ = (id) => document.getElementById(id);
const fmt = (n) => (n ?? 0).toLocaleString();
const MEASURE_KEY = "dashboard-measure";
const ACTIVE = new Set(["pending", "running", "undo_pending", "undoing"]);
const MODE_LABELS = { dry_run: "dry run", auto_review: "auto-apply + review", auto_only: "auto-apply only" };
const STATUS_TEXT = { undo_pending: "undo queued", undoing: "undoing" };

async function api(path) {
  const r = await fetch(path);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  const detail = body && body.detail;
  if (!r.ok) throw new Error((typeof detail === "string" ? detail : detail && JSON.stringify(detail)) || body || `HTTP ${r.status}`);
  return body;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...children.flat().filter((c) => c != null && c !== false));
  return e;
}

const plural = (n, one, many = one + "s") => `${fmt(n)} ${n === 1 ? one : many}`;
function duration(sec) {
  sec = Math.round(sec);
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m`;
  return `${sec}s`;
}
function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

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

// ---------------------------------------------------------------- progress
let progressAt = null;  // when the shown image counts were counted
let progressSeq = 0;    // a newer request wins over a slower older one

function showUpdated() {
  $("updated").textContent = progressAt ? `Image counts from ${ago(progressAt)}` : "";
}

async function loadProgress(refresh = false) {
  const measure = $("measure").value;
  const seq = ++progressSeq;
  const box = $("progress");
  box.setAttribute("aria-busy", "true");
  box.classList.add("loading");
  $("p-text").textContent = "Counting images in Stash…";
  try {
    const p = await api("/api/dashboard/progress?" + new URLSearchParams(refresh ? { measure, refresh: "1" } : { measure }));
    if (seq !== progressSeq) return;
    const share = p.total ? p.done / p.total : 0;
    // Enough decimals that a small start doesn't read as 0%.
    const digits = share === 0 || share >= 0.1 ? 0 : share >= 0.01 ? 1 : 2;
    const pct = share > 0 && share < 0.0001 ? "< 0.01%" : `${(share * 100).toFixed(digits)}%`;
    $("p-pct").textContent = pct;
    $("p-text").textContent = `${fmt(p.done)} of ${plural(p.total, "image")} ${p.done_label}`;
    const meter = $("p-meter");
    meter.setAttribute("aria-valuenow", (share * 100).toFixed(2));
    meter.setAttribute("aria-valuetext", `${pct}: ${fmt(p.done)} of ${fmt(p.total)} images ${p.done_label}`);
    meter.title = `${fmt(p.done)} ${p.done_label} · ${fmt(p.todo)} ${p.todo_label}`;
    $("p-fill").style.width = `${share * 100}%`;
    $("p-fill").classList.toggle("some", p.done > 0);
    $("p-todo").textContent = p.todo ? `${plural(p.todo, "image")} ${p.todo_label}` : "Every image is done.";
    const q = new URLSearchParams({ mode: p.todo_mode });
    $("p-tag").href = "/tagging?" + q;
    $("p-batch").href = "/batch?" + q;
    $("p-tag").hidden = $("p-batch").hidden = !p.todo;
    progressAt = p.updated;
  } catch (e) {
    if (seq !== progressSeq) return;
    $("p-pct").textContent = "–";
    $("p-text").textContent = "Couldn't count: " + e.message;
    $("p-todo").textContent = "";
    $("p-fill").style.width = "0";
    $("p-tag").hidden = $("p-batch").hidden = true;
  } finally {
    if (seq === progressSeq) {
      box.classList.remove("loading");
      box.setAttribute("aria-busy", "false");
      showUpdated();
    }
  }
}

// ---------------------------------------------------------------- waiting for you
// One card per page with work waiting: what it holds, and links to it. A card with nothing to do
// is dimmed. Each card is counted on its own, so a slow or failing one doesn't hold up the rest.
const line = (n, text, href) => el("li", {}, href && n ? el("a", { href }, text) : text);
const CARDS = [
  { id: "review", title: "Review queue", href: "/tagging?mode=review",
    view: (d) => ({ count: d.images, unit: d.images === 1 ? "image waiting" : "images waiting",
      lines: [d.images ? `queued by ${plural(d.jobs, "batch job")}` : "Batch jobs queue the images they're unsure about here."],
      action: "Review them" }) },
  { id: "missing", title: "Missing tags", href: "/missing",
    view: (d) => ({ count: d.missing, unit: d.missing === 1 ? "tag or performer missing" : "tags and performers missing",
      lines: [d.missing ? `from ${plural(d.waiting, "image")} in the review queue` : "Nothing the model wanted is missing from Stash.",
        d.handled ? `${fmt(d.handled)} handled already` : null],
      action: "Create or alias them" }) },
  { id: "details", title: "Tag details", href: "/details",
    view: (d) => ({ count: d.tag.entries + d.performer.entries, unit: "without a description or image",
      lines: [
        line(d.tag.entries, `Tags: ${fmt(d.tag.no_text)} without a description, ${fmt(d.tag.no_image)} without an image`, "/details"),
        line(d.performer.entries, `Performers: ${fmt(d.performer.no_text)} without details, ${fmt(d.performer.no_image)} without an image`,
          "/details?kind=performer")],
      action: "Fill them in" }) },
  { id: "hierarchy", title: "Tag hierarchy", href: "/hierarchy",
    view: (d) => ({ count: d.parents + d.groups, unit: d.parents + d.groups === 1 ? "parent tag to review" : "parent tags to review",
      lines: [
        line(d.parents, `${plural(d.parents, "parent")} from Danbooru's implications`, "/hierarchy?source=implications"),
        line(d.groups, `${plural(d.groups, "tag group")} from Danbooru`, "/hierarchy?source=groups"),
        d.parents_complete && d.groups_complete ? null : el("li", { class: "muted" }, "Not all your tags are checked with Danbooru yet: the page does that when you open it.")],
      action: "Review them" }) },
  { id: "duplicates", title: "Duplicates", href: "/duplicates",
    view: (d) => ({ count: d.tag.groups + d.performer.groups, unit: d.tag.groups + d.performer.groups === 1 ? "possible duplicate" : "possible duplicates",
      lines: [
        line(d.tag.groups, d.tag.groups ? `${plural(d.tag.groups, "tag group")}, ${fmt(d.tag.likely)} likely` : "No duplicate tags", "/duplicates"),
        line(d.performer.groups, d.performer.groups ? `${plural(d.performer.groups, "performer group")}, ${fmt(d.performer.likely)} likely`
          : "No duplicate performers", "/duplicates?kind=performer"),
        d.complete ? null : el("li", { class: "muted" }, "Not all your tags are checked with Danbooru yet: the page does that when you open it.")],
      action: "Merge or dismiss them" }) },
  { id: "accuracy", title: "Accuracy", href: "/accuracy",
    view: (d) => ({ count: d.recommendations, unit: d.recommendations === 1 ? "recommendation" : "recommendations",
      lines: [d.recommendations ? `for ${d.model}, from what you kept and dropped` : `Nothing to change for ${d.model} so far.`],
      action: "Look at them" }) },
];

function cardShell(c) {
  return el("article", { class: "dash-card loading", id: "card-" + c.id, "aria-busy": "true" },
    el("h3", {}, el("a", { href: c.href }, c.title)),
    el("div", { class: "dash-card-body" }, el("span", { class: "muted small" }, "Counting…")));
}

async function loadCard(c, refresh = false) {
  const card = $("card-" + c.id);
  let body;
  try {
    const v = c.view(await api("/api/dashboard/todo/" + c.id + (refresh ? "?refresh=1" : "")));
    card.classList.toggle("idle", !v.count);
    body = [
      el("div", { class: "dash-figure" }, el("span", { class: "dash-num" }, v.count ? fmt(v.count) : "✓"),
        el("span", { class: "muted" }, v.count ? v.unit : "Nothing waiting")),
      el("ul", { class: "dash-lines" }, v.lines.map((l) => (typeof l === "string" ? el("li", {}, l) : l))),
      v.count ? el("a", { class: "button dash-go", href: c.href }, v.action + " →") : null,
    ];
  } catch (e) {
    card.classList.remove("idle");
    body = [el("p", { class: "dash-error" }, "Couldn't count: " + e.message)];
  }
  card.querySelector(".dash-card-body").replaceChildren(...body.filter(Boolean));
  card.classList.remove("loading");
  card.setAttribute("aria-busy", "false");
}

function loadCards(refresh = false) {
  for (const c of CARDS) if (!$("card-" + c.id)) $("cards").append(cardShell(c));
  return Promise.all(CARDS.map((c) => loadCard(c, refresh)));
}

// ---------------------------------------------------------------- batch jobs
let jobsTimer;
async function loadJobs() {
  clearTimeout(jobsTimer);
  let jobs;
  try {
    jobs = await api("/api/jobs");
  } catch (e) {
    $("jobs").replaceChildren(el("li", { class: "dash-error" }, "Couldn't list the jobs: " + e.message));
    return;
  }
  const active = jobs.filter((j) => ACTIVE.has(j.status) || j.status === "paused");
  const shown = [...active, ...jobs.filter((j) => !active.includes(j)).slice(0, Math.max(0, 4 - active.length))];
  $("jobs").replaceChildren(...shown.map(jobRow));
  if (!jobs.length) $("jobs").append(el("li", { class: "muted" }, "No batch jobs yet. A batch job tags many images at once."));
  // While a job runs, follow it.
  if (jobs.some((j) => ACTIVE.has(j.status))) jobsTimer = setTimeout(loadJobs, 4000);
}

function jobRow(j) {
  const running = ACTIVE.has(j.status);
  const status = STATUS_TEXT[j.status] || j.status;
  const target = j.target ? ` / ${fmt(j.target)}` : "";
  const galleries = j.kind === "galleries";
  const what = galleries ? "galleries" : "images";
  const parts = running
    ? [`${fmt(j.processed)}${target} ${what}`, j.rate ? `${j.rate.toFixed(1)} ${what}/s` : null,
      j.eta_seconds != null && j.target ? `about ${duration(j.eta_seconds)} left` : null]
    : [`${fmt(j.processed)} ${what}`, galleries ? `${fmt(j.applied)} ${j.mode === "dry_run" ? "would get" : "got"} tags`
      : `${fmt(j.applied)} auto-applied`, galleries ? null : `${fmt(j.queued)} queued`,
      j.failed ? `${fmt(j.failed)} failed` : null, `updated ${ago(j.updated)}`];
  const share = running && j.target ? Math.min(1, j.processed / j.target) : null;
  return el("li", { class: "dash-job" + (running ? " running" : "") },
    el("a", { class: "dash-job-id", href: `/batch?job=${j.id}` }, `#${j.id}`),
    el("span", { class: `jstatus ${j.status}` }, status),
    j.origin === "auto" ? el("span", { class: "job-auto", title: "Started by Keep new images tagged" }, "Automatic") : null,
    el("span", { class: "muted small" }, galleries ? (j.mode === "dry_run" ? "gallery tags · dry run" : "gallery tags")
      : MODE_LABELS[j.mode] || j.mode),
    el("span", { class: "dash-job-text" }, parts.filter(Boolean).join(" · ")),
    share != null ? el("div", { class: "meter small", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100",
      "aria-valuenow": (share * 100).toFixed(0), title: `${(share * 100).toFixed(0)}%` },
      el("div", { class: "meter-fill some", style: `width:${share * 100}%` })) : el("div", { class: "spacer" }),
    j.waiting ? el("a", { class: "button primary", href: `/tagging?mode=review&job=${j.id}` }, `Review ${fmt(j.waiting)}`) : null,
    el("a", { class: "button", href: `/batch?job=${j.id}` }, "Open"));
}

// ---------------------------------------------------------------- keeping new images tagged
let keepTimer;
async function loadKeepTagged() {
  clearTimeout(keepTimer);
  let k;
  try {
    k = await api("/api/keep-tagged");
  } catch { return; }
  $("keep-tagged").hidden = !k.enabled;
  if (!k.enabled) return;
  const week = k.week.jobs ? `this week: ${plural(k.week.tagged, "image")} tagged` +
    (k.week.queued ? `, ${fmt(k.week.queued)} for review` : "") : null;
  const until = k.window ? ` (from ${k.window[0]})` : "";
  let now;
  if (k.paused) now = "Paused";
  else if (k.error) now = `Couldn't check Stash: ${k.error}`;
  else if (k.job) {
    const link = el("a", { href: `/batch?job=${k.job.id}` }, `job #${k.job.id}`);
    now = k.job.status === "paused" ? ["Paused: ", link, k.in_window ? "" : until] : ["Tagging new images: ", link];
  } else if (k.waiting) {
    now = `${plural(k.waiting, "new image")} waiting` + (k.in_window ? " (starting once none have arrived for a while)" : until);
  } else now = "Up to date";
  const toggle = async () => {
    await fetch("/api/keep-tagged", { method: "POST", headers: { "Content-Type": "application/json" },
                                      body: JSON.stringify({ paused: !k.paused }) });
    loadKeepTagged();
  };
  $("keep-tagged").replaceChildren(
    el("a", { class: "dash-keep-name", href: "/batch", title: "Set up under Batch jobs → Automatic jobs" }, "Keeping new images tagged"),
    el("span", { class: k.error && !k.paused ? "dash-error" : "" }, now),
    k.checked ? el("span", { class: "muted small", title: new Date(k.checked * 1000).toLocaleString() }, `checked ${ago(k.checked)}`) : null,
    week ? el("span", { class: "muted small" }, week) : null,
    el("div", { class: "spacer" }),
    el("button", { type: "button", onclick: toggle, title: k.paused ? "Look for new images again (catching up on any added meanwhile)"
      : "Stop looking for new images for now (a running job carries on)" }, k.paused ? "Resume" : "Pause"));
  keepTimer = setTimeout(loadKeepTagged, 60000);
}

// ---------------------------------------------------------------- wiring
async function loadSettings() {
  try {
    const s = await api("/api/settings");
    const marker = $("measure-marker");
    marker.disabled = !s.marker_tag;
    marker.textContent = s.marker_tag ? `has the "${s.marker_tag}" tag` : "has the marker tag (set one in Settings)";
    const saved = localStorage.getItem(MEASURE_KEY);
    if ([...$("measure").options].some((o) => o.value === saved && !o.disabled)) $("measure").value = saved;
  } catch { /* the cards show their own errors */ }
}

function refreshAll(refresh = false) {
  loadProgress(refresh);
  loadCards(refresh);
  loadJobs();
  loadKeepTagged();
}

$("measure").onchange = () => {
  localStorage.setItem(MEASURE_KEY, $("measure").value);
  loadProgress();
};
$("refresh").onclick = () => refreshAll(true);
setInterval(showUpdated, 30000);
// Back from another page: the waiting work again (the slow cards are kept on the server for a while,
// so this only recounts what's quick); the image counts stay as they are.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") { loadCards(); loadJobs(); loadKeepTagged(); }
});

(async () => {
  await loadSettings();
  for (const c of CARDS) $("cards").append(cardShell(c));
  checkStatus();
  refreshAll();
})();
