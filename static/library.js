"use strict";
// The Library's gallery grid: filters and order kept in the URL (so Back returns to the same list)
// and remembered for the next visit. Also the galleries on a studio's or performer's page
// (<body data-fixed="studio">): limited to that one, remembering only the order and page size.

const FIXED = document.body.dataset.fixed || null; // "studio" / "performer"
const FIXED_ID = FIXED ? decodeURIComponent(location.pathname.split("/").pop()) : null;
const PREFS_KEY = FIXED ? "library-prefs-in-person" : "library-prefs";
const REMEMBERED_IN_PERSON = ["sort", "direction", "per_page"];
const state = { settings: null, studio: null, performer: null, tag: null, page: 1, seed: 1, data: null };
let loadToken = 0;

// ---------------------------------------------------------------- the URL and saved choices
function toParams() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  for (const k of ["studio", "performer", "tag"]) {
    if (state[k] && k !== FIXED) { p.set(k, state[k].id); p.set(`${k}_name`, state[k].name); }
  }
  for (const id of ["status", "rating"]) if ($(id).value) p.set(id, $(id).value);
  if ($("favorites").checked) p.set("favorites", "true");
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
    state[k] = p.get(k) && k !== FIXED ? { id: p.get(k), name: p.get(`${k}_name`) || p.get(k) } : null;
  }
  $("favorites").checked = p.get("favorites") === "true";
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
  localStorage.setItem(PREFS_KEY, FIXED
    ? new URLSearchParams([...params].filter(([k]) => REMEMBERED_IN_PERSON.includes(k))).toString() : params.toString());
  if (FIXED) params.set(FIXED, FIXED_ID);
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
  return data;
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
      favoriteButton(Object.assign(g, { kind: "gallery" })),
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
  if (!FIXED) libraryTabs("galleries");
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
  for (const id of ["status", "rating", "favorites", "per-page"]) $(id).onchange = restart;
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
