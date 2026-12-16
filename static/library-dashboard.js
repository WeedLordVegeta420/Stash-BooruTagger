"use strict";
// The Library's Dashboard: Continue reading, Recently finished and Reading statistics (each can be
// hidden in Settings → Library). Data: /api/library/dashboard and /api/library/stats.

const RANGE_KEY = "dashboard-range";
const RANGE_DAYS = { "7d": 7, "30d": 30, "12m": 365 };
let settings = {};

// ---------------------------------------------------------------- formatting
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} minutes ago`;
  const h = Math.round(m / 60);
  if (h < 36) return `${h} ${h === 1 ? "hour" : "hours"} ago`;
  const d = Math.round(h / 24);
  if (d < 45) return `${d} ${d === 1 ? "day" : "days"} ago`;
  const mo = Math.round(d / 30);
  if (mo < 18) return `${mo} months ago`;
  return `${Math.round(d / 365)} years ago`;
}
function duration(sec) {
  const m = Math.round(sec / 60);
  if (sec > 0 && m === 0) return "< 1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h}h ${m % 60}m` : `${h}h`;
}
const times = (n) => `${fmt(n)} ${n === 1 ? "time" : "times"}`;
const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many}`;
const dateLabel = (iso, opts) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, opts);

// ---------------------------------------------------------------- shelves
function continueCard(g) {
  const p = g.progress;
  const place = p ? `Page ${fmt(p.page + 1)} of ${fmt(p.pages)}` : "";
  const remove = el("button", { type: "button", class: "lib-shelf-x", title: "Take off Continue reading (your place is kept; it comes back when you read it again)",
    "aria-label": "Take off Continue reading", onclick: (e) => { e.preventDefault(); e.stopPropagation(); takeOff(g); } }, "×");
  return galleryCard(g, { ratingSystem: settings.rating_system, coverHref: `/read/${g.id}`, corner: remove,
    meta: [p?.rereading ? `Rereading · ${place}` : place, ago(g.at)].filter(Boolean).join(" · ") });
}

async function takeOff(g) {
  try {
    await api(`/api/reading/${g.id}/shelf`, { method: "POST", body: { hidden: true } });
  } catch (e) { toast(e.message, true); return; }
  await loadShelves();
  toast("Removed from Continue reading", false, { label: "Undo", run: async () => {
    try {
      await api(`/api/reading/${g.id}/shelf`, { method: "POST", body: { hidden: false } });
      await loadShelves();
    } catch (e) { toast(e.message, true); }
  } });
}

function finishedCard(g) {
  const again = el("button", { type: "button", class: "lib-again", title: "Read it again from the start",
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); location.href = `/read/${g.id}?page=1`; } }, "Read again");
  const reads = g.progress?.reads || 1;
  return galleryCard(g, { ratingSystem: settings.rating_system, corner: again,
    meta: [`Finished ${ago(g.at)}`, reads > 1 ? `Read ${times(reads)}` : ""].filter(Boolean).join(" · ") });
}

async function loadShelves() {
  const d = await api("/api/library/dashboard");
  const c = d.continue;
  $("continue").hidden = !c;
  if (c) {
    $("continue-row").replaceChildren(...c.items.map(continueCard));
    $("continue-note").textContent = c.count > c.items.length ? `${fmt(c.items.length)} of ${fmt(c.count)}` : "";
    $("continue-empty").hidden = c.items.length > 0;
    $("continue-empty").textContent = "Galleries you're partway through show up here" +
      (c.days > 0 ? ` (until ${c.days} days go by without reading them).` : ".");
  }
  const f = d.finished;
  $("finished").hidden = !f;
  if (f) {
    $("finished-row").replaceChildren(...f.items.map(finishedCard));
    $("finished-empty").hidden = f.items.length > 0;
  }
  $("stats").hidden = !d.stats;
  $("all-hidden").hidden = !!(c || f || d.stats);
  return d;
}

// ---------------------------------------------------------------- statistics
let stats = null;

function change(now, before, days) {
  if (before == null) return null;
  if (!before && !now) return el("span", { class: "dash-delta muted" }, "–");
  if (!before) return el("span", { class: "dash-delta up", title: `None in the previous ${days} days` }, "▲ new");
  const pct = Math.round(((now - before) / before) * 100);
  return el("span", { class: `dash-delta ${pct > 0 ? "up" : pct < 0 ? "down" : "muted"}`, title: `Compared with the previous ${days} days` },
    pct > 0 ? `▲ ${pct}%` : pct < 0 ? `▼ ${-pct}%` : "same");
}

function renderTiles(s) {
  const t = s.totals, b = s.before, days = RANGE_DAYS[s.range];
  const tile = (label, value, delta, sub) => el("div", { class: "dash-tile" },
    el("div", { class: "dash-tile-label muted small" }, label),
    el("div", { class: "dash-tile-value" }, value, delta),
    sub ? el("div", { class: "dash-tile-sub muted small" }, sub) : null);
  $("tiles").replaceChildren(
    tile("Time read", duration(t.seconds), change(t.seconds, b?.seconds, days)),
    tile("Pages read", fmt(t.pages), change(t.pages, b?.pages, days)),
    tile("Galleries finished", fmt(t.finished), change(t.finished, b?.finished, days)),
    tile("Days read", fmt(t.days), change(t.days, b?.days, days),
      s.streak ? `${plural(s.streak, "day", "days")} in a row` : "No streak going"));
}

const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}
// A bar with its top corners rounded, standing on the baseline.
function barPath(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`;
}
// A tidy top for the scale, in minutes, whose half is tidy too: 10m (5m), 20m, 30m, 1h, 2h, …
function niceMax(minutes) {
  for (const n of [10, 20, 30, 60, 120, 240, 360, 480, 720, 960, 1440, 2880, 5760, 10080])
    if (minutes <= n) return n;
  return Math.ceil(minutes / 1440) * 1440;
}

