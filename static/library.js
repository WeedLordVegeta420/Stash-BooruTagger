"use strict";
// The Library's gallery grid: filters and order kept in the URL (so Back returns to the same list)
// and remembered for the next visit. Also the galleries on a studio's or performer's page
// (<body data-fixed="studio">): limited to that one, remembering only the order and page size.

const FIXED = document.body.dataset.fixed || null; // "studio" / "performer"
const FIXED_ID = FIXED ? decodeURIComponent(location.pathname.split("/").pop()) : null;
const PREFS_KEY = FIXED ? "library-prefs-in-person" : "library-prefs";
const REMEMBERED_IN_PERSON = ["sort", "direction", "per_page"];
const state = { settings: null, studio: null, performer: null, tag: null, page: 1, seed: 1, data: null,
                similar: null, by: "content" }; // similar: galleries like this one (a gallery page's See all)
let loadToken = 0;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  if (state.similar) { // nothing else applies
    p.set("similar", state.similar);
    p.set("by", state.by);
    p.set("per_page", $("per-page").value);
    if (state.page > 1) p.set("page", state.page);
    return p;
  }
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  for (const k of ["studio", "performer", "tag"]) {
    if (state[k] && k !== FIXED) { p.set(k, state[k].id); p.set(`${k}_name`, state[k].name); }
  }
  for (const id of ["status", "pending", "rating"]) if ($(id).value) p.set(id, $(id).value);
  if ($("favorites").checked) p.set("favorites", "true");
  if ($("series-cards")?.checked) p.set("series_cards", "true");
  if ($("want")?.checked) p.set("want", "true");
  if ($("collection")?.value) p.set("collection", $("collection").value);
  p.set("sort", $("sort").value);
  p.set("direction", $("direction").dataset.value);
  if ($("sort").value === "random") p.set("seed", state.seed);
  p.set("per_page", $("per-page").value);
  if (state.page > 1) p.set("page", state.page);
  return p;
}

function fromParams(p) {
  state.similar = FIXED ? null : p.get("similar") || null;
  state.by = p.get("by") === "characters" ? "characters" : "content";
  $("q").value = p.get("q") || "";
  for (const k of ["studio", "performer", "tag"]) {
    state[k] = p.get(k) && k !== FIXED ? { id: p.get(k), name: p.get(`${k}_name`) || p.get(k) } : null;
  }
  $("favorites").checked = p.get("favorites") === "true";
  if ($("series-cards")) $("series-cards").checked = p.get("series_cards") === "true";
  if ($("want")) $("want").checked = p.get("want") === "true";
  if ($("collection")) {
    const c = p.get("collection") || "";
    if (c && ![...$("collection").options].some((o) => o.value === c)) $("collection").append(el("option", { value: c }, `Collection ${c}`));
    $("collection").value = c;
    $("collection").hidden = $("collection").options.length < 2;
  }
  for (const id of ["status", "pending", "rating", "sort", "per-page"]) {
    const v = p.get(id === "per-page" ? "per_page" : id);
    if (v && [...$(id).options].some((o) => o.value === v)) $(id).value = v;
  }
  setDirection(p.get("direction") === "asc" ? "asc" : "desc");
  state.seed = parseInt(p.get("seed"), 10) || Math.floor(Math.random() * 1e6);
  state.page = Math.max(1, parseInt(p.get("page"), 10) || 1);
  showSimilar();
}

// The "Galleries like this one" bar, and the filters hidden meanwhile.
function showSimilar(of) {
  if (!$("similar-bar")) return; // (a studio's, performer's or tag's page)
  const on = !!state.similar;
  $("similar-bar").hidden = !on;
  document.querySelector(".lib-head").classList.toggle("similar-mode", on);
  $("select-toggle").hidden = on || selection.on;
  if (!on) return;
  $("sim-link").href = $("sim-name").href = `/library/gallery/${state.similar}`;
  if (of) {
    $("sim-name").textContent = of.name || "this one";
    $("sim-thumb").hidden = !of.cover_id;
    if (of.cover_id) $("sim-thumb").src = imageUrl(of.cover_id, "thumbnail");
  }
  for (const b of $("sim-by").children) b.classList.toggle("on", b.dataset.value === state.by);
}

