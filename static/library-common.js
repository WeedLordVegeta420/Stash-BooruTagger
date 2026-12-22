"use strict";
// Shared by the library pages (library.js, gallery.js, reader.js).

const $ = (id) => document.getElementById(id);
const fmt = (n) => (n ?? 0).toLocaleString();

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  const detail = body && body.detail;
  if (!r.ok) throw new Error((typeof detail === "string" ? detail : detail && JSON.stringify(detail)) || body || `HTTP ${r.status}`);
  return body;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  // (Flattened all the way: a list of [separator, link] pairs would otherwise be written out as text.)
  for (const c of children.flat(Infinity)) if (c != null && c !== false) e.append(c);
  return e;
}

let toastTimer;
// action: {label, run} adds a button (e.g. Undo), and the message stays a little longer.
function toast(msg, isErr = false, action = null) {
  const t = $("toast");
  t.replaceChildren(msg, ...(action ? [el("button", { type: "button", class: "toast-action", onclick: () => {
    t.hidden = true;
    action.run();
  } }, action.label)] : []));
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : action ? 6000 : 3000);
}

const imageUrl = (id, kind = "image") => `/api/image/${id}/file?kind=${kind}`;

// Ratings are entered as the Settings choose (5 stars, 10 stars or 0.0-10.0); Stash stores 0-100.
function ratingText(r100, system) {
  if (r100 == null) return "";
  if (system === "stars5") return "★".repeat(Math.round(r100 / 20)) + "☆".repeat(5 - Math.round(r100 / 20));
  if (system === "stars10") return `${Math.round(r100 / 10)}/10 ★`;
  return `${(r100 / 10).toFixed(1)} ★`;
}
// The decimal rating as a ribbon across a card's top left corner, coloured as Stash colours it.
// Hovering the card hides it, to see the picture whole.
function ratingBanner(r100, system) {
  if (r100 == null) return null;
  // Always the decimal rating (out of 10), whatever the rating system; the tooltip has it the system's way.
  return el("span", { class: "rating-banner" + (r100 >= 100 ? " top" : ""), style: `--rc: ${ratingColor(r100)}`,
                      title: `Rating: ${ratingText(r100, system)}` }, (r100 / 10).toFixed(1));
}
// Its colour: Stash's own, one for each half point (grey at 0, through tan, gold and orange, to red),
// except 10.0, which has one of its own (.rating-banner.top).
const RATING_COLORS = ["#939393", "#9b8c7d", "#9e8974", "#a48363", "#a7805b", "#af7944", "#b47435", "#bd8e2f", "#c39f2b",
  "#cbb526", "#d2ca20", "#dfb617", "#e7a811", "#eca00e", "#f39409", "#fa8804", "#ff8000", "#ff6a07", "#ff4812", "#ff2409", "#ff0000"];
function ratingColor(r100) {
  return RATING_COLORS[Math.max(0, Math.min(20, Math.trunc(r100 / 5)))];
}
function ratingChoices(system) {
  if (system === "stars5") return [1, 2, 3, 4, 5].map((n) => [n * 20, "★".repeat(n)]);
  if (system === "stars10") return [...Array(10)].map((_, i) => [(i + 1) * 10, `${i + 1}/10`]);
  return [...Array(10)].map((_, i) => [(i + 1) * 10, `${i + 1}.0`]);
}

// The rating filters' choices: "≥ 1" to "≥ 5" (5 stars) or "≥ 10" (10 stars, decimal).
function ratingFilterChoices(system) {
  const steps = system === "stars5" ? 5 : 10;
  return [...Array(steps)].map((_, i) => [(i + 1) * (100 / steps), `≥ ${i + 1}`]);
}

// "Page 14 of 26" / "Finished · Read 2 Times" / "Finished · Rereading (Page 5 of 26)".
function progressText(p) {
  if (!p) return "";
  const at = `Page ${fmt(p.page + 1)} of ${fmt(p.pages)}`;
  if (!p.finished) return at;
  return ["Finished", p.reads > 1 ? `Read ${fmt(p.reads)} Times` : "", p.rereading ? `Rereading (${at})` : ""]
    .filter(Boolean).join(" · ");
}
// Where reading goes on from: a first read under way, or a reread of a finished gallery.
const inProgress = (p) => !!p && (!p.finished || p.rereading);

// Whether an input event put a whole suggestion in the box (picked from the list), not typing: an
// exact match is taken at once only then, so "Cum on Back" can be typed past the tag "Cum" (Enter
// takes what's typed). Browsers mark a picked suggestion as replacement text, or not at all.
const chosen = (e) => !e.inputType || e.inputType === "insertReplacementText";

// A box to pick one studio, performer or tag by typing (searching Stash), shown as a removable chip
// once picked. onChange(value) with {id, name} or null.
function entityPicker(box, { label, search, value, onChange }) {
  let current = value;
  let matches = [];
  let timer;
  const render = () => {
    if (current) {
      box.replaceChildren(el("span", { class: "pick-chip", title: label },
        el("span", { class: "muted small" }, label + ": "), current.name,
        el("button", { type: "button", class: "pick-x", title: `Any ${label.toLowerCase()}`,
                       onclick: () => { current = null; render(); onChange(null); } }, "×")));
      return;
    }
    const input = el("input", { type: "search", list: "pick-options", placeholder: `${label}…`, class: "picker-input" });
    const pick = () => matches.find((m) => m.name.toLowerCase() === input.value.trim().toLowerCase());
    input.addEventListener("input", (e) => {
      const found = chosen(e) && pick();
      if (found) { current = found; render(); onChange(found); return; }
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = input.value.trim();
        if (!q) return;
        matches = await api(`${search}?` + new URLSearchParams({ q, limit: 20 })).catch(() => []);
        if (document.activeElement === input) {
          $("pick-options").replaceChildren(...matches.map((m) => el("option", { value: m.name })));
        }
      }, 200);
    });
    input.addEventListener("focus", () => $("pick-options").replaceChildren());
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && pick()) { current = pick(); render(); onChange(current); }
    });
    box.replaceChildren(input);
  };
  render();
  return { set(v) { current = v; render(); } };
}

// Tag chips for filtering: each is "must have" (+) or "must not have" (−); click its sign to switch,
// × to drop it. With two or more "must have" chips, a switch picks all of them or any of them.
// value: {tags: [{id, name, not}], any}; onChange gets the same shape.
function tagChips(box, { value, onChange }) {
  let tags = [...(value?.tags || [])];
  let any = !!value?.any;
  let matches = [];
  let timer;
  const changed = () => { render(); onChange({ tags: [...tags], any }); };
  const render = () => {
    const input = el("input", { type: "search", list: "pick-options", placeholder: "Tag…", class: "picker-input",
      title: "Add a tag to filter by (then click its + or − to switch must have / must not have)" });
    const pick = () => matches.find((m) => m.name.toLowerCase() === input.value.trim().toLowerCase());
    const add = (m) => {
      if (!tags.some((x) => x.id === m.id)) tags.push({ id: m.id, name: m.name, not: false });
      changed();
      box.querySelector(".picker-input")?.focus();
    };
    input.addEventListener("input", (e) => {
      const found = chosen(e) && pick();
      if (found) { add(found); return; }
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = input.value.trim();
        if (!q) return;
        matches = await api("/api/tags/search?" + new URLSearchParams({ q, limit: 20 })).catch(() => []);
        if (document.activeElement === input) $("pick-options").replaceChildren(...matches.map((m) => el("option", { value: m.name })));
      }, 200);
    });
    input.addEventListener("focus", () => $("pick-options").replaceChildren());
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && pick()) add(pick()); });
    const chips = tags.map((x) => el("span", { class: "pick-chip tag-chip" + (x.not ? " not" : ""), title: x.not ? "Must not have this tag" : "Must have this tag" },
      el("button", { type: "button", class: "tag-sign", title: x.not ? "Must not have (click: must have)" : "Must have (click: must not have)",
        "aria-label": x.not ? `Without ${x.name}: switch to with` : `With ${x.name}: switch to without`,
        onclick: () => { x.not = !x.not; changed(); } }, x.not ? "−" : "+"),
      x.name,
      el("button", { type: "button", class: "pick-x", title: "Drop this tag", "aria-label": `Drop ${x.name}`,
        onclick: () => { tags = tags.filter((y) => y !== x); changed(); } }, "×")));
    const musts = tags.filter((x) => !x.not).length;
    const mode = musts > 1 ? el("button", { type: "button", class: "tag-any", title: "Whether images need all the + tags or any one of them",
      onclick: () => { any = !any; changed(); } }, any ? "Any of +" : "All of +") : null;
    box.replaceChildren(...chips, mode || "", input);
  };
  render();
  return { set(v) { tags = [...(v?.tags || [])]; any = !!v?.any; render(); } };
}

