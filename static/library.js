"use strict";
// The Library's gallery grid: filters and order kept in the URL (so Back returns to the same list)
// and remembered for the next visit.

const PREFS_KEY = "library-prefs";
const state = { settings: null, studio: null, performer: null, tag: null, page: 1, seed: 1, data: null };
let loadToken = 0;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  for (const k of ["studio", "performer", "tag"]) {
    if (state[k]) { p.set(k, state[k].id); p.set(`${k}_name`, state[k].name); }
  }
  for (const id of ["status", "rating"]) if ($(id).value) p.set(id, $(id).value);
  p.set("sort", $("sort").value);
  p.set("direction", $("direction").dataset.value);
  if ($("sort").value === "random") p.set("seed", state.seed);
  p.set("per_page", $("per-page").value);
  if (state.page > 1) p.set("page", state.page);
  return p;
}

function fromParams(p) {
  $("q").value = p.get("q") || "";
  for (const k of ["studio", "performer", "tag"]) {
    state[k] = p.get(k) ? { id: p.get(k), name: p.get(`${k}_name`) || p.get(k) } : null;
  }
  for (const id of ["status", "rating", "sort", "per-page"]) {
    const v = p.get(id === "per-page" ? "per_page" : id);
    if (v && [...$(id).options].some((o) => o.value === v)) $(id).value = v;
  }
  setDirection(p.get("direction") === "asc" ? "asc" : "desc");
  state.seed = parseInt(p.get("seed"), 10) || Math.floor(Math.random() * 1e6);
  state.page = Math.max(1, parseInt(p.get("page"), 10) || 1);
}

function setDirection(d) {
  const b = $("direction");
  b.dataset.value = d;
  b.textContent = d === "asc" ? "↑" : "↓";
  b.title = d === "asc" ? "Ascending" : "Descending";
}

// ---------------------------------------------------------------- loading
async function load({ push = false } = {}) {
  const token = ++loadToken;
  const params = toParams();
  const url = `${location.pathname}?${params}`;
  if (push) history.pushState(null, "", url); else history.replaceState(null, "", url);
  localStorage.setItem(PREFS_KEY, params.toString());
  $("shuffle").hidden = $("sort").value !== "random";
  $("grid").classList.add("loading");
  if ($("status").value || $("sort").value === "read") $("summary").textContent = "Listing galleries…";
  let data;
  try {
    data = await api("/api/library/galleries?" + params);
  } catch (e) {
    if (token === loadToken) { $("grid").classList.remove("loading"); toast(e.message, true); }
    return;
  }
  if (token !== loadToken) return;
  state.data = data;
  state.page = data.page;
  history.replaceState(null, "", `${location.pathname}?${toParams()}`);
  render();
}

function restart() { state.page = 1; load(); }