// Any search or filter set (on a studio's or performer's page, its own one doesn't count).
const filtered = () => !!($("q").value.trim() || $("status").value || $("pending").value || $("rating").value || $("favorites").checked || $("want")?.checked || !!$("collection")?.value ||
  ["studio", "performer", "tag"].some((k) => k !== FIXED && state[k]));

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
  if (!state.similar) { // (a "like this one" list isn't what the next visit should open on)
    localStorage.setItem(PREFS_KEY, FIXED
      ? new URLSearchParams([...params].filter(([k]) => REMEMBERED_IN_PERSON.includes(k))).toString() : params.toString());
  }
  if (FIXED) params.set(FIXED, FIXED_ID);
  $("shuffle").hidden = $("sort").value !== "random";
  $("grid").classList.add("loading");
  if (state.similar || $("status").value || $("pending").value || $("series-cards")?.checked || $("want")?.checked || $("collection")?.value ||
      ["read", "time", "o"].includes($("sort").value)) $("summary").textContent = "Listing galleries…";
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
  if (state.similar) showSimilar(data.similar_to);
  history.replaceState(null, "", `${location.pathname}?${toParams()}`);
  render();
  return data;
}

function restart() {
  state.page = 1;
  selection.ids.clear(); // (new filters: the picks were from another list)
  showSelection();
  load();
}

// ---------------------------------------------------------------- rendering
function card(g) {
  if (g.series_card) return seriesCard(g.series_card); // (One card per series)
  // Ordered by read time: that time leads the line under the name.
  const meta = g.score != null ? [`${Math.round(g.score * 100)}% alike`, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].join(" · ")
    : $("sort").value === "time" && g.progress?.seconds
    ? [`⏱ ${readTime(g.progress.seconds)}`, g.circle || g.studio?.name, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].filter(Boolean).join(" · ")
    : undefined;
  const c = galleryCard(g, { ratingSystem: state.settings?.rating_system, meta });
  c.dataset.id = g.id;
  c.classList.toggle("selected", selection.ids.has(g.id));
  return c;
}

// ---------------------------------------------------------------- selecting
// ☑ Select turns clicks on covers into picking them (Shift-click picks a run); the bar then marks
// the picked galleries read or unread together. Picks stay while paging, and go when the filters
// change (so nothing out of sight is marked by surprise).
const selection = { on: false, ids: new Set(), last: null };

function showSelection() {
  const n = selection.ids.size;
  $("grid").classList.toggle("selecting", selection.on);
  $("select-toggle").hidden = selection.on || !!state.similar;
  $("bulk-bar").hidden = !selection.on;
  const here = new Set((state.data?.items || []).map((g) => g.id));
  const away = [...selection.ids].filter((i) => !here.has(i)).length;
  $("bulk-count").textContent = `${fmt(n)} selected` + (away ? ` (${fmt(away)} on other pages)` : "");
  $("bulk-read").disabled = $("bulk-unread").disabled = $("bulk-none").disabled = !n;
  for (const b of ["bulk-collection", "bulk-want"]) if ($(b)) $(b).disabled = !n;
  for (const c of $("grid").querySelectorAll(".lib-card")) c.classList.toggle("selected", selection.ids.has(c.dataset.id));
}

function selecting(on) {
  selection.on = on;
  if (!on) { selection.ids.clear(); selection.last = null; }
  showSelection();
}

