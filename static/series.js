// Series and Collections (views of the Galleries tab), both the app's own lists (app/lists.py):
// Stash's Groups hold only scenes.
//   /library/series, /library/collections: every series, or every collection.
//   /library/series/{id}: one series: its parts in order, Continue, ✎ Edit (name, description, cover,
//     parts and their order).
//   /library/collections/{id}: one collection. An ordered one is like a series (#1, #2… in your
//     order); an unordered one pages through its galleries with the Library's sorts.
const KIND = location.pathname.startsWith("/library/collections") ? "collection" : "series";
const K = KIND === "series"
  ? { one: "series", many: "series", Many: "Series", base: "/library/series", items: "Parts", item: (n) => `Part ${n}`,
      card: (s) => seriesCard(s, { ratingSystem: settings.rating_system }) }
  : { one: "collection", many: "collections", Many: "Collections", base: "/library/collections", items: "Galleries",
      item: (n) => `#${n}`, card: collectionCard };
const listId = (location.pathname.match(/^\/library\/(?:series|collections)\/([^/]+)/) || [])[1] || null;
let settings = {}, series = null;
const ordered = () => KIND === "series" || !!series?.ordered;
const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many}`;

// ---------------------------------------------------------------- every series / collection
let searchTimer, listed = null;
// Their order and filters (kept per kind): each sort has its natural direction (names A-Z, the rest
// most first); ↑↓ turns it round. Never read ones go last when sorted by reading. Random keeps its
// order for the visit (🔀 shuffles again). Filters and paging happen here: the list is every one.
const LIST_SORT_KEY = `${KIND}-list-sort`;
let listPage = 1, listPagers = null;
const listSeed = () => Number(sessionStorage.getItem(`${KIND}-list-seed`)) || reseed();
function reseed() { const s = 1 + Math.floor(Math.random() * 1e9); sessionStorage.setItem(`${KIND}-list-seed`, s); return s; }
function listPrefs() { return JSON.parse(localStorage.getItem(LIST_SORT_KEY) || "{}"); }
function savePrefs(changes) { localStorage.setItem(LIST_SORT_KEY, JSON.stringify({ ...listPrefs(), ...changes })); }
function listOrder() {
  const saved = listPrefs();
  const ok = LIST_SORTS[saved.sort] && (saved.sort !== "rating" || KIND === "series");  // (only a series is rated)
  return { sort: ok ? saved.sort : "updated", dir: saved.dir === "asc" || saved.dir === "desc" ? saved.dir : null };
}
function shownLists(all) {  // (filters and order: library-common.js filterSortLists)
  const { sort, dir } = listOrder();
  return filterSortLists(all, { status: $("list-status").value, rating: Number($("list-rating")?.value || 0),
                               favorites: !!$("list-favorites")?.checked, sort, dir, seed: listSeed() });
}
// The filters showing, as a URL query: ★ Saved keeps it, and the page opens on one (?status=…).
function listQuery() {
  const p = new URLSearchParams(), { sort, dir } = listOrder();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  if ($("list-status").value) p.set("status", $("list-status").value);
  if ($("list-rating")?.value) p.set("rating", $("list-rating").value);
  if ($("list-favorites")?.checked) p.set("favorites", "true");
  p.set("sort", sort);
  p.set("direction", dir || listNatural(sort));
  p.set("per_page", $("list-per-page").value);
  return p.toString();
}
function openQuery() {  // (a saved filter's link: it becomes the remembered filters, then leaves the URL)
  const p = new URLSearchParams(location.search);
  if (![...p.keys()].some((k) => ["q", "status", "rating", "favorites", "sort", "direction", "per_page"].includes(k))) return;
  const sort = LIST_SORTS[p.get("sort")] ? p.get("sort") : "updated", d = p.get("direction");
  savePrefs({ status: p.get("status") || "", rating: p.get("rating") || "", favorites: p.get("favorites") === "true",
              ...(p.get("per_page") ? { per: p.get("per_page") } : {}),
              sort, dir: d === "asc" || d === "desc" ? (d === listNatural(sort) ? null : d) : null });
  $("q").value = p.get("q") || "";
  if (sort === "random") reseed();
  history.replaceState(null, "", location.pathname);
}
const anyFilter = () => !!($("q").value.trim() || $("list-status").value || $("list-rating")?.value || $("list-favorites")?.checked);
function showListOrder() {
  const { sort, dir } = listOrder();
  const d = dir || listNatural(sort);
  $("list-sort").value = sort;
  $("list-direction").textContent = d === "asc" ? "↑" : "↓";
  $("list-direction").title = d === "asc" ? "Ascending" : "Descending";
  $("list-shuffle").hidden = sort !== "random";
}
function drawList() {
  const shown = shownLists(listed);
  const per = Number($("list-per-page").value) || 60, pages = Math.max(1, Math.ceil(shown.length / per));
  listPage = Math.min(Math.max(1, listPage), pages);
  $("series-grid").replaceChildren(...shown.slice((listPage - 1) * per, listPage * per).map(K.card));
  listPagers.render({ page: listPage, pages, count: shown.length, per_page: per });
  $("list-pager-top").hidden = !shown.length;
  $("list-pager-bottom").hidden = pages < 2;
  $("list-clear").hidden = !anyFilter();
  $("summary").textContent = listed.length ? (shown.length === listed.length ? plural(listed.length, K.one, K.many)
    : `${fmt(shown.length)} of ${plural(listed.length, K.one, K.many)}`) : "";
  $("list-empty").hidden = !!shown.length;
  if (!shown.length) $("list-empty").textContent = listed.length ? `No ${K.many} match these filters.`
    : $("q").value.trim() ? `No ${K.many} by that name.`
    : KIND === "series" ? "No series yet. Start one with + New series, or from a gallery's page (+ Series under its title)."
    : "No collections yet. Start one with + New collection, from a gallery's page (+ Collection), or from Galleries → ☑ Select.";
}
async function loadList() {
  let all;
  try {
    all = await api("/api/lists?" + new URLSearchParams({ kind: KIND, q: $("q").value.trim() }));
  } catch (e) { toast(e.message, true); return; }
  listed = all;
  drawList();
}

async function newList() {
  const name = el("input", { type: "text", placeholder: KIND === "series" ? "e.g. the story's title" : "e.g. Favourite artists, Summer reading" });
  const about = el("textarea", { rows: 3, placeholder: "What it's about (optional)" });
  const keep = el("input", { type: "checkbox" });
  const go = await askDialog(`New ${K.one}`, [
    el("label", { class: "series-field" }, "Name", name),
    el("label", { class: "series-field" }, "Description", about),
    KIND === "collection" ? el("label", { class: "inline" }, keep, " Keep them in my own order ",
      el("span", { class: "hint" }, "(off: sorted like the Galleries list)")) : null,
    el("p", { class: "muted small" }, KIND === "series" ? "Then add its parts, in order, with ✎ Edit, or from each gallery's page."
      : "Then add galleries with ✎ Edit, from a gallery's page, or many at once from Galleries → ☑ Select.")].filter(Boolean),
    [{ label: "Create", value: "make", class: "primary" }, { label: "Cancel", value: null }]);
  if (go !== "make") return;
  try {
    const s = await api("/api/lists", { method: "POST", body: { kind: KIND, name: name.value, description: about.value, ordered: keep.checked } });
    location.href = `${K.base}/${s.id}?edit=1`;
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- one series / collection
function readHref(c) { return `/read/${c.id}`; }

function render() {
  const s = series;
  document.title = `${s.name} · ${KIND === "series" ? "Series" : "Collection"} · Stash BooruTagger`;
  $("title").textContent = s.name;
  $("name").textContent = s.name;
  $("summary").textContent = KIND === "collection" ? (s.ordered ? "Collection · in your order" : "Collection") : "";
  $("cover").src = s.cover_image ? imageUrl(s.cover_image, "thumbnail") : "";
  $("cover").hidden = !s.cover_image;
  const facts = [[K.items, fmt(s.count)],
    ["Read", s.count ? `${fmt(s.read)} of ${fmt(s.count)}` + (s.finished ? ` (${fmt(s.finished)} finished)` : "") : "—"]];
  $("facts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
  if (KIND === "series") {
    $("series-rate").hidden = false;
    ratingControl($("rating"), { value: s.rating100, system: settings.rating_system,
      onChange: (v) => rate(v == null ? { clear_rating: true } : { rating100: v }) });
    autoRatingNote($("rating"), "series", s.id, s.rating100);
    $("favorite").checked = !!s.favorite;
  }
  $("details").textContent = s.description || "";
  $("details").hidden = !s.description;
  const c = s.continue, first = s.items?.[0];
  const go = ordered() ? c || first : null;
  $("continue").hidden = !go;
  $("cover-link").removeAttribute("href");
  if (go) {
    $("continue").href = readHref(go);
    $("continue").textContent = c ? `${c.started ? "Continue" : s.read ? "Next" : "Start"} · ${K.item(c.part)}` : `Read again · ${K.item(1)}`;
    $("continue").title = go.name;
    $("cover-link").href = readHref(go);
  } else if (s.cover_gallery) {
    $("cover-link").href = `/library/gallery/${s.cover_gallery}`;
  }
  $("parts-title").textContent = K.items;
  $("parts-count").textContent = s.count ? `(${fmt(s.count)})` : "";
  $("parts-empty").hidden = !!s.count;
  $("parts-empty").textContent = KIND === "series"
    ? "No parts yet: ✎ Edit adds galleries, or add one from its own page (+ Series under its title)."
    : "Nothing in it yet: ✎ Edit adds galleries, as do + Collection on a gallery's page and Galleries → ☑ Select.";
  $("sorting").hidden = ordered() || !s.count;
  if (ordered()) {
    $("pager-top").hidden = $("pager-bottom").hidden = true;
    $("parts").replaceChildren(...s.items.map((g) => galleryCard(g, { ratingSystem: settings.rating_system,
      meta: [K.item(g.part), plural(g.pages, "page", "pages")].join(" · ") })));
  } else {
    if (s.count) loadPage(1); else $("parts").replaceChildren();
  }
  $("top").hidden = false;
  $("parts-section").hidden = false;
}

// An unordered collection: its galleries a page at a time, in the Library's sorts.
const SORT_KEY = "collection-sort";
let pagers = null, pageToken = 0;
async function loadPage(n) {
  const token = ++pageToken;  // (only the newest request is shown, however they come back)
  const [sort, direction] = [$("sort").value, $("direction").dataset.dir || "desc"];
  localStorage.setItem(SORT_KEY, JSON.stringify({ sort, direction }));
  $("parts").classList.add("loading");  // (a sort's first use lists the whole library: a few seconds)
  let d;
  try {
    d = await api("/api/library/galleries?" + new URLSearchParams({ collection: series.id, sort, direction, page: n, per_page: 60,
                                                                     seed: sessionSeed() }));
  } catch (e) { if (token === pageToken) { $("parts").classList.remove("loading"); toast(e.message, true); } return; }
  if (token !== pageToken) return;
  $("parts").classList.remove("loading");
  $("parts").replaceChildren(...d.items.map((g) => galleryCard(g, { ratingSystem: settings.rating_system })));
  $("pager-top").hidden = false;
  $("pager-bottom").hidden = d.pages < 2;
  pagers.render(d);
}
function sessionSeed() {
  let s = sessionStorage.getItem("collection-seed");
  if (!s) sessionStorage.setItem("collection-seed", s = String(1 + Math.floor(Math.random() * 1e6)));
  return s;
}
function showDirection(dir) {
  $("direction").dataset.dir = dir;
  $("direction").textContent = dir === "asc" ? "↑" : "↓";
  $("direction").title = dir === "asc" ? "Ascending" : "Descending";
}

async function loadSeries() {
  try {
    series = await api(`/api/lists/${listId}?items=${KIND === "series" ? "true" : "false"}`);
    if (series.kind === "collection" && series.ordered) series = await api(`/api/lists/${listId}`);
  } catch (e) {
    $("error").textContent = e.message.includes("404") || /No such/.test(e.message) ? `This ${K.one} no longer exists.` : e.message;
    $("error").hidden = false;
    return;
  }
  if (series.kind !== KIND) {
    location.replace(series.kind === "series" ? `/library/series/${series.id}` : series.kind === "collection" ? `/library/collections/${series.id}` : K.base);
    return;
  }
  render();
}

// ✎ Edit: name, description, (a collection: in your order or not) and the galleries (drag or ↑↓
// to order them, × to take one out, Cover to show it, and a search to add more at the end). One
// Save writes it all.
async function startEdit() {
  if (!series.items) {  // (an unordered collection's page has only its size: fetch the galleries)
    try { series = await api(`/api/lists/${series.id}`); } catch (e) { toast(e.message, true); return; }
  }
  const s = series;
  let rows = s.items.map((g) => ({ id: g.id, name: g.name, cover: g.cover_id, pages: g.pages }));
  let cover = s.cover_id && rows.some((r) => r.id === s.cover_id) ? s.cover_id : null;
  const name = el("input", { type: "text", value: s.name });
  const about = el("textarea", { rows: 3 });
  about.value = s.description || "";
  const keep = el("input", { type: "checkbox", onchange: () => draw() });
  keep.checked = !!s.ordered;
  const inOrder = () => KIND === "series" || keep.checked;
  const list = el("ol", { class: "series-parts" });
  const addBox = el("div", { class: "entry-editor" });
  let dragged = null;
  const draw = () => {
    const sorted = inOrder();
    list.replaceChildren(...rows.map((r, i) => {
      const li = el("li", { class: "series-part", draggable: String(sorted),
        ondragstart: (e) => { dragged = r; li.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; },
        ondragend: () => { dragged = null; draw(); },
        ondragover: (e) => {
          e.preventDefault();
          if (!dragged || dragged === r) return;
          // (Takes the place of the row it's over: before it going up, after it going down.)
          const from = rows.indexOf(dragged), to = rows.indexOf(r);
          rows.splice(from, 1);
          rows.splice(to, 0, dragged);
          draw();
          list.children[rows.indexOf(dragged)]?.classList.add("dragging");
        } },
        ...[sorted ? el("span", { class: "grip", title: "Drag to move" }, "⋮⋮") : null,
        sorted ? el("span", { class: "muted small" }, K.item(i + 1)) : null,
        r.cover ? el("img", { src: imageUrl(r.cover, "thumbnail"), alt: "" }) : el("img", { alt: "" }),
        el("span", { class: "name", title: r.name }, r.name, r.new ? el("span", { class: "muted small" }, " (new)") : null),
        el("label", { class: "inline small", title: `Show this gallery's cover for the ${K.one}` },
          el("input", { type: "radio", name: "series-cover", checked: cover === r.id || (!cover && i === 0),
            onchange: () => { cover = r.id; } }), " Cover"),
        sorted ? el("button", { type: "button", title: "Move up", disabled: i === 0, onclick: () => { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↑") : null,
        sorted ? el("button", { type: "button", title: "Move down", disabled: i === rows.length - 1, onclick: () => { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↓") : null,
        el("button", { type: "button", title: `Take it out of the ${K.one} (it stays in Stash)`, onclick: () => {
          rows = rows.filter((x) => x !== r);
          if (cover === r.id) cover = null;
          draw();
        } }, "×")].filter(Boolean));
      return li;
    }));
    hint.textContent = KIND === "series" ? "(drag or ↑↓ to put them in order)" : sorted ? "(in your order: drag or ↑↓)" : "(sorted on the page with the Library's sorts)";
    makeAdder();
  };
  const hint = el("span", { class: "muted small" });
  const makeAdder = () => {
    const picker = entryEditor(addBox, { items: [], search: "/api/galleries/search", kind: "gallery", create: false,
      exclude: rows.map((r) => r.id), onChange: () => {
        for (const g of picker.get()) if (!rows.some((r) => r.id === g.id)) rows.push({ id: g.id, name: g.name, new: true });
        draw();
        addBox.querySelector("input")?.focus();
      } });
  };
  const save = el("button", { type: "button", class: "primary" }, "Save");
  const cancel = el("button", { type: "button" }, "Cancel");
  const stop = () => { $("edit-form").hidden = true; $("edit-form").replaceChildren(); $("view").hidden = false; $("parts-section").hidden = false; };
  cancel.onclick = () => { stop(); render(); };
  save.onclick = async () => {
    save.disabled = true;
    try {
      const fresh = rows.filter((r) => r.new).map((r) => r.id);
      if (fresh.length) {
        if (KIND === "series") {
          const moving = [];
          for (const id of fresh) {
            const at = await api(`/api/library/gallery/${id}/series`).catch(() => null);
            if (at && String(at.id) !== String(s.id)) moving.push(`${rows.find((r) => r.id === id).name} (now in ${at.name})`);
          }
          if (moving.length && !confirm(`A gallery is in one series at a time. Move these here?\n\n${moving.join("\n")}`)) { save.disabled = false; return; }
        }
        await api(`/api/lists/${s.id}/add?items=false`, { method: "POST", body: { gallery_ids: fresh } });
      }
      series = await api(`/api/lists/${s.id}/edit`, { method: "POST", body: {
        name: name.value, description: about.value, order: rows.map((r) => r.id),
        ...(KIND === "collection" ? { ordered: keep.checked } : {}),
        ...(cover && rows.some((r) => r.id === cover) ? { cover_id: cover } : { clear_cover: true }) } });
      stop();
      render();
      toast("Saved");
    } catch (e) { save.disabled = false; toast(e.message, true); }
  };
  $("edit-form").replaceChildren(...[
    el("label", { class: "series-field" }, "Name", name),
    el("label", { class: "series-field" }, "Description", about),
    KIND === "collection" ? el("label", { class: "inline" }, keep, " Keep them in my own order ",
      el("span", { class: "hint" }, "(off: sorted like the Galleries list, with its sorts)")) : null,
    el("div", { class: "series-field" }, el("span", {}, `${K.items} `, hint), list),
    el("label", { class: "series-field" }, "Add a gallery ", el("span", { class: "muted small" }, "(search by title or file name; it goes at the end)"), addBox),
    el("div", { class: "row" }, save, cancel)].filter(Boolean));
  draw();
  $("view").hidden = true;
  $("parts-section").hidden = true;
  $("edit-form").hidden = false;
  name.focus();
}