// "Same characters and series" and "Similar content": images or galleries like this one, from their
// tags and performers in Stash and the model's tag scores (GET /api/similar/{kind}/{id}).
// kind: "image" | "gallery". Only what something is known about can be found; the rows say so.
const SIMILAR_KINDS = [["characters", "Same characters and series"], ["content", "Similar content"]];

async function similarRows(box, { kind, id, limit = 12, ratingSystem, wait, link } = {}) {
  const blocks = SIMILAR_KINDS.map(([by, label]) => {
    const count = el("span", { class: "muted small" }, " …");
    const all = el("a", { class: "small sim-all", hidden: true, ...(kind === "image"
      ? { href: `/library/images?${new URLSearchParams({ similar: id, by })}`, title: "All the images like this one, in the Images view" }
      : { href: `/library?${new URLSearchParams({ similar: id, by })}`, title: "All the galleries like this one, in the Galleries view" }) }, "See all ›");
    const row = el("div", { class: kind === "image" ? "sim-row" : "lib-grid-row sim-gal-row" });
    const block = el("div", { class: "sim-block" }, el("div", { class: "sim-head" }, el("h4", { class: "sim-h" }, label, count), all), row);
    return { by, count, all, row, block };
  });
  box.replaceChildren(...blocks.map((b) => b.block));
  if (wait) await wait; // (the image page: after the model has run, so a new image is found too)
  const what = kind === "image" ? "images" : "galleries";
  await Promise.all(blocks.map(async (b) => {
    let r;
    try {
      r = await api(`/api/similar/${kind}/${encodeURIComponent(id)}?${new URLSearchParams({ by: b.by, limit })}`);
    } catch (e) {
      b.count.textContent = "";
      b.row.replaceChildren(el("p", { class: "muted small" }, e.message));
      return;
    }
    const of = r.index ? ` among the ${fmt(kind === "image" ? r.index.images : r.index.galleries)} ${what} with tags, performers or the model's results` : "";
    const note = {
      building: "Getting ready: the similarity index is being built (the first time takes a few minutes).",
      nothing: kind === "image" ? "Nothing to go on yet: this image has no tags or performers, and the model hasn't looked at it."
        : "Nothing to go on yet: no tags or performers on this gallery or its pages, and the model hasn't looked at them.",
      no_characters: "No characters recognised.",
      no_tags: "Not enough recognised to go on.",
    }[r.state] || (r.items.length ? null : `Nothing alike enough${of}.`);
    b.count.textContent = r.state === "ok" && r.count ? ` (${r.count >= 600 ? "600+" : fmt(r.count)})` : "";
    b.all.hidden = !r.items.length;
    if (note) { b.row.replaceChildren(el("p", { class: "muted small" }, note)); return; }
    b.row.replaceChildren(...r.items.map((it) => kind === "image"
      ? el("a", { class: "sim-img", href: `/library/image/${it.id}`, title: `${it.title} · ${Math.round(it.score * 100)}% alike` },
        el("img", { src: imageUrl(it.id, "thumbnail"), alt: "", loading: "lazy" }),
        it.clip ? el("span", { class: "img-clip" }, "▶") : null)
      : galleryCard(it, { ratingSystem, href: link?.(it), meta: [`${Math.round(it.score * 100)}% alike`, `${fmt(it.pages)} pages`].join(" · ") })));
  }));
}

async function loadSettings() {
  const s = await api("/api/settings");
  if (window.applyBlur) applyBlur(s.blur_images);
  return s;
}

// A thumbnail size slider (the input, with − and + buttons a step at a time): sets --thumb (px) on
// grid, and remembers it under storageKey.
function sizeSlider({ slider, smaller, larger, grid, storageKey, fallback }) {
  const set = (px) => {
    px = Math.min(+slider.max, Math.max(+slider.min, Math.round(px / 10) * 10));
    slider.value = px;
    grid.style.setProperty("--thumb", `${px}px`);
    localStorage.setItem(storageKey, px);
  };
  set(parseInt(localStorage.getItem(storageKey), 10) || fallback);
  slider.oninput = () => set(+slider.value);
  smaller.onclick = () => set(+slider.value - 30);
  larger.onclick = () => set(+slider.value + 30);
}

// The same pager above and below a grid. The top one always shows (greyed out on a single page),
// keeping the row above the grid the same; the bottom one only when there's more than one page.
// go(n) is asked for page n; render(data) with {page, pages, count, per_page}.
function pagerPair(boxes, go) {
  let data = { page: 1, pages: 1, count: 0, per_page: 1 };
  const want = (n) => {
    const page = Math.min(data.pages, Math.max(1, Number.isFinite(n) ? Math.floor(n) : data.page));
    if (page !== data.page) go(page);
  };
  const make = (box) => {
    const button = (text, title, n) => el("button", { type: "button", title, onclick: () => want(n()) }, text);
    const p = { box, first: button("«", "First page", () => 1), prev: button("‹", "Previous page", () => data.page - 1),
      input: el("input", { type: "number", class: "page-input", min: 1, step: 1, inputmode: "numeric", title: "Type a page number and press Enter" }),
      total: el("span", { class: "muted" }), next: button("›", "Next page", () => data.page + 1),
      last: button("»", "Last page", () => data.pages), range: el("span", { class: "muted small" }) };
    p.input.onchange = () => want(parseInt(p.input.value, 10));
    box.replaceChildren(p.first, p.prev, el("span", { class: "page-jump" }, p.input, p.total), p.next, p.last, p.range);
    return p;
  };
  const all = boxes.map(make);
  return {
    render(d) {
      data = d;
      const { page, pages, count, per_page: per } = d;
      const from = count ? (page - 1) * per + 1 : 0;
      for (const p of all) {
        p.input.max = pages;
        if (document.activeElement !== p.input) p.input.value = page;
        p.input.style.width = `${String(pages).length + 3}ch`;
        p.total.textContent = `/ ${fmt(pages)}`;
        p.first.disabled = p.prev.disabled = page <= 1;
        p.last.disabled = p.next.disabled = page >= pages;
        p.range.textContent = count ? `${fmt(from)}–${fmt(Math.min(count, page * per))} of ${fmt(count)}` : "0 of 0";
        p.input.disabled = pages <= 1;
        p.box.hidden = pages <= 1 && p !== all[0];
      }
    },
  };
}

// "Read 5 of 120 · 2 In Progress" for a studio's or performer's galleries.
// Time spent reading, short: "< 1m", "21m", "3h 5m".
function readTime(sec) {
  const m = Math.round(sec / 60);
  if (sec > 0 && m === 0) return "< 1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h}h ${m % 60}m` : `${h}h`;
}

function peopleReadingText(r, galleries) {
  if (!r) return "";
  return [`Read ${fmt(r.read)} of ${fmt(galleries)}`, r.reading ? `${fmt(r.reading)} In Progress` : "",
    r.finished ? `${fmt(r.finished)} Finished` : ""].filter(Boolean).join(" · ");
}

