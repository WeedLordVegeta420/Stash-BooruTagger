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
const duration = readTime; // (library-common.js)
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

// Want to Read: the queue's first dozen, in order; the cover opens the reader, × takes it off.
function wantCard(g, n) {
  const remove = el("button", { type: "button", class: "lib-shelf-x", title: "Take off Want to Read",
    "aria-label": "Take off Want to Read", onclick: async (e) => {
      e.preventDefault(); e.stopPropagation();
      try { await api("/api/want/remove", { method: "POST", body: { gallery_ids: [g.id] } }); } catch (err) { toast(err.message, true); return; }
      await loadShelves();
      toast("Taken off Want to Read", false, { label: "Undo", run: async () => {
        try { await api("/api/want/add", { method: "POST", body: { gallery_ids: [g.id], at: n } }); await loadShelves(); }
        catch (err) { toast(err.message, true); }
      } });
    } }, "×");
  return galleryCard({ ...g, want: null }, { ratingSystem: settings.rating_system, coverHref: `/read/${g.id}`, corner: remove,
    meta: [`#${n + 1}`, g.circle || g.studio?.name, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].filter(Boolean).join(" · ") });
}

// On Deck: the next part of each series you've started (the cover opens the reader).
function deckCard(g) {
  const d = g.deck;
  return galleryCard(g, { ratingSystem: settings.rating_system, coverHref: `/read/${g.id}`,
    meta: `Part ${fmt(d.part)} of ${fmt(d.parts)} · ${d.series.name}` });
}

function finishedCard(g) {
  const again = el("button", { type: "button", class: "lib-again", title: "Read it again from the start",
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); location.href = `/read/${g.id}?page=1`; } }, "Read again");
  // (How many times is on the cover's badge: "✓ Finished ×2".)
  return galleryCard(g, { ratingSystem: settings.rating_system, corner: again, meta: `Finished ${ago(g.at)}` });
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
  const w = d.want;
  $("want").hidden = !w;
  if (w) {
    $("want-row").replaceChildren(...w.items.map(wantCard));
    $("want-note").textContent = w.count > w.items.length ? `${fmt(w.items.length)} of ${fmt(w.count)}` : w.count ? `(${fmt(w.count)})` : "";
    $("want-empty").hidden = w.items.length > 0;
  }
  const k = d.deck;
  $("deck").hidden = !k;
  if (k) {
    $("deck-row").replaceChildren(...k.items.map(deckCard));
    $("deck-note").textContent = k.count > k.items.length ? `${fmt(k.items.length)} of ${fmt(k.count)}` : "";
    $("deck-empty").hidden = k.items.length > 0;
  }
  const f = d.finished;
  $("finished").hidden = !f;
  if (f) {
    $("finished-row").replaceChildren(...f.items.map(finishedCard));
    $("finished-empty").hidden = f.items.length > 0;
  }
  $("stats").hidden = !d.stats;
  shelvesShown = !!(c || f || w || k || d.stats);
  showAllHidden();
  return d;
}
let shelvesShown = false, savedShown = 0;
const showAllHidden = () => { $("all-hidden").hidden = shelvesShown || savedShown > 0; };