// A series' rating and ♥ (kept in the app); rating it yourself makes the rating yours (auto-rating
// leaves it alone from then on).
async function rate(body) {
  try {
    const got = await api(`/api/lists/${series.id}/rate`, { method: "POST", body });
    series.rating100 = got.rating100;
    series.favorite = got.favorite;
    autoRatingNote($("rating"), "series", series.id, series.rating100);
  } catch (e) {
    toast(e.message, true);
    render();
  }
}

async function deleteSeries() {
  if (!confirm(`Delete the ${K.one} “${series.name}”?\n\nIts ${plural(series.count, "gallery stays", "galleries stay")} in Stash and in the Library; only the ${K.one} goes.`)) return;
  try {
    await api(`/api/lists/${series.id}`, { method: "DELETE" });
    location.href = K.base;
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- wiring
async function init() {
  settings = await loadSettings().catch(() => ({}));
  for (const b of $("views").querySelectorAll("button[data-href]")) {
    if (b.dataset.href === K.base) { b.classList.add("on"); b.setAttribute("aria-pressed", "true"); continue; }
    b.onclick = () => { location.href = b.dataset.href; };
  }
  $("title").textContent = K.Many;
  document.title = `${K.Many} · Stash BooruTagger`;
  $("back").textContent = `← ${K.Many}`;
  $("back").href = K.base;
  $("new").textContent = `+ New ${K.one}`;
  $("q").placeholder = `Search ${K.many}…`;
  if (!listId) {
    $("list-view").hidden = false;
    $("new").hidden = false;
    $("new").onclick = newList;
    sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("series-grid"),
                 storageKey: "library-cover-size", fallback: 170 });
    $("q").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { listPage = 1; loadList(); }, 250); });
    if (KIND !== "series") document.querySelectorAll("#list-view [data-series]").forEach((e) => e.remove());  // (only a series is rated)
    else $("list-rating").replaceChildren(el("option", { value: "" }, "Any rating"),
      ...ratingFilterChoices(settings.rating_system).map(([v, label]) => el("option", { value: v }, label)));
    listPagers = pagerPair([$("list-pager-top"), $("list-pager-bottom")], (n) => { listPage = n; drawList(); scrollTo({ top: 0 }); });
    openQuery();
    $("saved-menu").onclick = () => savedMenu({ kind: KIND === "series" ? "series" : "collections", query: listQuery });
    const saved = listPrefs(), set = (id, v) => { if ($(id) && v != null && [...($(id).options || [])].some((o) => o.value === String(v))) $(id).value = String(v); };
    set("list-status", saved.status);
    set("list-rating", saved.rating);
    set("list-per-page", saved.per);
    if ($("list-favorites")) $("list-favorites").checked = !!saved.favorites && KIND === "series";
    const refilter = () => {
      savePrefs({ status: $("list-status").value, rating: $("list-rating")?.value || "", favorites: !!$("list-favorites")?.checked, per: $("list-per-page").value });
      listPage = 1;
      if (listed) drawList();
    };
    for (const id of ["list-status", "list-rating", "list-favorites", "list-per-page"]) if ($(id)) $(id).onchange = refilter;
    $("list-clear").onclick = () => {
      $("q").value = "";
      $("list-status").value = "";
      if ($("list-rating")) $("list-rating").value = "";
      if ($("list-favorites")) $("list-favorites").checked = false;
      savePrefs({ status: "", rating: "", favorites: false });
      listPage = 1;
      loadList();
    };
    $("list-shuffle").onclick = () => { reseed(); listPage = 1; drawList(); };
    if (KIND !== "series") $("list-sort-count").textContent = "Galleries";
    showListOrder();
    $("list-sort").onchange = () => {
      savePrefs({ sort: $("list-sort").value, dir: null });
      showListOrder();
      listPage = 1;
      if (listed) drawList();
    };
    $("list-direction").onclick = () => {
      const { sort, dir } = listOrder();
      savePrefs({ sort, dir: (dir || listNatural(sort)) === "asc" ? "desc" : "asc" });
      showListOrder();
      if (listed) drawList();
    };
    await loadList();
    return;
  }
  $("views").hidden = true;
  $("back").hidden = false;
  $("favorite").onchange = () => rate({ favorite: $("favorite").checked });
  sizeSlider({ slider: $("pzoom"), smaller: $("pzoom-out"), larger: $("pzoom-in"), grid: $("parts"),
               storageKey: "library-cover-size", fallback: 170 });
  if (KIND === "collection") {
    if (!settings.o_counter) $("sort").querySelector('option[value="o"]').remove(); // (O counter off)
    const saved = JSON.parse(localStorage.getItem(SORT_KEY) || "{}");
    if ([...$("sort").options].some((o) => o.value === saved.sort)) $("sort").value = saved.sort;
    showDirection(saved.direction === "asc" ? "asc" : "desc");
    $("sort").onchange = () => loadPage(1);
    $("direction").onclick = () => { showDirection($("direction").dataset.dir === "asc" ? "desc" : "asc"); loadPage(1); };
    pagers = pagerPair([$("pager-top"), $("pager-bottom")], (n) => { loadPage(n); $("parts-section").scrollIntoView(); });
  }
  $("edit").hidden = $("delete").hidden = false;
  $("edit").onclick = startEdit;
  $("delete").onclick = deleteSeries;
  await loadSeries();
  if (series && new URLSearchParams(location.search).get("edit")) {
    history.replaceState(null, "", location.pathname);
    startEdit();
  }
}
init();