// A studio's or performer's card: its picture, or the cover of its first gallery standing in
// (marked as such). With onFavorite, a ♥ toggles its favorite.
// A gallery's card: its cover (with its place in it, or Finished), name, and a line under it
// (studio, pages and rating, unless meta gives another). href: where it goes (its page);
// cover_href: where the cover goes instead, if elsewhere; corner: one more button on the cover.
function galleryCard(g, { ratingSystem, meta, href, coverHref, corner } = {}) {
  const p = g.progress;
  const share = inProgress(p) && p.pages ? (p.page + 1) / p.pages : null;
  const by = g.circle || g.studio?.name;
  const page = href || `/library/gallery/${g.id}`;
  const cover = el("div", { class: "lib-cover" },
    g.cover_id ? el("img", { src: imageUrl(g.cover_id, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "muted" }, "No cover"),
    ratingBanner(g.rating100, ratingSystem),
    p?.finished ? el("span", { class: "lib-badge done", title: progressText(p) },
      p.reads > 1 ? `✓ Finished ×${p.reads}` : "✓ Finished") : null,
    favoriteButton(Object.assign(g, { kind: "gallery" })),
    g.want != null ? wantButton(g) : null,
    corner || null,
    g.o ? el("span", { class: "lib-o", title: `O count: ${g.o} (its pages together)` }, `💦 ${fmt(g.o)}`) : null,
    share != null ? el("div", { class: "lib-progress", title: progressText(p) }, el("div", { style: `width:${share * 100}%` })) : null);
  const lines = [el("div", { class: "lib-card-name" }, g.name),
    el("div", { class: "lib-card-meta muted small" }, meta ??
      [by, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].filter(Boolean).join(" · "))];
  if (!coverHref) return el("a", { class: "lib-card", href: page, title: g.full }, cover, ...lines);
  // The cover and the name go to different places: two links in one card.
  return el("div", { class: "lib-card", title: g.full },
    el("a", { class: "lib-card-link", href: coverHref }, cover),
    el("a", { class: "lib-card-link", href: page }, ...lines));
}

function personCard(p, { onFavorite, extra, ratingSystem } = {}) {
  const pic = p.picture
    ? el("img", { src: p.picture, alt: "", loading: "lazy" })
    : p.stand_in ? el("img", { src: imageUrl(p.stand_in, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "muted" }, "No picture");
  const allRead = p.reading && p.galleries && p.reading.finished >= p.galleries;
  const name = p.disambiguation ? `${p.name} (${p.disambiguation})` : p.name;
  return el("a", { class: "lib-card", href: `/library/${p.kind}/${p.id}`, title: [name, ...p.aliases].join("\n") },
    el("div", { class: "lib-cover" },
      pic,
      ratingBanner(p.rating100, ratingSystem),
      !p.picture && p.stand_in ? el("span", { class: "lib-standin", title: "No picture of its own: the cover of its first gallery" }, "🖼") : null,
      allRead ? el("span", { class: "lib-badge done" }, "✓ All read") : null,
      onFavorite ? favoriteButton(p) : null),
    el("div", { class: "lib-card-name" }, name),
    el("div", { class: "lib-card-meta muted small" }, extra ||
      [`${fmt(p.galleries)} ${p.galleries === 1 ? "gallery" : "galleries"}`, `${fmt(p.images)} images`].join(" · ")),
    p.reading ? el("div", { class: "lib-card-meta small lib-card-read" }, peopleReadingText(p.reading, p.galleries)) : null);
}

// The ♥ on a card (gallery, studio or performer): toggles the favorite in Stash; a gallery's is
// its Favorite tag.
const HEART = { on: "♥", off: "♡" };
function favoriteButton(item) {
  const b = el("button", { type: "button", class: "lib-fav",
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); toggleFavorite(item, b); } });
  showFavorite(b, item.favorite);
  return b;
}
function showFavorite(button, on) {
  button.textContent = on ? HEART.on : HEART.off;
  button.classList.toggle("on", on);
  button.title = on ? "Favorite (click to unmark)" : "Mark as favorite";
}
async function toggleFavorite(item, button) {
  try {
    const next = !item.favorite;
    // (A series is kept in the app, not in Stash.)
    await api(item.kind === "series" ? `/api/lists/${item.id}/rate` : `/api/library/${item.kind}/${item.id}`,
      { method: "POST", body: { favorite: next } });
    item.favorite = next;
    if (button) showFavorite(button, next);
  } catch (e) { toast(e.message, true); }
}

// Want to Read (app/lists.py): 🔖 on a gallery card (on hover, or always when it's queued) and on
// its page. Adding a part of a series offers the series' other unfinished parts too.
function wantButton(g) {
  const b = el("button", { type: "button", class: "lib-want",
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); toggleWant(g, (on) => showWant(b, on)); } });
  showWant(b, g.want);
  return b;
}
function showWant(button, on) {
  button.textContent = "🔖";
  button.classList.toggle("on", !!on);
  button.title = on ? "In Want to Read (click to take it off)" : "Add to Want to Read";
  button.setAttribute("aria-pressed", String(!!on));
}
async function toggleWant(g, show) {
  const next = !g.want;
  try {
    await api(`/api/want/${next ? "add" : "remove"}`, { method: "POST", body: { gallery_ids: [g.id] } });
  } catch (e) { toast(e.message, true); return; }
  g.want = next;
  show(next);
  if (!next) { toast("Taken off Want to Read"); return; }
  const s = await api(`/api/library/gallery/${g.id}/series`).catch(() => null);
  if (s && s.parts > 1) {
    toast(`Added to Want to Read (part ${s.part} of ${s.name})`, false, { label: "Add the whole series", run: async () => {
      try {
        const r = await api(`/api/want/series/${s.id}`, { method: "POST" });
        toast(r.added.length ? `Added ${fmt(r.added.length)} more ${r.added.length === 1 ? "part" : "parts"} of ${s.name}` : "Its other parts are finished or queued already");
      } catch (e) { toast(e.message, true); }
    } });
  } else {
    toast("Added to Want to Read");
  }
}

// Add galleries to a collection or a series (app/lists.py): picked from the list (the box narrows
// it) or made by typing a new name. Collections: already = ids of those they're in (greyed out).
// A series (one gallery): current = {id, name, part} of the one it's in; picking another moves it
// there (a gallery is in one series at a time), and Part sets its place (blank: at the end, or where
// it is). Returns {id, name}, or null when cancelled.
async function addToList(kind, galleryIds, { title, already = [], current = null } = {}) {
  const series = kind === "series";
  const word = series ? "series" : "collection", words = series ? "series" : "collections";
  let all;
  try { all = await api(`/api/lists?kind=${kind}`); } catch (e) { toast(e.message, true); return null; }
  all.sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
  const inIt = new Set(already.map(String));
  const q = el("input", { type: "search", placeholder: all.length ? `Search ${words}, or type a new name…` : `Name the first ${word}…`,
    autocomplete: "off", "aria-label": `Search ${words}` });
  const box = el("div", { class: "coll-pick", role: "listbox", "aria-label": series ? "Series" : "Collections" });
  const part = series ? el("input", { type: "number", min: 1, class: "gal-date", placeholder: "at the end",
    title: "Its place in the series (blank: at the end, or where it is now)" }) : null;
  let pick = null;  // {id, name} or {name, new: true}
  const choose = (p, row) => {
    pick = p;
    for (const r of box.children) r.classList.toggle("on", r === row);
    if (part) part.placeholder = p && current && String(p.id) === String(current.id) ? `now ${current.part}` : "at the end";
  };
  const addNow = () => box.closest("dialog")?.querySelector("button.primary")?.click();
  const count = (c) => series ? `${fmt(c.count)} ${c.count === 1 ? "part" : "parts"}` : `${fmt(c.count)} ${c.count === 1 ? "gallery" : "galleries"}`;
  const draw = () => {
    const text = q.value.trim(), low = text.toLocaleLowerCase();
    const shown = all.filter((c) => !low || c.name.toLocaleLowerCase().includes(low));
    const exact = all.some((c) => c.name.toLocaleLowerCase() === low);
    const rows = shown.map((c) => {
      const there = inIt.has(String(c.id));
      const now = current && String(current.id) === String(c.id);
      const item = { id: c.id, name: c.name };
      const row = el("div", { class: "coll-row" + (there ? " there" : ""), role: "option", "aria-disabled": String(there),
        "data-name": c.name, title: there ? "It's in this one already" : now ? "The series it's in: pick it to change its part" : "",
        onclick: () => { if (!there) choose(item, row); },
        ondblclick: () => { if (!there) { choose(item, row); addNow(); } } },
        el("span", { class: "coll-mark" }, series ? "▤" : c.ordered ? "☰" : "▦"), el("span", { class: "coll-name" }, c.name),
        el("span", { class: "muted small" }, there ? "already in it" : now ? `now part ${current.part} of ${fmt(c.count)}` : count(c)));
      return row;
    });
    const make = text && !exact ? el("div", { class: "coll-row coll-new", role: "option", "data-name": "",
      onclick: () => choose({ name: text, new: true }, make), ondblclick: () => { choose({ name: text, new: true }, make); addNow(); } },
      el("span", { class: "coll-mark" }, "+"), el("span", { class: "coll-name" }, `New ${word} “${text}”`)) : null;
    box.replaceChildren(...rows, ...(make ? [make] : []));
    if (!rows.length && !make) box.append(el("p", { class: "muted small" }, all.length ? `No ${word} by that name.` : `No ${words} yet: type a name to make one.`));
    // Keep the pick while it's shown; else pick the first that can be (the current series last).
    const can = [...box.querySelectorAll(".coll-row:not(.there)")];
    const keep = pick && can.find((r) => pick.new ? r === make : r.dataset.name === pick.name);
    const first = keep || can.find((r) => !current || r.dataset.name !== current.name) || can[0];
    if (!first) { pick = null; return; }
    choose(first === make ? { name: text, new: true } : { id: all.find((c) => c.name === first.dataset.name).id, name: first.dataset.name }, first);
  };
  q.addEventListener("input", draw);
  for (const x of [q, part].filter(Boolean)) x.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); if (pick) addNow(); } });
  draw();
  setTimeout(() => q.focus());
  const go = await askDialog(title || `Add to a ${word}`, [q, box,
    series ? el("label", { class: "inline small" }, "Part ", part, el("span", { class: "muted" }, " (blank: at the end, or where it is now)")) : null,
    series && current ? el("p", { class: "muted small" }, `It's in ${current.name} now (part ${current.part}); picking another series moves it there.`) : null,
    galleryIds.length > 1 ? el("p", { class: "muted small" }, `${fmt(galleryIds.length)} galleries; those already in it stay where they are.`) : null]
    .filter(Boolean), [{ label: series && current ? "Save" : "Add", value: "add", class: "primary" }, { label: "Cancel", value: null }]);
  if (go !== "add" || !pick) return null;
  const at = part && parseInt(part.value, 10) > 0 ? parseInt(part.value, 10) - 1 : null;
  try {
    if (pick.new) {
      const made = await api("/api/lists", { method: "POST", body: { kind, name: pick.name, ordered: series } });
      pick = { id: made.id, name: made.name };
    }
    const same = current && String(current.id) === String(pick.id);
    if (same && at == null) return pick;  // (already there, and no new place)
    await api(`/api/lists/${pick.id}/add?items=false`, { method: "POST",
      body: { gallery_ids: galleryIds, at, skip_existing: !series } });
    return pick;
  } catch (e) { toast(e.message, true); return null; }
}
const addToCollection = (galleryIds, title, already = []) => addToList("collection", galleryIds, { title, already });