function bucketLabel(b, long = false) {
  if (stats.per === "week") return `Week of ${dateLabel(b.date, { month: "short", day: "numeric", ...(long ? { year: "numeric" } : {}) })}`;
  return dateLabel(b.date, long ? { weekday: "short", month: "short", day: "numeric", year: "numeric" } : { month: "short", day: "numeric" });
}

function renderChart() {
  const s = stats, box = $("chart");
  const empty = !s.totals.seconds && !s.totals.pages;
  $("chart-title").textContent = `Time read per ${s.per}`;
  $("chart-empty").hidden = !empty;
  box.hidden = empty;
  $("chart-table-box").hidden = empty;
  if (empty) return;
  const W = Math.max(320, box.clientWidth), H = 220;
  const pad = { l: 44, r: 8, t: 10, b: 24 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const n = s.buckets.length;
  const top = niceMax(Math.max(...s.buckets.map((b) => b.seconds / 60), 1));
  const slot = iw / n;
  const gap = Math.min(2, slot * 0.2); // a 2px gap between bars (less when they're very thin)
  const bw = Math.max(1, slot - gap);
  const y = (min) => pad.t + ih - (min / top) * ih;
  const chart = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `Time read per ${s.per}, ${bucketLabel(s.buckets[0])} to ${bucketLabel(s.buckets[n - 1])}` });
  // Grid and scale: 0, half and the top.
  for (const v of [0, top / 2, top]) {
    chart.append(svg("line", { x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v), class: v ? "dash-grid" : "dash-axis" }));
    const t = svg("text", { x: pad.l - 6, y: y(v) + 4, "text-anchor": "end", class: "dash-tick" });
    t.textContent = v ? duration(v * 60) : "0";
    chart.append(t);
  }
  // Bars, each with a hit area the full height of its slot for hovering.
  s.buckets.forEach((b, i) => {
    const x = pad.l + i * slot + gap / 2, min = b.seconds / 60;
    if (min > 0) {
      const h = Math.max(2, (min / top) * ih);
      chart.append(svg("path", { d: barPath(x, pad.t + ih - h, bw, h, 4), class: "dash-bar" }));
    }
    const hit = svg("rect", { x: pad.l + i * slot, y: pad.t, width: slot, height: ih, class: "dash-hit", "data-i": i });
    chart.append(hit);
  });
  // Dates along the bottom: the first, the last, and a few between that fit.
  const every = Math.max(1, Math.ceil(n / Math.floor(iw / 70)));
  s.buckets.forEach((b, i) => {
    if (i % every && i !== n - 1) return;
    if (i !== n - 1 && n - 1 - i < every * 0.6) return; // (not crowding the last one)
    const t = svg("text", { x: pad.l + i * slot + slot / 2, y: H - 6, "text-anchor": "middle", class: "dash-tick" });
    t.textContent = stats.per === "week" ? dateLabel(b.date, { month: "short", day: "numeric" }) : dateLabel(b.date, { month: "short", day: "numeric" });
    chart.append(t);
  });
  box.replaceChildren(chart);

  const tip = $("chart-tip");
  chart.addEventListener("mousemove", (e) => {
    const hit = e.target.closest(".dash-hit");
    chart.querySelectorAll(".dash-hit.on").forEach((h) => h !== hit && h.classList.remove("on"));
    if (!hit) { tip.hidden = true; return; }
    hit.classList.add("on");
    const b = s.buckets[+hit.dataset.i];
    tip.replaceChildren(el("div", { class: "dash-tip-h" }, bucketLabel(b, true)),
      el("div", {}, b.seconds || b.pages ? `${duration(b.seconds)} · ${plural(b.pages, "page", "pages")} · ${plural(b.galleries, "gallery", "galleries")}` : "No reading"));
    tip.hidden = false;
    const r = hit.getBoundingClientRect();
    tip.style.left = `${Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, r.left + r.width / 2 - tip.offsetWidth / 2))}px`;
    tip.style.top = `${Math.max(4, box.getBoundingClientRect().top - tip.offsetHeight - 6)}px`;
  });
  chart.addEventListener("mouseleave", () => {
    tip.hidden = true;
    chart.querySelectorAll(".dash-hit.on").forEach((h) => h.classList.remove("on"));
  });

  // The same numbers as a table (days with reading only).
  const rows = s.buckets.filter((b) => b.seconds || b.pages);
  $("chart-table").replaceChildren(el("table", { class: "dash-table small" },
    el("thead", {}, el("tr", {}, el("th", {}, s.per === "week" ? "Week" : "Day"), el("th", {}, "Time"), el("th", {}, "Pages"), el("th", {}, "Galleries"))),
    el("tbody", {}, rows.map((b) => el("tr", {}, el("td", {}, bucketLabel(b, true)), el("td", {}, duration(b.seconds)),
      el("td", {}, fmt(b.pages)), el("td", {}, fmt(b.galleries)))))));
}