function pick(e) {
  if (!selection.on) return;
  const c = e.target.closest(".lib-card");
  if (!c) return;
  e.preventDefault();
  e.stopPropagation(); // (not the card's link, nor its ♡)
  if (c.classList.contains("lib-series-card")) { toast("A series can't be picked here: open it to work on its parts"); return; }
  const order = (state.data?.items || []).map((g) => g.id);
  const id = c.dataset.id;
  if (e.shiftKey && selection.last != null && order.includes(selection.last)) {
    const [a, b] = [order.indexOf(selection.last), order.indexOf(id)].sort((x, y) => x - y);
    const on = !selection.ids.has(id);
    for (const i of order.slice(a, b + 1)) on ? selection.ids.add(i) : selection.ids.delete(i);
  } else {
    selection.ids.has(id) ? selection.ids.delete(id) : selection.ids.add(id);
  }
  selection.last = id;
  showSelection();
}

async function markSelected(read) {
  const ids = [...selection.ids];
  const n = `${fmt(ids.length)} ${ids.length === 1 ? "gallery" : "galleries"}`;
  if (!read && !confirm(`Mark ${n} unread?\n\nTheir place, read counts and finish dates are forgotten (their reading time stays in the statistics).`)) return;
  for (const b of ["bulk-read", "bulk-unread"]) $(b).disabled = true;
  try {
    const r = await api("/api/reading/bulk", { method: "POST", body: { ids, read } });
    toast(`Marked ${fmt(r.marked)} ${r.marked === 1 ? "gallery" : "galleries"} ${read ? "read" : "unread"}`);
    selection.ids.clear();
    await load();
  } catch (e) { toast(e.message, true); }
  showSelection();
}

// Add the selected galleries to a collection (picked or made), or to Want to Read; they stay selected.
async function collectSelected() {
  const ids = [...selection.ids];
  const c = await addToCollection(ids, `Add ${fmt(ids.length)} ${ids.length === 1 ? "gallery" : "galleries"} to a collection`);
  if (!c) return;
  toast(`Added to ${c.name}`, false, { label: "Open it", run: () => { location.href = `/library/collections/${c.id}`; } });
  await loadCollections();
}
async function queueSelected() {
  const ids = [...selection.ids];
  try {
    await api("/api/want/add", { method: "POST", body: { gallery_ids: ids, skip_existing: true } });
  } catch (e) { toast(e.message, true); return; }
  toast(`Added to Want to Read`);
  await load();
}
// The collection filter's choices (hidden while there are none).
async function loadCollections() {
  if (!$("collection")) return;
  const all = await api("/api/lists/search?kind=collection&q=&limit=50").catch(() => []);
  const cur = $("collection").value;
  $("collection").replaceChildren(el("option", { value: "" }, "Any collection"),
    ...all.sort((a, b) => a.name.localeCompare(b.name)).map((c) => el("option", { value: c.id }, `▦ ${c.name}`)));
  if (cur && ![...$("collection").options].some((o) => o.value === cur)) $("collection").append(el("option", { value: cur }, `Collection ${cur}`));
  $("collection").value = cur;
  $("collection").hidden = $("collection").options.length < 2;
}

function render() {
  const d = state.data;
  $("grid").classList.remove("loading");
  $("grid").replaceChildren(...d.items.map(card));
  showSelection();
  $("summary").textContent = `${state.similar && d.count >= 600 ? "600+" : fmt(d.count)} ${d.count === 1 ? "gallery" : "galleries"}${state.similar ? " like this one" : ""}`;
  $("empty").hidden = d.items.length > 0;
  $("empty").textContent = !state.similar ? "No gallery matches these filters." : {
    building: "Getting ready: the similarity index is being built (the first time takes a few minutes). Try again shortly.",
    nothing: "Nothing to go on yet: no tags or performers on this gallery or its pages, and the model hasn't looked at them.",
    no_characters: "No characters were recognised in this gallery: try Similar content.",
    no_tags: "Not enough was recognised in this gallery to go on.",
  }[d.state] || "No gallery is alike enough.";
  renderPagers();
}