// The rating control, as on the Tagging page: stars (5 or 10) or a 0.0-10.0 box, by the Settings'
// Ratings choice. Saved as soon as it's changed: onChange(rating100 or null to clear).
// Beside a gallery's, performer's or studio's rating: "auto" when the app worked it out (and it
// hasn't been changed since), with how, on hover.
async function autoRatingNote(box, kind, id, rating100) {
  const holder = box.parentElement;
  holder.querySelector(".auto-rating")?.remove();
  if (rating100 == null) return;
  let a;
  try { a = (await api(`/api/ratings/auto/${kind}/${id}`)).auto; } catch { return; }
  if (!a || a.rating100 !== rating100) return;
  holder.querySelector(".auto-rating")?.remove();
  const d = a.detail || {}, names = { favorites: "favorite pages", o: "O count", reading: "times read" };
  const boosts = Object.entries(d.boosts || {}).map(([k, b]) =>
    k === "favorite" ? `+${b.points.toFixed(2)} as a favorite` : `+${b.points.toFixed(2)} for ${b.count} ${names[k] || k}`);
  holder.append(el("span", { class: "auto-rating", title:
    `Worked out by the app from ${d.votes ?? "its"} ${d.unit || "ratings"}: ${d.average?.toFixed(2)} after mixing in your library's average (${d.mean?.toFixed(2)})` +
    (boosts.length ? `, ${boosts.join(", ")}` : "") + `. Updated ${new Date(a.at * 1000).toLocaleString()}.\nRate it yourself and it's yours: the app won't change it again.` }, "auto"));
}

function ratingControl(box, { value, system, onChange }) {
  const steps = { stars5: 5, stars10: 10 }[system] || 0; // 0 = decimal
  const text = (v) => (v == null ? "not rated" : steps ? `${+(v / (100 / steps)).toFixed(2)} / ${steps}` : `${(v / 10).toFixed(1)} / 10`);
  const set = (v) => { value = v; render(); onChange(v); };
  const render = () => {
    if (steps) {
      const step = 100 / steps;
      const filled = value == null ? 0 : Math.round(value / step);
      const stars = [];
      for (let i = 1; i <= steps; i++) {
        stars.push(el("button", {
          type: "button", class: "star" + (i <= filled ? " on" : ""), title: `${i} / ${steps}` + (i === filled ? " (click again to clear)" : ""),
          onclick: () => set(i === filled ? null : Math.round(i * step)),
          onmouseenter: () => {
            box.querySelectorAll(".star").forEach((s, j) => s.classList.toggle("hover", j < i));
            // (The label shows what a click would set: "clear" on the current one.)
            label.textContent = i === filled ? "clear" : text(Math.round(i * step));
            label.classList.add("preview");
          },
        }, "★"));
      }
      const label = el("span", { class: "rating-label small muted" }, text(value));
      box.replaceChildren(...[el("span", { class: "stars" + (steps > 5 ? " many" : ""),
        onmouseleave: () => {
          box.querySelectorAll(".star").forEach((s) => s.classList.remove("hover"));
          label.textContent = text(value);
          label.classList.remove("preview");
        } }, stars),
        label]);
    } else {
      const input = el("input", { type: "number", min: 0, max: 10, step: 0.1, class: "rating-input", placeholder: "–",
        title: "Rating 0.0 – 10.0", value: value == null ? "" : (value / 10).toFixed(1) });
      input.addEventListener("change", () => {
        const v = parseFloat(input.value);
        set(input.value.trim() === "" || Number.isNaN(v) ? null : Math.round(Math.min(10, Math.max(0, v)) * 10));
      });
      input.title = "Rating 0.0 – 10.0 (empty the box to clear it)";
      box.replaceChildren(input, el("span", { class: "muted small" }, "/ 10"));
    }
  };
  render();
}

// An editable list of studios, performers or tags (the gallery Edit form): chips with ×, and a box
// that searches Stash as you type, with "Create “…”" at the end when no name matches exactly. A
// created one is {name, new: true} until saved. single: one at most (the studio), the pick replaces
// it. get() gives the list.
function entryEditor(box, { items = [], search, kind, single = false, onChange = () => {}, create = true, exclude = [] }) {
  let list = items.map((x) => ({ ...x }));
  let options = [], at = 0, timer, seq = 0;
  const input = el("input", { type: "text", class: "entry-input", placeholder: `Add ${kind}…`, autocomplete: "off",
                              "aria-label": `Add a ${kind}`, role: "combobox", "aria-expanded": "false" });
  const menu = el("ul", { class: "entry-menu", role: "listbox", hidden: true });
  const chips = el("span", { class: "entry-chips" });
  const same = (a, b) => (a.id && a.id === b.id) || (!a.id && !b.id && a.name.toLowerCase() === b.name.toLowerCase());
  const close = () => { menu.hidden = true; input.setAttribute("aria-expanded", "false"); };
  const drawChips = () => chips.replaceChildren(...list.map((x) => el("span", {
      class: "chip entry-chip" + (x.new ? " new" : ""), title: x.new ? `New ${kind}: made in Stash when you save` : "" },
    x.name, x.new ? el("span", { class: "muted small" }, " (new)") : null,
    el("button", { type: "button", title: `Remove ${x.name}`, "aria-label": `Remove ${x.name}`,
      onclick: () => { list = list.filter((y) => y !== x); drawChips(); onChange(); } }, "×"))));
  const choose = (opt) => {
    const item = opt.create ? { name: opt.name, new: true } : { id: opt.id, name: opt.name };
    if (single) list = [item];
    else if (!list.some((x) => same(x, item))) list.push(item);
    input.value = "";
    close();
    drawChips();
    onChange();
    input.focus();
  };
  const drawMenu = () => {
    menu.replaceChildren(...options.map((o, i) => el("li", {
        role: "option", class: (i === at ? "on" : "") + (o.create ? " create" : ""), "aria-selected": String(i === at),
        onmousedown: (e) => { e.preventDefault(); choose(o); } },
      o.create ? `Create “${o.name}”` : o.name)));
    menu.hidden = !options.length;
    input.setAttribute("aria-expanded", String(!menu.hidden));
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) { options = []; close(); return; }
    timer = setTimeout(async () => {
      const mine = ++seq;
      const found = await api(`${search}${search.includes("?") ? "&" : "?"}` + new URLSearchParams({ q, limit: 12 })).catch(() => []);
      if (mine !== seq || input.value.trim() !== q) return;
      const exact = found.find((m) => m.name.toLowerCase() === q.toLowerCase());
      options = [...(exact ? [exact] : []), ...found.filter((m) => m !== exact)]
        .filter((m) => (single || !list.some((x) => x.id === m.id)) && !exclude.includes(m.id));
      if (!exact && create) options.push({ create: true, name: q });
      at = 0;
      drawMenu();
    }, 200);
  });
  input.addEventListener("keydown", (e) => {
    if (menu.hidden) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      at = (at + (e.key === "ArrowDown" ? 1 : options.length - 1)) % options.length;
      drawMenu();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (options[at]) choose(options[at]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  });
  input.addEventListener("blur", close);
  box.replaceChildren(chips, el("span", { class: "entry-add" }, input, menu));
  drawChips();
  return { get: () => list.map((x) => ({ ...x })) };
}

// A list of text rows with × and "+ Add …" (aliases, links). get() gives the non-empty values.
function textRows(values, { placeholder = "", type = "text", add = "+ Add", label = "", onChange = () => {} } = {}) {
  const box = el("div", { class: "gal-urls" });
  const row = (value = "") => {
    const r = el("div", { class: "gal-url-row" },
      el("input", { type, value, placeholder, "aria-label": label }),
      el("button", { type: "button", title: "Remove", "aria-label": `Remove this ${label.toLowerCase()}`,
                     onclick: () => { r.remove(); onChange(); } }, "×"));
    return r;
  };
  const addButton = el("button", { type: "button", class: "small", onclick: () => {
    const r = row(); addButton.before(r); r.querySelector("input").focus(); } }, add);
  box.append(...values.map((v) => row(v)), addButton);
  box.get = () => [...box.querySelectorAll(".gal-url-row input")].map((i) => i.value.trim()).filter(Boolean);
  return box;
}

