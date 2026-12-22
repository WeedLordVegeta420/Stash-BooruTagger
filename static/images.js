"use strict";
// The Library's Images view: images from every gallery (and those in none), filtered by tag chips
// (must have / must not have), studio, performer, rating, ♥ and 💦. A click opens the viewer over
// the grid; the ↗ on a thumbnail goes to the image's own page. Filters and order are kept in the
// URL (so Back returns to the same list) and remembered for the next visit.

const PREFS_KEY = "library-images-prefs";
const state = { settings: null, tags: { tags: [], any: false }, studio: null, performer: null, page: 1, seed: 1,
                data: null, count: null, similar: null, by: "content" };
let loadToken = 0;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  if (state.similar) { // images like one image: nothing else applies
    p.set("similar", state.similar);
    p.set("by", state.by);
    p.set("per_page", $("per-page").value);
    if (state.page > 1) p.set("page", state.page);
    return p;
  }
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  for (const t of state.tags.tags) p.append(t.not ? "not" : "tag", `${t.id}:${t.name}`);
  if (state.tags.any) p.set("any", "1");
  for (const k of ["studio", "performer"]) if (state[k]) { p.set(k, state[k].id); p.set(`${k}_name`, state[k].name); }
  if ($("rating").value) p.set("rating", $("rating").value);
  if ($("favorites").checked) p.set("favorites", "1");
  if ($("o").checked) p.set("o", "1");
  p.set("sort", $("sort").value);
  p.set("direction", $("direction").dataset.value);
  if ($("sort").value === "random") p.set("seed", state.seed);
  p.set("per_page", $("per-page").value);
  if (state.page > 1) p.set("page", state.page);
  return p;
}

function fromParams(p, fresh = false) {
  state.similar = p.get("similar") || null;
  state.by = p.get("by") === "characters" ? "characters" : "content";
  $("q").value = p.get("q") || "";
  const tag = (v, not) => { const [id, ...rest] = v.split(":"); return { id, name: rest.join(":") || id, not }; };
  state.tags = { tags: [...p.getAll("tag").map((v) => tag(v, false)), ...p.getAll("not").map((v) => tag(v, true))], any: p.get("any") === "1" };
  for (const k of ["studio", "performer"]) state[k] = p.get(k) ? { id: p.get(k), name: p.get(`${k}_name`) || p.get(k) } : null;
  $("favorites").checked = p.get("favorites") === "1";
  $("o").checked = p.get("o") === "1";
  for (const id of ["rating", "sort", "per-page"]) {
    const v = p.get(id === "per-page" ? "per_page" : id);
    if (v && [...$(id).options].some((o) => o.value === v)) $(id).value = v;
  }
  setDirection(p.get("direction") === "asc" ? "asc" : "desc");
  // A new visit gets a new random set; Back and reloads keep the one in the URL.
  state.seed = (!fresh && parseInt(p.get("seed"), 10)) || Math.floor(Math.random() * 1e6);
  state.page = fresh ? 1 : Math.max(1, parseInt(p.get("page"), 10) || 1);
  showSimilar();
}

// The "Images like this one" bar, and the filters hidden meanwhile.
function showSimilar() {
  const on = !!state.similar;
  $("similar-bar").hidden = !on;
  document.querySelector(".lib-head").classList.toggle("similar-mode", on);
  if (!on) return;
  $("sim-link").href = $("sim-name").href = `/library/image/${state.similar}`;
  $("sim-thumb").src = imageUrl(state.similar, "thumbnail");
  for (const b of $("sim-by").children) b.classList.toggle("on", b.dataset.value === state.by);
}

const filtered = () => !!($("q").value.trim() || state.tags.tags.length || state.studio || state.performer ||
  $("rating").value || $("favorites").checked || $("o").checked);

function setDirection(d) {
  const b = $("direction");
  b.dataset.value = d;
  b.textContent = d === "asc" ? "↑" : "↓";
  b.title = d === "asc" ? "Ascending" : "Descending";
}

