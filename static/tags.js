"use strict";
// The Library's Tags tab: every tag in use (on galleries or images, or a narrower Show), with a
// parent filter for one tag's children. Filters and order are kept in the URL (so Back returns to
// the same list) and remembered for the next visit.

const PREFS_KEY = "library-tags-prefs";
const state = { settings: null, parent: null, page: 1, seed: 1, data: null };
let loadToken = 0;
let parentPicker;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  if ($("show").value !== "any") p.set("show", $("show").value);
  if (state.parent) { p.set("parent", state.parent.id); p.set("parent_name", state.parent.name); }
  if ($("favorites").checked) p.set("favorites", "true");
  if ($("reading").value) p.set("reading", $("reading").value);
  p.set("sort", $("sort").value);
  p.set("direction", $("direction").dataset.value);
  if ($("sort").value === "random") p.set("seed", state.seed);
  p.set("per_page", $("per-page").value);
  if (state.page > 1) p.set("page", state.page);
  return p;
}

function fromParams(p) {
  $("q").value = p.get("q") || "";
  state.parent = p.get("parent") ? { id: p.get("parent"), name: p.get("parent_name") || p.get("parent") } : null;
  $("favorites").checked = p.get("favorites") === "true";
  for (const id of ["show", "reading", "sort", "per-page"]) {
    const v = p.get(id === "per-page" ? "per_page" : id);
    $(id).value = v && [...$(id).options].some((o) => o.value === v) ? v : $(id).options[id === "per-page" ? 1 : 0].value;
  }
  setDirection(p.get("direction") || defaultDirection());
  state.seed = parseInt(p.get("seed"), 10) || Math.floor(Math.random() * 1e6);
  state.page = Math.max(1, parseInt(p.get("page"), 10) || 1);
  parentPicker?.set(state.parent);
}

// Any search or filter set (Show isn't one: it's which tags count as the list).
const filtered = () => !!($("q").value.trim() || state.parent || $("favorites").checked || $("reading").value);

// Names read A-Z; the rest most/latest first.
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
    data = await api("/api/library/tags?" + params);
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

// A tag's card: as a studio's, with its child tags noted and 💦 when ordered by it.
function tagCard(t) {
  const sort = $("sort").value;
  const counts = [`${fmt(t.galleries)} ${t.galleries === 1 ? "gallery" : "galleries"}`, `${fmt(t.images)} images`];
  const extra = sort === "time" && t.reading?.seconds ? `⏱ ${readTime(t.reading.seconds)} · ${counts[0]}`
    : sort === "o" && t.o ? `💦 ${fmt(t.o)} · ${counts[1]}` : undefined;
  const card = personCard(t, { onFavorite: toggleFavorite, extra });
  if (t.children) {
    card.querySelector(".lib-cover").append(el("button", {
      type: "button", class: "lib-badge lib-children", title: `List its ${fmt(t.children)} child tags`,
      onclick: (e) => { e.preventDefault(); e.stopPropagation(); pickParent({ id: t.id, name: t.name }); },
    }, `${fmt(t.children)} child tag${t.children === 1 ? "" : "s"}`));
  }
  return card;
}

function pickParent(v) {
  state.parent = v;
  parentPicker.set(v);
  state.page = 1;
  load({ push: true });
}

function render() {
  const d = state.data;
  $("grid").classList.remove("loading");
  $("grid").replaceChildren(...d.items.map(tagCard));
  $("summary").textContent = `${fmt(d.count)} ${d.count === 1 ? "tag" : "tags"}`;
  $("empty-list").hidden = d.items.length > 0;
  const sort = $("sort").value;
  $("empty-list").textContent = ["read", "time"].includes(sort) && !$("reading").value
    ? "You haven't read a gallery with any tag matching these filters yet."
    : sort === "o" ? "No image with a tag matching these filters has a 💦 yet."
    : state.parent ? `No child tag of ${state.parent.name} matches these filters (try Show: All tags).`
    : "No tag matches these filters.";
  pagers.render(d);
}

const pagers = pagerPair([$("pager-top"), $("pager-bottom")], (n) => {
  state.page = n;
  load({ push: true }).then(() => { $("lib-main").scrollTop = 0; });
});

// ---------------------------------------------------------------- wiring
async function init() {
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: "library-tags-size", fallback: 150 });
  state.settings = await loadSettings().catch(() => ({}));
  if (!state.settings.o_counter) $("sort").querySelector('option[value="o"]').remove(); // (O counter off)
  parentPicker = entityPicker($("pick-parent"), { label: "Parent", search: "/api/tags/search", value: null,
    onChange: (v) => { state.parent = v; restart(); } });
  fromParams(new URLSearchParams(location.search.length > 1 ? location.search : localStorage.getItem(PREFS_KEY) || ""));
  let typing;
  $("q").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 350); };
  for (const id of ["show", "favorites", "reading", "per-page"]) $(id).onchange = restart;
  $("sort").onchange = () => { setDirection(defaultDirection()); restart(); };
  $("direction").onclick = () => { setDirection($("direction").dataset.value === "asc" ? "desc" : "asc"); restart(); };
  $("shuffle").onclick = () => { state.seed = Math.floor(Math.random() * 1e6); restart(); };
  // Back to no search and no filters (Back in the browser returns to the filtered list).
  $("clear-filters").onclick = () => {
    $("q").value = "";
    $("favorites").checked = false;
    $("reading").value = "";
    state.parent = null;
    parentPicker.set(null);
    state.page = 1;
    load({ push: true });
  };
  window.addEventListener("popstate", () => { fromParams(new URLSearchParams(location.search)); load(); });
  await load();
}

init().catch((e) => toast(e.message, true));