// The Edit form of a studio's, performer's or tag's page (as on a gallery's page): fields from a
// list, one Save (only what changed is sent), Cancel. A picture field works like Stash's: from a
// file, a web address or the clipboard, or cleared; pasting an image anywhere while editing sets it.
// fields: [{key, label, type: name|line|text|date|number|select|names|urls|entries|picture, value,
//           ...type options}]. save(changes) returns the page's new data (with made).
function entityEditor({ form, view, picture, fields, save, done }) {
  let dirty = false, pic; // pic: undefined (unchanged), "" (cleared) or a data:/http URL
  const touch = () => { dirty = true; };
  const controls = {};
  const original = picture.cloneNode(true);
  const showPicture = () => {
    if (pic === undefined) picture.replaceChildren(...original.cloneNode(true).childNodes);
    else picture.replaceChildren(pic ? el("img", { src: pic, alt: "" }) : el("span", { class: "muted" }, "No picture (when you save)"));
  };
  const setPicture = (value) => { pic = value; dirty = true; showPicture(); drawPictureNote(); };
  const readFile = (file) => {
    if (!file || !file.type.startsWith("image/")) { toast("That isn't an image file", true); return; }
    const r = new FileReader();
    r.onload = () => setPicture(r.result);
    r.readAsDataURL(file);
  };
  let pictureNote;
  const drawPictureNote = () => {
    if (!pictureNote) return;
    pictureNote.note.textContent = pic === undefined ? "" : pic === "" ? "Cleared, when you save." :
      pic.startsWith("data:") ? "New picture, when you save." : "From the web address, when you save.";
    pictureNote.keep.hidden = pic === undefined;
  };
  const control = (f) => {
    const id = "f-" + f.key;
    switch (f.type) {
      case "name": case "line": return el("input", { type: "text", id, value: f.value || "", placeholder: f.placeholder || "",
                                                       required: f.type === "name" });
      case "date": return el("input", { type: "text", id, class: "gal-date", value: f.value || "", placeholder: "YYYY-MM-DD",
                                        pattern: "\\d{4}-\\d{2}-\\d{2}" });
      case "number": return el("input", { type: "number", id, class: "gal-date", value: f.value ?? "", min: f.min, max: f.max,
                                          step: 1, placeholder: f.placeholder || "" });
      case "text": { const t = el("textarea", { id }); t.value = f.value || ""; return t; }
      case "select": return el("select", { id }, ...f.options.map(([v, label]) =>
        el("option", { value: v, selected: (f.value || "") === v }, label)));
      case "names": case "urls": return textRows(f.value || [], { type: f.type === "urls" ? "url" : "text",
        placeholder: f.type === "urls" ? "https://…" : "", add: f.add, label: f.label, onChange: touch });
      case "entries": {
        const box = el("div", { class: "entry-editor", "data-kind": f.kind });
        box.editor = entryEditor(box, { items: f.value || [], search: f.search, kind: f.kind, single: f.single, onChange: touch });
        return box;
      }
      case "picture": {
        const file = el("input", { type: "file", accept: "image/*", hidden: true, onchange: () => { readFile(file.files[0]); file.value = ""; } });
        const url = el("input", { type: "url", placeholder: "https://… (an image's address)", class: "pic-url", hidden: true });
        const useUrl = el("button", { type: "button", class: "small", hidden: true, onclick: () => {
          const v = url.value.trim();
          if (!/^https?:\/\//i.test(v)) { toast("Give the image's web address (http…)", true); return; }
          url.hidden = useUrl.hidden = true; url.value = "";
          setPicture(v); } }, "Use it");
        const note = el("span", { class: "muted small" });
        const keep = el("button", { type: "button", class: "small", hidden: true, onclick: () => setPicture(undefined) }, "Keep the current one");
        pictureNote = { note, keep };
        return el("div", { class: "gal-cover-pick" },
          el("button", { type: "button", class: "small", onclick: () => file.click() }, "From a file…"),
          el("button", { type: "button", class: "small", onclick: () => { url.hidden = useUrl.hidden = false; url.focus(); } }, "From a web address…"),
          el("button", { type: "button", class: "small", title: "Or paste (Ctrl+V) an image anywhere while editing", onclick: async () => {
            try {
              for (const item of await navigator.clipboard.read()) {
                const type = item.types.find((t) => t.startsWith("image/"));
                if (type) { readFile(new File([await item.getType(type)], "pasted", { type })); return; }
              }
              toast("There's no image on the clipboard", true);
            } catch (e) { toast("Couldn't read the clipboard: " + e.message, true); } } }, "Paste"),
          el("button", { type: "button", class: "small", onclick: () => setPicture("") }, "Clear"),
          el("button", { type: "button", class: "small", title: "Crop it to the shape the cards show (2:3)", onclick: async () => {
            // What's shown: the new picture, its own, or (with none) its first gallery's cover in full.
            const shown = pic !== undefined ? pic : original.querySelector("img")?.getAttribute("src") || "";
            if (!shown) { toast("There's no picture to crop", true); return; }
            if (/^https?:/i.test(shown)) { toast("A picture from a web address can be cropped once it's saved", true); return; }
            try {
              const cropped = await cropPicture(shown.replace("kind=thumbnail", "kind=image"));
              if (cropped) setPicture(cropped);
            } catch (e) { toast("Couldn't crop it: " + e.message, true); }
          } }, "Crop…"),
          keep, note, file, url, useUrl,
          el("span", { class: "muted small pic-hint" }, "You can also paste an image (Ctrl+V) at any time while editing."));
      }
    }
    throw new Error("Unknown field type " + f.type);
  };
  const onPaste = (e) => {
    const file = [...(e.clipboardData?.files || [])].find((f) => f.type.startsWith("image/"));
    if (!file) return; // (text pastes into the boxes as usual)
    e.preventDefault();
    readFile(file);
  };
  const close = (force = false) => {
    if (!force && dirty && !confirm("Drop your changes?")) return false;
    document.removeEventListener("paste", onPaste);
    window.removeEventListener("beforeunload", onLeave);
    pic = undefined;
    showPicture();
    form.hidden = true;
    form.replaceChildren();
    view.hidden = false;
    return true;
  };
  const onLeave = (e) => { if (dirty) e.preventDefault(); };
  const entryKey = (x) => x.id || "new:" + x.name.toLowerCase();
  const changes = () => {
    const out = {};
    for (const f of fields) {
      if (f.type === "picture") { if (pic !== undefined) out[f.key] = pic; continue; }
      const c = controls[f.key];
      let now, then;
      if (f.type === "entries") {
        const list = c.editor.get();
        now = list.map(entryKey).join("|"); then = (f.value || []).map(entryKey).join("|");
        if (now !== then) out[f.key] = f.single ? (list[0] ? (list[0].id ? { id: list[0].id } : { name: list[0].name }) : null)
          : list.map((x) => (x.id ? { id: x.id } : { name: x.name }));
        continue;
      }
      if (f.type === "names" || f.type === "urls") {
        if (c.get().join("\n") !== (f.value || []).join("\n")) out[f.key] = c.get();
        continue;
      }
      now = c.value.trim(); then = String(f.value ?? "").trim();
      if (now !== then) out[f.key] = f.type === "number" ? (now === "" ? null : Number(now)) : now;
    }
    return out;
  };
  const status = el("span", { class: "muted small" });
  const saveButton = el("button", { type: "submit", class: "primary" }, "Save");
  form.replaceChildren(...fields.flatMap((f) => {
    const c = controls[f.key] = control(f);
    const simple = ["name", "line", "date", "number", "text", "select"].includes(f.type);
    return [el("label", simple ? { for: "f-" + f.key } : { class: "gal-form-label" }, f.label), c];
  }), el("div", { class: "gal-form-buttons" }, saveButton,
    el("button", { type: "button", onclick: () => close() }, "Cancel"), status));
  form.oninput = touch;
  form.onchange = touch;
  form.onsubmit = async (e) => {
    e.preventDefault();
    const body = changes();
    if (!Object.keys(body).length) { close(true); return; }
    saveButton.disabled = true;
    status.textContent = "Saving in Stash…";
    let r;
    try {
      r = await save(body);
    } catch (err) {
      saveButton.disabled = false;
      status.textContent = "";
      toast(err.message, true);
      return;
    }
    const made = Object.entries(r.made || {}).map(([k, xs]) =>
      `${xs.length === 1 ? `the ${k.slice(0, -1)}` : `${xs.length} ${k}`} ${xs.map((x) => `“${x.name}”`).join(", ")}`);
    delete r.made;
    close(true);
    done(r);
    toast("Saved in Stash" + (made.length ? ` (made ${made.join(" and ")})` : ""));
  };
  document.addEventListener("paste", onPaste);
  window.addEventListener("beforeunload", onLeave);
  view.hidden = true;
  form.hidden = false;
  form.querySelector("input, textarea")?.focus();
}

// Crop a picture to a shape (width / height): the picture with a frame of that shape to drag, and
// to resize by its corner or the mouse wheel. Resolves to the framed part as a data: URL, or null
// if cancelled. src must be on this site or a data: URL (a canvas can't read other sites' pictures).
const CARD_SHAPE = 2 / 3; // the cards' pictures (.lib-cover)
async function cropPicture(src, shape = CARD_SHAPE) {
  const blob = await (await fetch(src)).blob();
  if (!blob.type.startsWith("image/")) throw new Error("That isn't a picture");
  const url = URL.createObjectURL(blob);
  const img = el("img", { src: url, alt: "", class: "crop-img", draggable: false });
  await img.decode();
  return new Promise((resolve) => {
    const frame = el("div", { class: "crop-frame" }, el("span", { class: "crop-handle", title: "Drag to resize" }));
    const stage = el("div", { class: "crop-stage" }, img, frame);
    const use = el("button", { type: "button", class: "primary" }, "Use this crop");
    const cancel = el("button", { type: "button" }, "Cancel");
    const size = el("span", { class: "muted small" });
    const dialog = el("div", { class: "crop-overlay", role: "dialog", "aria-modal": "true", "aria-label": "Crop the picture" },
      el("div", { class: "crop-box" },
        el("div", { class: "crop-head" }, el("b", {}, "Crop to the cards' shape"),
          el("span", { class: "muted small" }, "Drag the frame to move it; drag its corner, or scroll, to resize.")),
        stage, el("div", { class: "row crop-buttons" }, use, cancel, size)));
    document.body.append(dialog);
    // The frame in the picture's own pixels: {x, y, w, h}, h = w / shape.
    const W = img.naturalWidth, H = img.naturalHeight;
    const fit = (w) => Math.max(Math.min(w, W, H * shape), Math.min(40, W, H * shape));
    let f = { w: fit(W) };
    f.h = f.w / shape; f.x = (W - f.w) / 2; f.y = (H - f.h) / 2;
    const clamp = () => {
      f.w = fit(f.w); f.h = f.w / shape;
      f.x = Math.min(Math.max(0, f.x), W - f.w); f.y = Math.min(Math.max(0, f.y), H - f.h);
    };
    const scale = () => img.clientWidth / W;
    const draw = () => {
      const s = scale();
      Object.assign(frame.style, { left: `${f.x * s}px`, top: `${f.y * s}px`, width: `${f.w * s}px`, height: `${f.h * s}px` });
      size.textContent = `${Math.round(f.w)} × ${Math.round(f.h)} pixels`;
    };
    let drag = null;
    frame.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      frame.setPointerCapture(e.pointerId);
      drag = { resize: e.target.classList.contains("crop-handle"), x: e.clientX, y: e.clientY, f: { ...f } };
    });
    frame.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const s = scale(), dx = (e.clientX - drag.x) / s, dy = (e.clientY - drag.y) / s;
      if (drag.resize) {
        f.w = Math.max(drag.f.w + dx, (drag.f.h + dy) * shape); // (the corner follows the pointer)
        f.x = drag.f.x; f.y = drag.f.y;
        f.w = Math.min(f.w, W - f.x, (H - f.y) * shape);
        f.w = fit(f.w); f.h = f.w / shape;
      } else {
        f.x = drag.f.x + dx; f.y = drag.f.y + dy;
        clamp();
      }
      draw();
    });
    frame.addEventListener("pointerup", () => { drag = null; });
    stage.addEventListener("wheel", (e) => {
      e.preventDefault();
      const cx = f.x + f.w / 2, cy = f.y + f.h / 2;
      f.w *= e.deltaY > 0 ? 1.06 : 1 / 1.06;
      clamp();
      f.x = cx - f.w / 2; f.y = cy - f.h / 2;
      clamp();
      draw();
    }, { passive: false });
    const finish = (value) => {
      dialog.remove();
      URL.revokeObjectURL(url);
      removeEventListener("keydown", onKey, true);
      removeEventListener("resize", draw);
      resolve(value);
    };
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(null); }
      else if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); use.click(); }
    };
    use.onclick = () => {
      // Kept at the picture's own resolution, up to 1500 pixels tall.
      const k = Math.min(1, 1500 / f.h);
      const canvas = el("canvas", { width: Math.round(f.w * k), height: Math.round(f.h * k) });
      canvas.getContext("2d").drawImage(img, f.x, f.y, f.w, f.h, 0, 0, canvas.width, canvas.height);
      const keepsClear = /png|gif|webp/.test(blob.type); // (a logo's see-through parts stay so)
      finish(canvas.toDataURL(keepsClear ? "image/png" : "image/jpeg", 0.92));
    };
    cancel.onclick = () => finish(null);
    dialog.addEventListener("pointerdown", (e) => { if (e.target === dialog) finish(null); });
    addEventListener("keydown", onKey, true);
    addEventListener("resize", draw);
    clamp();
    draw();
    use.focus();
  });
}