// ---------------------------------------------------------------- loading
// The page and its count are asked for together; the count (slow on millions of images) follows.
async function load({ push = false } = {}) {
  const token = ++loadToken;
  const params = toParams();
  const url = `${location.pathname}?${params}`;
  if (push) history.pushState(null, "", url); else history.replaceState(null, "", url);
  $("clear-filters").hidden = !filtered();
  if (!state.similar) { // (a "like this one" list isn't what the next visit should open on)
    const remembered = new URLSearchParams(params);
    remembered.delete("page");
    remembered.delete("seed");
    localStorage.setItem(PREFS_KEY, remembered.toString());
  }
  $("shuffle").hidden = $("sort").value !== "random";
  $("direction").hidden = $("sort").value === "random";
  $("grid").classList.add("loading");
  const filterKey = (() => { const f = new URLSearchParams(params); f.delete("page"); f.delete("per_page"); return f.toString(); })();
  if (filterKey !== state.countKey) {
    state.countKey = filterKey;
    state.count = null;
    $("summary").textContent = "Counting…";
    api("/api/library/images/count?" + params).then((r) => {
      if (state.countKey !== filterKey) return;
      state.count = r.count;
      renderCount();
    }).catch(() => {});
  }
  let data;
  try {
    data = await api("/api/library/images?" + params);
  } catch (e) {
    if (token === loadToken) { $("grid").classList.remove("loading"); toast(e.message, true); }
    return null;
  }
  if (token !== loadToken) return null;
  state.data = data;
  state.page = data.page;
  render();
  return data;
}

function restart() {
  state.page = 1;
  load();
}

// ---------------------------------------------------------------- rendering
function card(img, n) {
  // A box with three things in it: the picture (a link to the image's page, opening the viewer on a
  // plain click), the ↗ straight to the page, and the ♥.
  const hit = el("a", { class: "img-hit", href: `/library/image/${img.id}`, title: img.title,
    onclick: (e) => {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return; // (a new tab: the image's page)
      e.preventDefault();
      view(n);
    } },
    el("img", { src: imageUrl(img.id, "thumbnail"), alt: img.title || "", loading: "lazy" }));
  if (img.score != null) hit.title = `${img.title} · ${Math.round(img.score * 100)}% alike`;
  const heart = el("button", { type: "button", class: "lib-fav img-fav", onclick: async () => {
    try {
      Object.assign(img, await api(`/api/library/image/${img.id}/favorite`, { method: "POST", body: { favorite: !img.favorite } }));
    } catch (err) { toast(err.message, true); return; }
    showFavorite(heart, img.favorite);
  } });
  showFavorite(heart, img.favorite);
  return el("div", { class: "img-card", "data-id": img.id }, hit,
    ratingBanner(img.rating100, state.settings?.rating_system),
    img.clip ? el("span", { class: "img-clip", title: "A clip" }, "▶") : null,
    img.o_counter ? el("span", { class: "gal-page-o", title: `O count: ${img.o_counter}` }, `💦 ${fmt(img.o_counter)}`) : null,
    el("a", { class: "img-open", href: `/library/image/${img.id}`, title: "Open the image's page", "aria-label": `Open the page of ${img.title || "this image"}` }, "↗"),
    heart);
}

function render() {
  const d = state.data;
  $("grid").classList.remove("loading");
  $("grid").replaceChildren(...d.items.map(card));
  $("empty").hidden = d.items.length > 0;
  $("empty").textContent = !state.similar ? "No image matches these filters." : {
    building: "Getting ready: the similarity index is being built (the first time takes a few minutes). Try again shortly.",
    nothing: "Nothing to go on yet: this image has no tags or performers, and the model hasn't looked at it (open its page to run it).",
    no_characters: "No characters were recognised in this image: try Similar content.",
    no_tags: "Not enough was recognised in this image to go on.",
  }[d.state] || "No image is alike enough.";
  renderCount();
}