function renderTop(box, list, kind) {
  if (!list.length) {
    box.replaceChildren(el("p", { class: "muted small" }, `The ${kind === "studio" ? "studios" : "performers"} of what you read in this range show up here.`));
    return;
  }
  const most = Math.max(...list.map((e) => e.seconds), 1);
  box.replaceChildren(...list.map((e) => {
    const pic = e.picture ? el("img", { src: e.picture, alt: "", loading: "lazy" })
      : e.stand_in ? el("img", { src: imageUrl(e.stand_in, "thumbnail"), alt: "", loading: "lazy" }) : el("span", {});
    const name = e.disambiguation ? `${e.name} (${e.disambiguation})` : e.name;
    return el("a", { class: "dash-top-row", href: `/library/${kind}/${e.id}`, title: name },
      el("div", { class: "dash-top-pic" }, pic),
      el("div", { class: "dash-top-main" },
        el("div", { class: "dash-top-name" }, name),
        el("div", { class: "dash-top-bar" }, el("div", { style: `width:${Math.max(2, (e.seconds / most) * 100)}%` }))),
      el("div", { class: "dash-top-num muted small" }, duration(e.seconds), el("br"), plural(e.read_galleries, "gallery", "galleries")));
  }));
}

async function loadStats(range) {
  localStorage.setItem(RANGE_KEY, range);
  for (const b of $("range").querySelectorAll("button")) b.classList.toggle("on", b.dataset.value === range);
  $("stats").classList.add("loading");
  try {
    stats = await api(`/api/library/stats?range=${range}&tz=${-new Date().getTimezoneOffset()}`);
  } catch (e) { toast(e.message, true); return; } finally { $("stats").classList.remove("loading"); }
  const s = stats;
  const md = { month: "short", day: "numeric" }, mdy = { ...md, year: "numeric" };
  const years = s.from.slice(0, 4) !== s.to.slice(0, 4); // (spanning New Year: both dates get theirs)
  $("stats-note").textContent = s.range === "all" ? `since ${dateLabel(s.from, mdy)}`
    : `${dateLabel(s.from, years ? mdy : md)} – ${dateLabel(s.to, years ? mdy : md)}`;
  renderTiles(s);
  renderChart();
  renderTop($("top-studios"), s.studios, "studio");
  renderTop($("top-performers"), s.performers, "performer");
  $("reread-row").replaceChildren(...s.reread.map((g) => galleryCard(g, { ratingSystem: settings.rating_system,
    meta: `Read ${times(g.progress?.reads || 0)}` })));
  $("reread-empty").hidden = s.reread.length > 0;
}

// ---------------------------------------------------------------- start
async function init() {
  libraryTabs("dashboard");
  for (const row of ["continue-row", "finished-row", "reread-row"]) {
    $(row).classList.add("lib-grid-row");
  }
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("lib-main"),
               storageKey: "library-cover-size", fallback: 170 });
  settings = await loadSettings().catch(() => ({}));
  let d;
  try {
    d = await loadShelves();
  } catch (e) {
    $("error").textContent = e.message;
    $("error").hidden = false;
    return;
  }
  if (d.stats) {
    $("range").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) loadStats(b.dataset.value); });
    let resizeTimer;
    window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => stats && renderChart(), 150); });
    await loadStats(localStorage.getItem(RANGE_KEY) in RANGE_DAYS || localStorage.getItem(RANGE_KEY) === "all"
      ? localStorage.getItem(RANGE_KEY) : "30d");
  }
}

init().catch((e) => toast(e.message, true));