// ---- popups that ask before something lasting -------------------------------------------------
// A small modal dialog: a title, a body, and buttons; resolves with the clicked button's value
// (or null on Esc). The body's checkboxes are read by the caller before it closes.
function askDialog(title, body, buttons) {
  return new Promise((resolve) => {
    const d = el("dialog", { class: "ask-dialog" });
    const done = (v) => { d.close(); d.remove(); resolve(v); };
    d.append(el("form", { method: "dialog", onsubmit: (e) => e.preventDefault() },
      el("h2", {}, title), ...[body].flat(),
      el("div", { class: "row" }, buttons.map((b) => el("button", { type: "button", class: b.class || "",
        onclick: () => done(b.value) }, b.label)))));
    d.addEventListener("cancel", () => { d.remove(); resolve(null); });
    document.body.append(d);
    d.showModal();
  });
}

const checkList = (items) => el("div", { class: "ask-checks" }, items.map((it) =>
  el("label", { class: "inline" }, el("input", { type: "checkbox", value: it.value, checked: it.checked !== false,
    disabled: !!it.disabled }), " ", it.label, it.note ? el("span", { class: "muted small" }, ` ${it.note}`) : null)));
const checkedValues = (box) => [...box.querySelectorAll("input:checked:not(:disabled)")].map((i) => i.value);

// After an edit took tags off a gallery, studio or performer: offer to add those to its never-copy
// list (Settings → Copying tags up), so copy jobs don't put them back. Tags already covered by the
// lists (or child tags of the second list's) aren't asked about. Calls then() once any are added,
// so the page can redraw what the list hides (its "From its images").
async function offerNeverCopy(kind, before, after, then = () => {}) {
  const now = new Set((after || []).map((t) => t.id));
  const removed = (before || []).filter((t) => !now.has(t.id)).map((t) => t.name);
  if (!removed.length) return;
  let missing;
  try { ({ missing } = await api("/api/never-copy/check", { method: "POST", body: { kind, names: removed } })); } catch { return; }
  if (!missing.length) return;
  const list = kind === "performers" ? "Never copy to performers" : "Never copy to galleries or studios";
  const one = { galleries: "gallery", studios: "studio", performers: "performer" }[kind];
  const box = checkList(missing.map((n) => ({ value: n, label: n })));
  const go = await askDialog(`Keep ${missing.length === 1 ? "it" : "them"} off?`, [
    el("p", {}, `You took ${missing.length === 1 ? "this tag" : "these tags"} off this ${one}. Add ${missing.length === 1 ? "it" : "them"} to `,
      el("b", {}, list), ` (Settings → Copying tags up), so copy jobs don't put ${missing.length === 1 ? "it" : "them"} back on any ${one}?`),
    box], [{ label: "Add to the list", value: "add", class: "primary" }, { label: "Not now", value: null }]);
  const names = go === "add" ? checkedValues(box) : [];
  if (!names.length) return;
  try {
    const r = await api("/api/never-copy/add", { method: "POST", body: { kind, names } });
    toast(`Added ${r.added.length ? r.added.join(", ") : "nothing new"} to ${list}`);
    if (r.added.length) then();
  } catch (e) { toast(e.message, true); }
}