const pagers = pagerPair([$("pager-top"), $("pager-bottom")], (n) => {
  state.page = n;
  // Back to the top of the galleries (on a studio's or performer's page, they're below its details).
  load({ push: true }).then(() => { $("lib-main").scrollTop = $("galleries")?.offsetTop ?? 0; });
});
const renderPagers = () => pagers.render(state.data);

// ---------------------------------------------------------------- wiring
async function init() {
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: "library-cover-size", fallback: 170 });
  state.settings = await loadSettings().catch(() => ({}));
  $("rating").replaceChildren(el("option", { value: "" }, "Any rating"),
    ...ratingFilterChoices(state.settings.rating_system).map(([v, label]) => el("option", { value: v }, label)));
  if (!state.settings.o_counter) $("sort").querySelector('option[value="o"]').remove(); // (O counter off)
  await loadCollections();
  const saved = new URLSearchParams(location.search.length > 1 ? location.search : localStorage.getItem(PREFS_KEY) || "");
  fromParams(saved);
  const pickers = {};
  for (const [kind, label, search] of [["studio", "Studio", "/api/studios/search"],
    ["performer", "Performer", "/api/performers/search"], ["tag", "Tag", "/api/tags/search"]]) {
    if (!$(`pick-${kind}`)) continue; // (a studio's page has no studio picker)
    pickers[kind] = entityPicker($(`pick-${kind}`), { label, search, value: state[kind],
      onChange: (v) => { state[kind] = v; restart(); } });
  }
  let typing;
  $("q").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 350); };
  for (const id of ["status", "pending", "rating", "favorites", "per-page", "series-cards", "want", "collection"]) if ($(id)) $(id).onchange = restart;
  for (const b of $("views")?.querySelectorAll("button[data-href]") || []) b.onclick = () => { location.href = b.dataset.href; };
  $("sort").onchange = () => {
    // Names read A-Z; the rest newest/biggest/best first.
    setDirection($("sort").value === "name" ? "asc" : "desc");
    restart();
  };
  $("direction").onclick = () => { setDirection($("direction").dataset.value === "asc" ? "desc" : "asc"); restart(); };
  $("shuffle").onclick = () => { state.seed = Math.floor(Math.random() * 1e6); restart(); };
  // Back to no search and no filters (Back in the browser returns to the filtered list).
  $("clear-filters").onclick = () => {
    $("q").value = "";
    $("status").value = "";
    $("pending").value = "";
    $("rating").value = "";
    $("favorites").checked = false;
    if ($("want")) $("want").checked = false;
    if ($("collection")) $("collection").value = "";
    for (const k of Object.keys(pickers)) { state[k] = null; pickers[k].set(null); }
    state.page = 1;
    selection.ids.clear();
    showSelection();
    load({ push: true });
  };
  for (const b of $("sim-by")?.children || []) { // (not on a studio's, performer's or tag's page)
    b.onclick = () => { state.by = b.dataset.value; state.page = 1; showSimilar(); load({ push: true }); };
  }
  $("grid").addEventListener("click", pick, true);
  $("select-toggle").onclick = () => selecting(true);
  $("bulk-done").onclick = () => selecting(false);
  $("bulk-none").onclick = () => { selection.ids.clear(); showSelection(); };
  $("bulk-page").onclick = () => { for (const g of state.data?.items || []) if (!g.series_card) selection.ids.add(g.id); showSelection(); };
  $("bulk-read").onclick = () => markSelected(true);
  $("bulk-unread").onclick = () => markSelected(false);
  if ($("bulk-collection")) $("bulk-collection").onclick = collectSelected;
  if ($("bulk-want")) $("bulk-want").onclick = queueSelected;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && selection.on && !e.target.matches("input, select, textarea")) selecting(false);
  });
  window.addEventListener("popstate", () => {
    fromParams(new URLSearchParams(location.search));
    for (const k of Object.keys(pickers)) pickers[k].set(state[k]);
    load();
  });
  await load();
}

init().catch((e) => toast(e.message, true));