// ---------------------------------------------------------------- saved filters
// Each a shelf: its list's first dozen, fetched like its page does (app/savedfilters.py). Its header
// has See all, ✎ rename, ↑ ↓, Hide and ✕; hidden ones are listed underneath to show again.
const SHELF = 12;  // (like the other shelves)
let savedEls = new Map();  // saved filter id -> its shelf, as drawn
const SAVED_FETCH = {
  galleries: { url: "/api/library/galleries", per: 30 },
  images: { url: "/api/library/images", per: 60 },
  studios: { url: "/api/library/studios", per: 30 },
  performers: { url: "/api/library/performers", per: 30 },
};
const SAVED_ICON = { galleries: "▦", images: "🖼", studios: "🏢", performers: "👤", series: "▤", collections: "🗂" };
async function loadSaved() {
  let all;
  try { all = await api("/api/saved-filters"); } catch (e) { toast(e.message, true); return; }
  const shown = all.filter((f) => f.shown), hidden = all.filter((f) => !f.shown);
  savedShown = shown.length;
  showAllHidden();
  // (A shelf whose name and filter haven't changed keeps what it shows: moving or hiding another
  // doesn't refetch it, or reshuffle a random one.)
  const keep = new Map();
  $("saved-shelves").replaceChildren(...shown.map((f, i) => {
    const old = savedEls.get(f.id);
    const sec = old && old.name === f.name && old.query === f.query ? old.sec : savedShelf(f, i, shown.length);
    sec.querySelector("[title='Move up']").disabled = i === 0;
    sec.querySelector("[title='Move down']").disabled = i === shown.length - 1;
    keep.set(f.id, { name: f.name, query: f.query, sec });
    return sec;
  }));
  savedEls = keep;
  $("saved-hidden").hidden = !hidden.length;
  $("saved-hidden").replaceChildren(...(hidden.length ? ["Saved filters not on the Dashboard: ",
    ...hidden.flatMap((f, i) => [i ? " · " : "", el("a", { href: f.href }, f.name), " ",
      el("button", { type: "button", class: "link small", title: "Show it as a shelf again", onclick: () => setShown(f, true) }, "Show")])] : []));
}
async function setShown(f, shown) {
  try { await api(`/api/saved-filters/${f.id}`, { method: "PATCH", body: { shown } }); } catch (e) { toast(e.message, true); return; }
  await loadSaved();
  if (!shown) toast(`“${f.name}” is off the Dashboard (Show brings it back; it stays in ★ Saved)`, false,
    { label: "Undo", run: () => setShown(f, true) });
}
function savedShelf(f, at, count) {
  const row = el("div", { class: "dash-row lib-grid-row" });
  const note = el("span", { class: "muted small" });
  const empty = el("p", { class: "muted small", hidden: true }, "Nothing matches it right now.");
  const act = (label, title, run, disabled) => el("button", { type: "button", class: "link small", title, disabled, onclick: run }, label);
  const sec = el("section", { class: "dash-section saved-shelf" },
    el("div", { class: "dash-head" },
      el("h3", { class: "gal-h" }, `${SAVED_ICON[f.kind]} ${f.name} `, note),
      el("span", { class: "saved-acts" },
        act("✎", "Rename", () => rename(f)),
        act("↑", "Move up", () => move(f, -1)),
        act("↓", "Move down", () => move(f, 1)),
        act("Hide", "Take it off the Dashboard (it stays in the list's ★ Saved)", () => setShown(f, false)),
        act("✕", "Delete this saved filter", () => remove(f))),
      el("a", { class: "small", href: f.href }, "See all")),
    row, empty);
  fillShelf(f, row, note, empty);
  return sec;
}
async function fillShelf(f, row, note, empty) {
  if (f.kind === "series" || f.kind === "collections") return fillListShelf(f, row, note, empty);
  const how = SAVED_FETCH[f.kind];
  const p = new URLSearchParams(f.query);
  p.set("page", "1");
  p.set("per_page", how.per);
  if (p.get("sort") === "random") p.set("seed", Math.floor(Math.random() * 1e6));
  let d;
  row.classList.add("loading");
  try { d = await api(`${how.url}?${p}`); }
  catch (e) { row.classList.remove("loading"); empty.textContent = e.message; empty.hidden = false; return; }
  row.classList.remove("loading");
  const items = (d.items || []).slice(0, SHELF);
  const system = settings.rating_system;
  row.replaceChildren(...items.map((x) => f.kind === "galleries"
    ? (x.series_card ? seriesCard(x.series_card, { ratingSystem: system }) : galleryCard(x, { ratingSystem: system }))
    : f.kind === "images" ? imageTile(x, system) : personCard(x, { ratingSystem: system })));
  empty.hidden = items.length > 0;
  if (d.count != null && d.count > items.length) note.textContent = `${fmt(items.length)} of ${fmt(d.count)}`;
}
// Series and Collections: every one comes, filtered and sorted here as their page does.
async function fillListShelf(f, row, note, empty) {
  const p = new URLSearchParams(f.query), kind = f.kind === "series" ? "series" : "collection";
  let all;
  row.classList.add("loading");
  try { all = await api("/api/lists?" + new URLSearchParams({ kind, q: p.get("q") || "" })); }
  catch (e) { row.classList.remove("loading"); empty.textContent = e.message; empty.hidden = false; return; }
  row.classList.remove("loading");
  const sort = p.get("sort") || "updated";
  const shown = filterSortLists(all, { status: p.get("status") || "", rating: kind === "series" ? Number(p.get("rating") || 0) : 0,
    favorites: kind === "series" && p.get("favorites") === "true", sort, dir: p.get("direction"),
    seed: 1 + Math.floor(Math.random() * 1e9) });
  const items = shown.slice(0, SHELF);
  row.replaceChildren(...items.map((s) => kind === "series" ? seriesCard(s, { ratingSystem: settings.rating_system }) : collectionCard(s)));
  empty.hidden = items.length > 0;
  if (shown.length > items.length) note.textContent = `${fmt(items.length)} of ${fmt(shown.length)}`;
}
function imageTile(img, system) {
  return el("a", { class: "lib-card", href: `/library/image/${img.id}`, title: img.title || "" },
    el("div", { class: "lib-cover" }, el("img", { src: imageUrl(img.id, "thumbnail"), alt: "", loading: "lazy" }),
      ratingBanner(img.rating100, system)),
    el("div", { class: "lib-card-name" }, img.title || `Image ${img.id}`));
}
async function rename(f) {
  const name = el("input", { type: "text", maxlength: 80, value: f.name });
  setTimeout(() => name.select());
  const go = await askDialog("Rename the saved filter", [el("label", { class: "series-field" }, "Name", name)],
    [{ label: "Rename", value: true, class: "primary" }, { label: "Cancel", value: false }]);
  if (!go || !name.value.trim() || name.value.trim() === f.name) return;
  try { await api(`/api/saved-filters/${f.id}`, { method: "PATCH", body: { name: name.value } }); } catch (e) { toast(e.message, true); return; }
  await loadSaved();
}
async function move(f, delta) {
  try { await api(`/api/saved-filters/${f.id}/move?delta=${delta}`, { method: "POST" }); } catch (e) { toast(e.message, true); return; }
  await loadSaved();
}
async function remove(f) {
  let gone;
  try { gone = await api(`/api/saved-filters/${f.id}`, { method: "DELETE" }); } catch (e) { toast(e.message, true); return; }
  await loadSaved();
  toast(`Deleted “${f.name}”`, false, { label: "Undo", run: async () => {
    try { await api("/api/saved-filters", { method: "POST", body: { kind: gone.kind, name: gone.name, query: gone.query, shown: gone.shown, position: gone.position } }); }
    catch (e) { toast(e.message, true); return; }
    await loadSaved();
  } });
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

// A bar per day (or week) for one measure, with a hover tip and the same numbers as a table.
// opts: {box, title, empty, tableBox, table, value(b) -> number, top(max) -> scale top, tick(v) -> text,
//        tip(b) -> text, columns: [[heading, (b) -> text]], label}
function drawBars(opts) {
  const s = stats, box = opts.box;
  const n = s.buckets.length;
  const W = Math.max(320, box.clientWidth), H = 220;
  const pad = { l: 44, r: 8, t: 10, b: 24 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const top = opts.top(Math.max(...s.buckets.map(opts.value), 0));
  const slot = iw / n;
  const gap = Math.min(2, slot * 0.2); // a 2px gap between bars (less when they're very thin)
  const bw = Math.max(1, slot - gap);
  const y = (v) => pad.t + ih - (v / top) * ih;
  const chart = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `${opts.label} per ${s.per}, ${bucketLabel(s.buckets[0])} to ${bucketLabel(s.buckets[n - 1])}` });
  // Grid and scale: 0, half and the top.
  for (const v of [0, top / 2, top]) {
    chart.append(svg("line", { x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v), class: v ? "dash-grid" : "dash-axis" }));
    const t = svg("text", { x: pad.l - 6, y: y(v) + 4, "text-anchor": "end", class: "dash-tick" });
    t.textContent = v ? opts.tick(v) : "0";
    chart.append(t);
  }
  // Bars, each with a hit area the full height of its slot for hovering.
  s.buckets.forEach((b, i) => {
    const x = pad.l + i * slot + gap / 2, v = opts.value(b);
    if (v > 0) {
      const h = Math.max(2, (v / top) * ih);
      chart.append(svg("path", { d: barPath(x, pad.t + ih - h, bw, h, 4), class: "dash-bar" }));
    }
    chart.append(svg("rect", { x: pad.l + i * slot, y: pad.t, width: slot, height: ih, class: "dash-hit", "data-i": i }));
  });
  // Dates along the bottom: the first, the last, and a few between that fit.
  const every = Math.max(1, Math.ceil(n / Math.floor(iw / 70)));
  s.buckets.forEach((b, i) => {
    if (i % every && i !== n - 1) return;
    if (i !== n - 1 && n - 1 - i < every * 0.6) return; // (not crowding the last one)
    const t = svg("text", { x: pad.l + i * slot + slot / 2, y: H - 6, "text-anchor": "middle", class: "dash-tick" });
    t.textContent = dateLabel(b.date, { month: "short", day: "numeric" });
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
    tip.replaceChildren(el("div", { class: "dash-tip-h" }, bucketLabel(b, true)), el("div", {}, opts.tip(b)));
    tip.hidden = false;
    const r = hit.getBoundingClientRect();
    tip.style.left = `${Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, r.left + r.width / 2 - tip.offsetWidth / 2))}px`;
    tip.style.top = `${Math.max(4, box.getBoundingClientRect().top - tip.offsetHeight - 6)}px`;
  });
  chart.addEventListener("mouseleave", () => {
    tip.hidden = true;
    chart.querySelectorAll(".dash-hit.on").forEach((h) => h.classList.remove("on"));
  });

  // The same numbers as a table (only the days with something).
  const rows = s.buckets.filter((b) => opts.value(b) || (opts.keep && opts.keep(b)));
  opts.table.replaceChildren(el("table", { class: "dash-table small" },
    el("thead", {}, el("tr", {}, el("th", {}, s.per === "week" ? "Week" : "Day"), ...opts.columns.map(([h]) => el("th", {}, h)))),
    el("tbody", {}, rows.map((b) => el("tr", {}, el("td", {}, bucketLabel(b, true)), ...opts.columns.map(([, f]) => el("td", {}, f(b))))))));
}