// Delete a tag or performer in Stash from its page, putting its names on Never suggest (Settings)
// first so tagging doesn't bring it back. Shows what loses it, since deleting can't be undone.
async function deleteAndHide(kind, id, thenGo) {
  let p;
  try { p = await api(`/api/delete-hide/${kind}/${id}`); } catch (e) { toast(e.message, true); return; }
  const loses = [p.images && `${fmt(p.images)} image${p.images === 1 ? "" : "s"}`,
    p.galleries && `${fmt(p.galleries)} galler${p.galleries === 1 ? "y" : "ies"}`,
    p.performers && `${fmt(p.performers)} performer${p.performers === 1 ? "" : "s"}`].filter(Boolean);
  const box = checkList(p.names.map((n) => ({ value: n.name, label: n.name, checked: true, disabled: n.hidden,
    note: n.hidden ? "(already there)" : "" })));
  const go = await askDialog(`Delete “${p.name}”?`, [
    el("p", {}, `This deletes the ${kind} in Stash` + (loses.length ? `: ${loses.join(", ")} lose it` : "") +
      (p.children ? `, and its ${fmt(p.children)} child tag${p.children === 1 ? "" : "s"} lose their parent` : "") +
      ". It can't be undone."),
    el("p", {}, "Never suggest these names again ", el("span", { class: "muted small" },
      "(Settings → Suggestions → Never suggest: the models' tags by these names are left out of tagging)")),
    box], [{ label: `Delete ${kind}`, value: "delete", class: "danger" }, { label: "Cancel", value: null }]);
  if (go !== "delete") return;
  try {
    const r = await api(`/api/delete-hide/${kind}/${id}`, { method: "POST", body: { hide: checkedValues(box) } });
    toast(`Deleted “${p.name}”` + (r.hidden.length ? `; never suggesting ${r.hidden.join(", ")}` : ""));
    setTimeout(() => { location.href = thenGo; }, 900);
  } catch (e) { toast(e.message, true); }
}

// Merge from a tag's or performer's page: pick the others (searched in Stash), choose which one is
// kept (this one, or one picked), its name, then merge in Stash (the Duplicates tool's merge: the
// others' names become aliases, a tag's parents and children carry over, and the merge log keeps
// what each looked like). Afterwards it goes to the kept one's page.
async function mergeDialog(kind, self) {
  const word = kind === "tag" ? "tag" : "performer", words = kind === "tag" ? "tags" : "performers";
  let picked = [], keep = self.id, entries = new Map(), plan = null, nameEdited = false, seq = 0, busy = false;
  const label = (e) => (e.disambiguation ? `${e.name} (${e.disambiguation})` : e.name);
  const d = el("dialog", { class: "ask-dialog merge-dialog" });
  const pickBox = el("div", { class: "entry-editor" });
  const keepBox = el("div", { class: "merge-keep" });
  const name = el("input", { type: "text", oninput: () => { nameEdited = true; drawPreview(); } });
  const dis = kind === "performer" ? el("input", { type: "text", placeholder: "e.g. the series", oninput: drawPreview }) : null;
  const preview = el("div", { class: "merge-preview small" });
  const go = el("button", { type: "button", class: "danger", disabled: true, onclick: () => doMerge() }, "Merge");
  const close = () => { d.close(); d.remove(); };
  const kept = () => entries.get(keep) || (keep === self.id ? self : picked.find((p) => p.id === keep));
  const others = () => [self, ...picked].filter((e) => e.id !== keep);

  const drawKeep = () => keepBox.replaceChildren(...[self, ...picked].map((e) => {
    const full = entries.get(e.id) || e;
    return el("label", { class: "inline" }, el("input", { type: "radio", name: "merge-keep", value: e.id, checked: e.id === keep,
      onchange: () => { keep = e.id; if (!nameEdited) fillName(); refresh(); } }),
      " ", label(full), full.images != null ? el("span", { class: "muted small" }, ` · ${fmt(full.images)} image${full.images === 1 ? "" : "s"}`) : null,
      e.id === self.id ? el("span", { class: "muted small" }, " (this one)") : null);
  }));
  const fillName = () => {
    const k = kept();
    name.value = k?.name || "";
    if (dis) dis.value = k?.disambiguation || "";
  };
  function drawPreview() {
    if (!picked.length) {
      preview.replaceChildren(el("p", { class: "muted" }, `Pick the ${words} to merge with this one.`));
      go.disabled = true;
      return;
    }
    const all = [self, ...picked].map((e) => entries.get(e.id));
    if (all.some((e) => !e) || (kind === "tag" && !plan)) { preview.replaceChildren(el("p", { class: "muted" }, "Working it out…")); go.disabled = true; return; }
    const n = name.value.trim() || kept().name;
    let aliases = kind === "tag" ? [...plan.aliases, entries.get(keep).name] : all.flatMap((e) => [...e.aliases, e.name]);
    const seen = new Set([n.toLowerCase()]);
    aliases = aliases.filter((a) => { const k = a.trim().toLowerCase(); if (!k || seen.has(k)) return false; seen.add(k); return true; });
    const gone = others().map((e) => label(entries.get(e.id)));
    const total = all.reduce((s, e) => s + e.images, 0);
    preview.replaceChildren(...[
      el("div", {}, el("b", {}, dis && dis.value.trim() ? `${n} (${dis.value.trim()})` : n), el("span", { class: "muted" }, ` · up to ${fmt(total)} images`)),
      kind === "tag" ? el("div", {}, el("span", { class: "muted" }, "Parents: "), plan.parents.map((x) => x.name).join(", ") || "none") : null,
      kind === "tag" ? el("div", {}, el("span", { class: "muted" }, "Children: "), plan.children.map((x) => x.name).join(", ") || "none") : null,
      kind === "tag" && plan.dropped.length ? el("div", { class: "err-text" }, "Left out, as they'd make a loop: " + plan.dropped.join(", ")) : null,
      el("div", {}, el("span", { class: "muted" }, "Aliases: "), aliases.join(", ") || "none",
        el("span", { class: "muted" }, " (the merged names, so the models' tags still find it)")),
      el("div", {}, el("span", { class: "muted" }, "Description and picture: "), `${label(entries.get(keep))}'s`),
      el("p", { class: "muted" }, `${gone.join(", ")} ${gone.length === 1 ? "is" : "are"} then deleted, and all their images, `,
        "galleries and scenes move to the kept one. This can't be undone; Tools → Duplicates → Merged keeps what each looked like before.")].filter(Boolean));
    go.disabled = busy;
    go.textContent = `Merge ${picked.length + 1}`;
  }
  async function refresh() {
    const mine = ++seq;
    drawKeep();
    plan = null;
    drawPreview();
    if (!picked.length) return;
    try {
      const need = [self, ...picked].map((e) => e.id).filter((id) => !entries.has(id));
      if (need.length) for (const e of await api(`/api/duplicates/entries?` + new URLSearchParams({ kind, ids: need.join(",") }))) entries.set(e.id, e);
      if (kind === "tag") {
        const p = await api("/api/duplicates/plan?" + new URLSearchParams({ keep, ids: others().map((e) => e.id).join(",") }));
        if (mine !== seq) return;
        plan = p;
      }
    } catch (e) { toast(e.message, true); return; }
    if (mine !== seq) return;
    if (!nameEdited) fillName();
    drawKeep();
    drawPreview();
  }
  async function doMerge() {
    const k = entries.get(keep), gone = others().map((e) => label(entries.get(e.id)));
    if (!confirm(`Merge ${gone.join(", ")} into ${name.value.trim() || k.name}?\n\nTheir images move to it, and they are deleted. This can't be undone.`)) return;
    busy = true; go.disabled = true; go.textContent = "Merging…";
    try {
      const r = await api("/api/duplicates/merge", { method: "POST", body: { kind, keep_id: keep, merge_ids: others().map((e) => e.id),
        name: name.value.trim(), disambiguation: dis ? dis.value.trim() : (k.disambiguation || ""), description_from: null, image_from: null } });
      toast(`Merged ${r.merged.join(", ")} into ${r.kept.name}` + (r.dropped?.length ? ` (left out: ${r.dropped.join(", ")})` : ""));
      close();
      const url = `/library/${kind}/${encodeURIComponent(keep)}`;
      setTimeout(() => { keep === self.id ? location.reload() : (location.href = url); }, 900);
    } catch (e) { busy = false; toast(e.message, true); drawPreview(); }
  }

  const editor = entryEditor(pickBox, { items: [], search: kind === "tag" ? "/api/tags/search" : "/api/performers/search", kind: word,
    create: false, exclude: [self.id], onChange: () => {
      picked = editor.get();
      if (!picked.some((p) => p.id === keep)) keep = self.id;
      refresh();
    } });
  d.append(el("form", { method: "dialog", onsubmit: (e) => e.preventDefault() },
    el("h2", {}, `Merge “${self.name}”`),
    el("label", {}, `Merge with`, pickBox),
    el("div", {}, el("div", { class: "muted small" }, "Keep"), keepBox),
    el("label", {}, "Name ", name),
    dis ? el("label", {}, "Series (disambiguation) ", dis) : null,
    preview,
    el("div", { class: "row" }, go, el("button", { type: "button", onclick: close }, "Cancel"))));
  d.addEventListener("cancel", (e) => { if (busy) e.preventDefault(); else d.remove(); });
  document.body.append(d);
  fillName();
  refresh();
  d.showModal();
  pickBox.querySelector("input")?.focus();
}

