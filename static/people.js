"use strict";
// The Library's Studios and Performers tabs: a grid of either, with filters and order kept in the
// URL (so Back returns to the same list) and remembered for the next visit, one set per tab.

const KIND = location.pathname.endsWith("/performers") ? "performer" : "studio";
const PLURAL = `${KIND}s`;
const PREFS_KEY = `library-${PLURAL}-prefs`;
const state = { settings: null, tag: null, page: 1, seed: 1, data: null };
let loadToken = 0;
let tagPicker;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  if ($("favorites").checked) p.set("favorites", "true");
  if ($("empty").checked) p.set("empty", "true");
  if (state.tag) { p.set("tag", state.tag.id); p.set("tag_name", state.tag.name); }
  for (const id of ["rating", "reading"]) if ($(id).value) p.set(id, $(id).value);
  p.set("sort", $("sort").value);
  p.set("direction", $("direction").dataset.value);
  if ($("sort").value === "random") p.set("seed", state.seed);
  p.set("per_page", $("per-page").value);
  if (state.page > 1) p.set("page", state.page);
  return p;
}

function fromParams(p) {
  $("q").value = p.get("q") || "";
  $("favorites").checked = p.get("favorites") === "true";
  $("empty").checked = p.get("empty") === "true";
  state.tag = p.get("tag") ? { id: p.get("tag"), name: p.get("tag_name") || p.get("tag") } : null;
  tagPicker?.set(state.tag);
  for (const id of ["rating", "reading", "sort", "per-page"]) {
    const v = p.get(id === "per-page" ? "per_page" : id);
    $(id).value = v && [...$(id).options].some((o) => o.value === v) ? v : $(id).options[id === "per-page" ? 1 : 0].value;
  }
  setDirection(p.get("direction") || defaultDirection());
  state.seed = parseInt(p.get("seed"), 10) || Math.floor(Math.random() * 1e6);
  state.page = Math.max(1, parseInt(p.get("page"), 10) || 1);
}

// Any search or filter set.
const filtered = () => !!($("q").value.trim() || $("favorites").checked || $("empty").checked || state.tag ||
  $("rating").value || $("reading").value);

// Names read A-Z; the rest most/best/latest first.
const defaultDirection = () => ($("sort").value === "name" ? "asc" : "desc");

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
  $("clear-filters").hidden = !filtered();
  localStorage.setItem(PREFS_KEY, params.toString());
  $("shuffle").hidden = $("sort").value !== "random";
  $("grid").classList.add("loading");
  let data;
  try {
    data = await api(`/api/library/${PLURAL}?` + params);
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

function render() {
  const d = state.data;
  $("grid").classList.remove("loading");
  const sort = $("sort").value, galleries = (p) => `${fmt(p.galleries)} ${p.galleries === 1 ? "gallery" : "galleries"}`;
  $("grid").replaceChildren(...d.items.map((p) => personCard(p, { onFavorite: toggleFavorite, ratingSystem: state.settings?.rating_system,
    extra: sort === "time" && p.reading?.seconds ? `⏱ ${readTime(p.reading.seconds)} · ${galleries(p)}`
      : sort === "o" && p.o ? `💦 ${fmt(p.o)} · ${fmt(p.images)} images` : undefined })));
  $("summary").textContent = `${fmt(d.count)} ${d.count === 1 ? KIND : PLURAL}`;
  $("empty-list").hidden = d.items.length > 0;
  $("empty-list").textContent = ["read", "time"].includes($("sort").value) && !$("reading").value
    ? `You haven't read a gallery of any ${KIND} matching these filters yet.`
    : `No ${KIND} matches these filters.`;
  pagers.render(d);
}

const pagers = pagerPair([$("pager-top"), $("pager-bottom")], (n) => {
  state.page = n;
  load({ push: true }).then(() => { $("lib-main").scrollTop = 0; });
});

// ---------------------------------------------------------------- wiring
async function init() {
  $("page-title").textContent = KIND === "studio" ? "Studios" : "Performers";
  document.title = `${$("page-title").textContent} · Stash BooruTagger`;
  $("q").placeholder = KIND === "studio" ? "Search studio names…" : "Search names and aliases…";
  $("empty-label").title = KIND === "studio"
    ? "Also list studios that have no galleries"
    : "Also list performers that have no galleries (characters tagged only on loose images)";
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: `library-${PLURAL}-size`, fallback: 150 });
  state.settings = await loadSettings().catch(() => ({}));
  if (!state.settings.o_counter) $("sort").querySelector('option[value="o"]').remove(); // (O counter off)
  $("rating").replaceChildren(el("option", { value: "" }, "Any rating"),
    ...ratingFilterChoices(state.settings.rating_system).map(([v, label]) => el("option", { value: v }, label)));
  tagPicker = entityPicker($("pick-tag"), { label: "Tag", search: "/api/tags/search", value: null,
    onChange: (v) => { state.tag = v; restart(); } });
  fromParams(new URLSearchParams(location.search.length > 1 ? location.search : localStorage.getItem(PREFS_KEY) || ""));
  let typing;
  $("q").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 350); };
  for (const id of ["favorites", "empty", "rating", "reading", "per-page"]) $(id).onchange = restart;
  $("sort").onchange = () => { setDirection(defaultDirection()); restart(); };
  $("direction").onclick = () => { setDirection($("direction").dataset.value === "asc" ? "desc" : "asc"); restart(); };
  $("shuffle").onclick = () => { state.seed = Math.floor(Math.random() * 1e6); restart(); };
  $("saved-menu").onclick = () => savedMenu({ kind: PLURAL, query: () => toParams().toString() });
  // Back to no search and no filters (Back in the browser returns to the filtered list).
  $("clear-filters").onclick = () => {
    $("q").value = "";
    $("favorites").checked = $("empty").checked = false;
    $("rating").value = $("reading").value = "";
    state.tag = null;
    tagPicker.set(null);
    state.page = 1;
    load({ push: true });
  };
  window.addEventListener("popstate", () => { fromParams(new URLSearchParams(location.search)); load(); });
  await load();
}

init().catch((e) => toast(e.message, true));