// A tidy top for a count scale whose half is tidy too: 2 (1), 4, 10, 20, 40, 100, …
function niceCount(n) {
  for (let m = 1; ; m *= 10) for (const k of [2, 4, 10]) if (n <= k * m) return k * m;
}

function renderChart() {
  const s = stats;
  const empty = !s.totals.seconds && !s.totals.pages;
  $("chart-title").textContent = `Time read per ${s.per}`;
  $("chart-empty").hidden = !empty;
  $("chart").hidden = empty;
  $("chart-table-box").hidden = empty;
  if (!empty) {
    drawBars({ box: $("chart"), table: $("chart-table"), label: "Time read", value: (b) => b.seconds / 60,
      top: (max) => niceMax(Math.max(max, 1)), tick: (v) => duration(v * 60), keep: (b) => b.pages,
      tip: (b) => b.seconds || b.pages ? `${duration(b.seconds)} · ${plural(b.pages, "page", "pages")} · ${plural(b.galleries, "gallery", "galleries")}` : "No reading",
      columns: [["Time", (b) => duration(b.seconds)], ["Pages", (b) => fmt(b.pages)], ["Galleries", (b) => fmt(b.galleries)]] });
  }
  if (s.o) {
    const none = !s.buckets.some((b) => b.o);
    $("o-chart-title").textContent = `💦 per ${s.per}`;
    $("o-chart-empty").hidden = !none;
    $("o-chart").hidden = none;
    $("o-chart-table-box").hidden = none;
    if (!none) {
      drawBars({ box: $("o-chart"), table: $("o-chart-table"), label: "💦 added", value: (b) => Math.max(0, b.o),
        top: (max) => niceCount(Math.max(max, 1)), tick: (v) => fmt(v), keep: (b) => b.o,
        tip: (b) => b.o ? `💦 ${fmt(b.o)}` : "None", columns: [["💦", (b) => fmt(b.o)]] });
    }
  }
}