// A series' card (the Series view, and the Galleries list's "One card per series"): its cover,
// how many parts, and how far you've read; it goes to the series' page.
// A collection's card: its cover, size and reading progress (no "finished" badge: it's a shelf).
// Series and Collections lists (/api/lists): their filters and order, as their page and a saved-filter
// shelf on the Dashboard apply them. Each sort has its natural direction (names A-Z, the rest most
// first); never read and not rated go last either way. Random: a hash of the seed and the list's id.
const LIST_STATUS = {
  unread: (s) => !s.read,
  reading: (s) => !!s.read && !(s.count && s.finished >= s.count),
  finished: (s) => !!s.count && s.finished >= s.count,
};
function listShuffleKey(seed, s) {
  let h = (seed ^ (Number(s.id) * 2654435761)) >>> 0;
  h = Math.imul(h ^ (h >>> 15), 2246822507) >>> 0;
  return Math.imul(h ^ (h >>> 13), 3266489909) >>> 0;
}
const LIST_SORTS = {
  random: (s, seed) => listShuffleKey(seed, s),
  updated: (s) => s.updated, read: (s) => s.last_read ?? -Infinity, name: (s) => s.name.toLocaleLowerCase(), created: (s) => s.created,
  count: (s) => s.count, rating: (s) => s.rating100 ?? -Infinity, progress: (s) => (s.count ? s.finished / s.count : -1) + (s.count ? s.read / s.count : 0) / 1e3,
};
const listNatural = (sort) => (sort === "name" ? "asc" : "desc");
function filterSortLists(all, { status = "", rating = 0, favorites = false, sort = "updated", dir = null, seed = 1 } = {}) {
  const shown = all.filter((s) => (!status || LIST_STATUS[status](s)) && (!rating || (s.rating100 ?? -1) >= rating) && (!favorites || s.favorite));
  const key = LIST_SORTS[sort] || LIST_SORTS.updated, sign = (dir || listNatural(sort)) === "asc" ? 1 : -1;
  return shown.sort((a, b) => {
    const x = key(a, seed), y = key(b, seed);
    if ((x === -Infinity) !== (y === -Infinity)) return x === -Infinity ? 1 : -1;  // (never read, not rated: last)
    return (x < y ? -1 : x > y ? 1 : 0) * sign || a.name.localeCompare(b.name);
  });
}

function collectionCard(s) {
  const n = s.count ?? 0;
  const cover = el("div", { class: "lib-cover" },
    s.cover_image ? el("img", { src: imageUrl(s.cover_image, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "muted" }, "Empty"),
    el("span", { class: "lib-series-badge", title: s.ordered ? "A collection, in its own order" : "A collection" },
      `${s.ordered ? "☰" : "▦"} ${fmt(n)}`),
    n && s.finished ? el("div", { class: "lib-progress", title: `${fmt(s.finished)} of ${fmt(n)} finished` },
      el("div", { style: `width:${(s.finished / n) * 100}%` })) : null);
  return el("a", { class: "lib-card lib-series-card", href: `/library/collections/${s.id}`, title: s.name }, cover,
    el("div", { class: "lib-card-name" }, s.name),
    el("div", { class: "lib-card-meta muted small" }, [`${fmt(n)} ${n === 1 ? "gallery" : "galleries"}`,
      s.ordered ? "ordered" : null, s.read ? `${fmt(s.read)} read` : null].filter(Boolean).join(" · ")));
}

function seriesCard(s, { ratingSystem } = {}) {
  const parts = s.parts ?? s.count ?? 0;
  const done = parts && s.finished >= parts;
  const cover = el("div", { class: "lib-cover" },
    s.cover_image ? el("img", { src: imageUrl(s.cover_image, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "muted" }, "No parts yet"),
    el("span", { class: "lib-series-badge", title: "A series" }, `▤ ${fmt(parts)} ${parts === 1 ? "part" : "parts"}`),
    ratingBanner(s.rating100, ratingSystem),
    favoriteButton(Object.assign(s, { kind: "series" })),
    done ? el("span", { class: "lib-badge done" }, "✓ Finished") : null,
    parts && s.finished && !done ? el("div", { class: "lib-progress", title: `${fmt(s.finished)} of ${fmt(parts)} parts finished` },
      el("div", { style: `width:${(s.finished / parts) * 100}%` })) : null);
  return el("a", { class: "lib-card lib-series-card", href: `/library/series/${s.id}`, title: s.name }, cover,
    el("div", { class: "lib-card-name" }, s.name),
    el("div", { class: "lib-card-meta muted small" }, [`Series · ${fmt(parts)} ${parts === 1 ? "part" : "parts"}`,
      s.read ? `${fmt(s.read)} read` : "unread"].join(" · ")));
}

// ★ Saved: the filters saved from this list (each opens it), Update one with the filters showing
// now, or save these under a name, as a Dashboard shelf (app/savedfilters.py). kind: galleries,
// images, studios or performers; query(): the list's URL query now (null: this list can't be saved,
// e.g. "like this one").
const SAVED_WORDS = { galleries: "gallery", images: "image", studios: "studio", performers: "performer",
                      series: "series", collections: "collection" };
function savedName(query) {
  const p = new URLSearchParams(query);
  const status = { unread: "Unread", reading: "In progress", finished: "Finished" }[p.get("status")];
  const parts = [status, p.get("favorites") ? "♥ Favorites" : null,
    ...["studio", "performer", "tag"].map((k) => p.get(`${k}_name`)),
    ...p.getAll("tag").map((t) => t.split(":").slice(1).join(":")),
    p.get("rating") ? `rated ≥ ${p.get("rating") / 10}` : null, p.get("q") ? `“${p.get("q")}”` : null];
  return parts.filter(Boolean).join(" · ").slice(0, 80);
}
async function savedMenu({ kind, query }) {
  let saved;
  try { saved = await api(`/api/saved-filters?kind=${kind}`); } catch (e) { toast(e.message, true); return; }
  const now = query();
  const d = el("dialog", { class: "ask-dialog saved-menu" });
  const close = () => { d.close(); d.remove(); };
  const same = (f) => now != null && new URLSearchParams(f.query).toString() === new URLSearchParams(
    [...new URLSearchParams(now)].filter(([k]) => !["page", "seed"].includes(k))).toString();
  const rows = saved.map((f) => el("div", { class: "saved-row" + (same(f) ? " current" : "") },
    el("a", { href: f.href, title: "Open it" }, f.name),
    el("span", { class: "muted small" }, same(f) ? "showing now" : f.shown ? "on the Dashboard" : "not on the Dashboard"),
    now != null && !same(f) ? el("button", { type: "button", class: "link small", title: "Replace its filter with the one showing now",
      onclick: async () => {
        try { await api(`/api/saved-filters/${f.id}`, { method: "PATCH", body: { query: now } }); }
        catch (e) { toast(e.message, true); return; }
        close();
        toast(`Updated “${f.name}”`);
      } }, "Update to these filters") : null));
  const name = el("input", { type: "text", maxlength: 80, value: now != null ? savedName(now) : "", placeholder: "A name for it" });
  const shown = el("input", { type: "checkbox", checked: true });
  const save = el("button", { type: "submit", class: "primary" }, "Save");
  const form = el("form", { method: "dialog", onsubmit: async (e) => {
    e.preventDefault();
    if (!name.value.trim()) { name.focus(); return; }
    let f;
    try { f = await api("/api/saved-filters", { method: "POST", body: { kind, name: name.value, query: now, shown: shown.checked } }); }
    catch (err) { toast(err.message, true); return; }
    close();
    toast(`Saved “${f.name}”` + (f.shown ? " (a shelf on the Dashboard)" : ""), false, { label: "Dashboard", run: () => { location.href = "/library/dashboard"; } });
  } },
    el("h2", {}, `★ Saved ${SAVED_WORDS[kind]} filters`),
    saved.length ? el("div", { class: "saved-list" }, rows) : el("p", { class: "muted small" }, "None saved yet."),
    now != null ? el("fieldset", { class: "saved-new" }, el("legend", {}, "Save the filters showing now"),
      el("label", { class: "series-field" }, "Name", name),
      el("label", { class: "inline" }, shown, " Show it as a shelf on the Dashboard"),
      el("div", { class: "row" }, save, el("button", { type: "button", onclick: close }, "Close")))
      : el("div", { class: "row" }, el("p", { class: "muted small" }, "A “like this one” list can't be saved."),
        el("button", { type: "button", onclick: close }, "Close")));
  d.append(form);
  d.addEventListener("cancel", () => d.remove());
  document.body.append(d);
  d.showModal();
  if (now != null) name.select();
}