function renderCount() {
  const d = state.data;
  if (state.count == null) {
    if (d) $("summary").textContent = "Counting…";
    pagers.render({ page: d?.page || 1, pages: d?.page || 1, count: 0, per_page: d?.per_page || 60 });
    return;
  }
  $("summary").textContent = `${state.similar && state.count >= 600 ? "600+" : fmt(state.count)} ${state.count === 1 ? "image" : "images"}${state.similar ? " like this one" : ""}`;
  if (d) pagers.render({ page: d.page, pages: Math.max(1, Math.ceil(state.count / d.per_page)), count: state.count, per_page: d.per_page });
}

const pagers = pagerPair([$("pager-top"), $("pager-bottom")], (n) => {
  state.page = n;
  load({ push: true }).then(() => { $("lib-main").scrollTop = 0; });
});

// The viewer, over the grid: past either end of the page it turns the page (and the grid with it).
function view(n) {
  openViewer({
    items: state.data.items, index: n, settings: state.settings,
    turn: async (dir) => {
      const pages = state.count == null ? Infinity : Math.ceil(state.count / state.data.per_page);
      const to = state.page + dir;
      if (to < 1 || to > pages) return null;
      state.page = to;
      const d = await load({ push: true });
      if (!d || !d.items.length) return null;
      return { items: d.items, index: dir > 0 ? 0 : d.items.length - 1 };
    },
    changed: (img) => {
      const c = $("grid").querySelector(`.img-card[data-id="${img.id}"]`);
      if (c) c.replaceWith(card(img, state.data.items.indexOf(img)));
    },
  });
}

// ---------------------------------------------------------------- wiring
async function init() {
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: "library-image-size", fallback: 160 });
  state.settings = await loadSettings().catch(() => ({}));
  $("rating").replaceChildren(el("option", { value: "" }, "Any rating"),
    ...ratingFilterChoices(state.settings.rating_system).map(([v, label]) => el("option", { value: v }, label)));
  if (!state.settings.o_counter) { // (O counter off)
    $("sort").querySelector('option[value="o"]').remove();
    $("o-filter").remove();
    $("grid").insertAdjacentHTML("beforebegin", '<input id="o" type="checkbox" hidden>');
  }
  const fromUrl = location.search.length > 1;
  fromParams(new URLSearchParams(fromUrl ? location.search : localStorage.getItem(PREFS_KEY) || "sort=random"), !fromUrl);
  const tags = tagChips($("pick-tags"), { value: state.tags, onChange: (v) => { state.tags = v; restart(); } });
  const pickers = {};
  for (const [kind, label, search] of [["studio", "Studio", "/api/studios/search"], ["performer", "Performer", "/api/performers/search"]]) {
    pickers[kind] = entityPicker($(`pick-${kind}`), { label, search, value: state[kind], onChange: (v) => { state[kind] = v; restart(); } });
  }
  let typing;
  $("q").oninput = () => { clearTimeout(typing); typing = setTimeout(restart, 350); };
  for (const id of ["rating", "favorites", "o", "per-page"]) $(id).onchange = restart;
  $("sort").onchange = () => { setDirection($("sort").value === "path" ? "asc" : "desc"); restart(); };
  $("direction").onclick = () => { setDirection($("direction").dataset.value === "asc" ? "desc" : "asc"); restart(); };
  $("shuffle").onclick = () => { state.seed = Math.floor(Math.random() * 1e6); restart(); };
  $("saved-menu").onclick = () => savedMenu({ kind: "images", query: () => (state.similar ? null : toParams().toString()) });
  $("clear-filters").onclick = () => {
    $("q").value = "";
    $("rating").value = "";
    $("favorites").checked = $("o").checked = false;
    state.tags = { tags: [], any: false };
    tags.set(state.tags);
    for (const k of Object.keys(pickers)) { state[k] = null; pickers[k].set(null); }
    state.page = 1;
    load({ push: true });
  };
  for (const b of $("sim-by").children) {
    b.onclick = () => { state.by = b.dataset.value; state.page = 1; showSimilar(); load({ push: true }); };
  }
  window.addEventListener("popstate", () => {
    fromParams(new URLSearchParams(location.search));
    tags.set(state.tags);
    for (const k of Object.keys(pickers)) pickers[k].set(state[k]);
    load();
  });
  await load();
}

init().catch((e) => toast(e.message, true));