// A ranked list with bars: studios or performers (with their pictures), or tags.
// opts: {empty, href(e), name(e), value(e), num(e) -> [lines], pic: bool}
function renderRanked(box, list, opts) {
  if (!list.length) {
    box.replaceChildren(el("p", { class: "muted small" }, opts.empty));
    return;
  }
  const most = Math.max(...list.map(opts.value), 1);
  box.replaceChildren(...list.map((e) => {
    const pic = !opts.pic ? null : e.picture ? el("img", { src: e.picture, alt: "", loading: "lazy" })
      : e.stand_in ? el("img", { src: imageUrl(e.stand_in, "thumbnail"), alt: "", loading: "lazy" }) : el("span", {});
    const name = opts.name(e);
    return el("a", { class: "dash-top-row" + (opts.pic ? "" : " no-pic"), href: opts.href(e), title: name },
      pic ? el("div", { class: "dash-top-pic" }, pic) : null,
      el("div", { class: "dash-top-main" },
        el("div", { class: "dash-top-name" }, name),
        el("div", { class: "dash-top-bar" }, el("div", { style: `width:${Math.max(2, (opts.value(e) / most) * 100)}%` }))),
      el("div", { class: "dash-top-num muted small" }, ...opts.num(e).flatMap((line, i) => i ? [el("br"), line] : [line])));
  }));
}

const personName = (e) => e.disambiguation ? `${e.name} (${e.disambiguation})` : e.name;
const readNums = (e) => [duration(e.seconds), plural(e.read_galleries, "gallery", "galleries")];

function renderTop(box, list, kind) {
  renderRanked(box, list, { pic: true, href: (e) => `/library/${kind}/${e.id}`, name: personName, value: (e) => e.seconds,
    num: readNums, empty: `The ${kind === "studio" ? "studios" : "performers"} of what you read in this range show up here.` });
}