// ---------------------------------------------------------------- rendering
function card(g) {
  const p = g.progress;
  const share = inProgress(p) && p.pages ? (p.page + 1) / p.pages : null;
  const by = g.circle || g.studio?.name;
  return el("a", { class: "lib-card", href: `/library/gallery/${g.id}`, title: g.full },
    el("div", { class: "lib-cover" },
      g.cover_id ? el("img", { src: imageUrl(g.cover_id, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "muted" }, "No cover"),
      p?.finished ? el("span", { class: "lib-badge done", title: progressText(p) },
        p.reads > 1 ? `✓ Finished ×${p.reads}` : "✓ Finished") : null,
      share != null ? el("div", { class: "lib-progress", title: progressText(p) }, el("div", { style: `width:${share * 100}%` })) : null),
    el("div", { class: "lib-card-name" }, g.name),
    el("div", { class: "lib-card-meta muted small" },
      [by, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`, ratingText(g.rating100, state.settings?.rating_system)]
        .filter(Boolean).join(" · ")));
}

function render() {
  const d = state.data;
  $("grid").classList.remove("loading");
  $("grid").replaceChildren(...d.items.map(card));
  $("summary").textContent = `${fmt(d.count)} ${d.count === 1 ? "gallery" : "galleries"}`;
  $("empty").hidden = d.items.length > 0;
  $("empty").textContent = "No gallery matches these filters.";
  renderPagers();
}

// The same pager above and below the grid.
function makePager(box) {
  const button = (text, title, go) => el("button", { type: "button", title, onclick: () => goToPage(go()) }, text);
  const p = { box, first: button("«", "First page", () => 1), prev: button("‹", "Previous page", () => state.page - 1),
    input: el("input", { type: "number", class: "page-input", min: 1, step: 1, inputmode: "numeric", title: "Type a page number and press Enter" }),
    total: el("span", { class: "muted" }), next: button("›", "Next page", () => state.page + 1),
    last: button("»", "Last page", () => state.data?.pages || 1), range: el("span", { class: "muted small" }) };
  p.input.onchange = () => goToPage(parseInt(p.input.value, 10));
  box.replaceChildren(p.first, p.prev, el("span", { class: "page-jump" }, p.input, p.total), p.next, p.last, p.range);
  return p;
}
const pagers = [makePager($("pager-top")), makePager($("pager-bottom"))];

function renderPagers() {
  const { page, pages, count, per_page: per } = state.data;
  const from = count ? (page - 1) * per + 1 : 0;
  for (const p of pagers) {
    p.input.max = pages;
    if (document.activeElement !== p.input) p.input.value = page;
    p.input.style.width = `${String(pages).length + 3}ch`;
    p.total.textContent = `/ ${fmt(pages)}`;
    p.first.disabled = p.prev.disabled = page <= 1;
    p.last.disabled = p.next.disabled = page >= pages;
    p.range.textContent = `${fmt(from)}–${fmt(Math.min(count, page * per))} of ${fmt(count)}`;
    p.box.hidden = pages <= 1;
  }
}

function goToPage(n) {
  const pages = state.data?.pages || 1;
  const page = Math.min(pages, Math.max(1, Number.isFinite(n) ? Math.floor(n) : state.page));
  if (page === state.page) return;
  state.page = page;
  load({ push: true }).then(() => { $("lib-main").scrollTop = 0; });
}

// ---------------------------------------------------------------- wiring
async function init() {
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: "library-cover-size", fallback: 170 });
  state.settings = await loadSettings().catch(() => ({}));
  $("rating").replaceChildren(el("option", { value: "" }, "Any rating"),
    ...ratingChoices(state.settings.rating_system).map(([v, label]) => el("option", { value: v }, `${label} or more`)));
  const saved = new URLSearchParams(location.search.length > 1 ? location.search : localStorage.getItem(PREFS_KEY) || "");
  fromParams(saved);
  const pickers = {};
  for (const [kind, label, search] of [["studio", "Studio", "/api/studios/search"],
    ["performer", "Performer", "/api/performers/search"], ["tag", "Tag", "/api/tags/search"]]) {
    pickers[kind] = entityPicker($(`pick-${kind}`), { label, search, value: state[kind],
      onChange: (v) => { state[kind] = v; restart(); } });
  }
  let typing;
  $("q").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 350); };
  for (const id of ["status", "rating", "per-page"]) $(id).onchange = restart;
  $("sort").onchange = () => {
    // Names read A-Z; the rest newest/biggest/best first.
    setDirection($("sort").value === "name" ? "asc" : "desc");
    restart();
  };
  $("direction").onclick = () => { setDirection($("direction").dataset.value === "asc" ? "desc" : "asc"); restart(); };
  $("shuffle").onclick = () => { state.seed = Math.floor(Math.random() * 1e6); restart(); };
  window.addEventListener("popstate", () => {
    fromParams(new URLSearchParams(location.search));
    for (const k of Object.keys(pickers)) pickers[k].set(state[k]);
    load();
  });
  await load();
}

init().catch((e) => toast(e.message, true));