// Longer spans: minutes, hours, then days.
function span(sec) {
  if (sec < 3600) return duration(sec);
  if (sec < 48 * 3600) return `${Math.round(sec / 3600)}h`;
  return `${Math.round(sec / 86400)} days`;
}

function tile(label, value, delta, sub) {
  return el("div", { class: "dash-tile" },
    el("div", { class: "dash-tile-label muted small" }, label),
    el("div", { class: "dash-tile-value" }, value, delta),
    sub ? el("div", { class: "dash-tile-sub muted small" }, sub) : null);
}

function renderCompletion(s) {
  const c = s.completion;
  $("comp-tiles").replaceChildren(
    tile("Galleries started", fmt(c.started), null, "opened for the first time"),
    tile("Finished", fmt(c.finished), null, c.finished > c.read_through ? `for the first time · ${fmt(c.finished - c.read_through)} marked as read` : "for the first time"),
    tile("In one sitting", fmt(c.one_sitting), null, c.read_through ? `of ${plural(c.read_through, "gallery", "galleries")} read to the end` : "of those read to the end"),
    tile("Time to finish", c.median_seconds == null ? "–" : span(c.median_seconds), null, "typical: first opened to last page"));
}

function renderO(s) {
  const o = s.o;
  $("o-box").hidden = !o;
  if (!o) return;
  const days = RANGE_DAYS[s.range];
  const startTs = new Date(`${s.from}T00:00:00`).getTime() / 1000;
  const partial = o.since && o.since > startTs;
  $("o-note").textContent = !o.since ? "" : partial ? `counted since ${new Date(o.since * 1000).toLocaleDateString()}` : "";
  $("o-tiles").replaceChildren(
    tile("💦 added", fmt(o.added), partial ? null : change(o.added, o.before, days),
      !o.since ? "counting starts now" : partial ? "Stash doesn't date O counts, so only since the app started counting" : null),
    tile("💦 per hour read", o.per_hour == null ? "–" : o.per_hour.toFixed(1), null,
      o.per_hour == null ? (partial ? "not enough reading since counting began" : "not enough reading in this range")
        : `in ${duration(o.per_hour_seconds)} read${partial ? " since counting began" : ""}`),
    tile("💦 in your library", fmt(o.total), null, `on ${plural(o.images, "image", "images")} in ${plural(o.galleries, "gallery", "galleries")}`));
  const oNum = (e) => [`💦 ${fmt(e.o)}`];
  renderRanked($("o-studios"), o.studios, { pic: true, href: (e) => `/library/studio/${e.id}`, name: personName, value: (e) => e.o, num: oNum,
    empty: "Studios whose images have O counts show up here." });
  renderRanked($("o-performers"), o.performers, { pic: true, href: (e) => `/library/performer/${e.id}`, name: personName, value: (e) => e.o, num: oNum,
    empty: "Performers whose images have O counts show up here." });
  $("o-top-row").replaceChildren(...o.top.map((g) => galleryCard(g, { ratingSystem: settings.rating_system })));
  $("o-top-empty").hidden = o.top.length > 0;
  $("o-dense-row").replaceChildren(...o.dense.map((g) => galleryCard(g, { ratingSystem: settings.rating_system,
    meta: `💦 ${fmt(g.o)} in ${plural(g.pages, "page", "pages")} · 1 per ${fmt(Math.max(1, Math.round(1 / g.per_page)))}` })));
  $("o-dense-empty").hidden = o.dense.length > 0;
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
  renderRanked($("top-tags"), s.tags, { pic: true, href: (e) => `/library/tag/${e.id}`, name: (e) => e.name,
    value: (e) => e.seconds, num: readNums, empty: "The tags of the galleries you read in this range show up here." });
  renderCompletion(s);
  renderO(s);
  $("reread-row").replaceChildren(...s.reread.map((g) => galleryCard(g, { ratingSystem: settings.rating_system,
    meta: `Read ${times(g.progress?.reads || 0)}` })));
  $("reread-empty").hidden = s.reread.length > 0;
}

// ---------------------------------------------------------------- start
async function init() {
  for (const row of ["continue-row", "deck-row", "want-row", "finished-row", "reread-row", "o-top-row", "o-dense-row"]) {
    $(row).classList.add("lib-grid-row");
  }
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("lib-main"),
               storageKey: "library-cover-size", fallback: 170 });
  settings = await loadSettings().catch(() => ({}));
  let d;
  try {
    d = await loadShelves();
    loadSaved();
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
