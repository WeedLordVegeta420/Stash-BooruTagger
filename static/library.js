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
const filtered = () => !!($("q").value.trim() || $("status").value || $("pending").value || $("rating").value || $("favorites").checked ||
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
  if (state.similar || $("status").value || $("pending").value || $("series-cards")?.checked ||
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
  if (g.series_card) return seriesCard(g.series_card, { ratingSystem: state.settings.rating_system }); // (One card per series)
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
  for (const b of ["bulk-collection", "bulk-want", "bulk-edit"]) if ($(b)) $(b).disabled = !n;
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
}
async function queueSelected() {
  const ids = [...selection.ids];
  try {
    await api("/api/want/add", { method: "POST", body: { gallery_ids: ids, skip_existing: true } });
  } catch (e) { toast(e.message, true); return; }
  toast(`Added to Want to Read`);
  await load();
}

// ✎ Edit…: one dialog for every selected gallery (app/bulkedit.py). Tags and performers are added
// (search, or make a new one) or taken off (from those the galleries have, each with how many have
// it); studio, rating, favorite and organized are set, cleared or left alone. The summary says what
// will happen; Undo (in the toast) puts back what changed. The galleries stay selected.
const SHOWN_CHIPS = 40;
async function editSelected() {
  const ids = [...selection.ids];
  let sum;
  try { sum = await api("/api/library/galleries/bulk/summary", { method: "POST", body: { ids } }); }
  catch (e) { toast(e.message, true); return; }
  const n = sum.count, many = (k) => `${fmt(k)} ${k === 1 ? "gallery" : "galleries"}`;
  const d = el("dialog", { class: "ask-dialog bulk-edit" });
  const close = () => { d.close(); d.remove(); };
  const off = { tags: new Set(), performers: new Set() };
  const take = (kind) => {
    const all = sum[kind];
    if (!all.length) return el("span", { class: "muted small" }, `None of them has ${kind === "tags" ? "tags" : "performers"}.`);
    const box = el("span", { class: "chips" });
    const draw = (upto) => box.replaceChildren(...all.slice(0, upto).map((x) => {
      const c = el("button", { type: "button", class: "chip bulk-off" + (off[kind].has(x.id) ? " off" : ""),
        title: `On ${many(x.count)} of ${fmt(n)}: click to take it off them all (again to keep it)`,
        onclick: () => { off[kind].has(x.id) ? off[kind].delete(x.id) : off[kind].add(x.id); c.classList.toggle("off"); update(); } },
        x.name, el("span", { class: "muted small" }, ` ${fmt(x.count)}`));
      return c;
    }), ...(all.length > upto ? [el("button", { type: "button", class: "link", onclick: () => draw(all.length) }, `+ ${fmt(all.length - upto)} more`)] : []));
    draw(SHOWN_CHIPS);
    return box;
  };
  const tagBox = el("div", { class: "entry-editor" }), perfBox = el("div", { class: "entry-editor" }), studioBox = el("div", { class: "entry-editor" });
  const editors = {
    tags: entryEditor(tagBox, { search: "/api/tags/search", kind: "tag", onChange: () => update() }),
    performers: entryEditor(perfBox, { search: "/api/performers/search", kind: "performer", onChange: () => update() }),
    studio: entryEditor(studioBox, { search: "/api/studios/search", kind: "studio", single: true, onChange: () => update() }),
  };
  const choice = (name, options) => el("select", { name, onchange: () => update() },
    ...options.map(([v, label]) => el("option", { value: v }, label)));
  const studioPick = choice("studio", [["", "Leave as it is"], ["set", "Set to…"], ["clear", "Clear"]]);
  const ratingPick = choice("rating", [["", "Leave as it is"], ["set", "Set to…"], ["clear", "Clear"]]);
  const favPick = choice("favorite", [["", "Leave as it is"], ["on", "♥ Mark favorite"], ["off", "Unmark favorite"]]);
  const orgPick = choice("organized", [["", "Leave as it is"], ["on", "Organized"], ["off", "Not organized"]]);
  let rating = null;
  const ratingBox = el("span", { class: "lib-rating-box" });
  ratingControl(ratingBox, { value: null, system: state.settings.rating_system, onChange: (v) => { rating = v; update(); } });
  const studioNow = [...sum.studios.slice(0, 4).map((s) => `${s.name} (${fmt(s.count)})`),
    sum.studios.length > 4 ? `${fmt(sum.studios.length - 4)} more` : null, sum.no_studio ? `none (${fmt(sum.no_studio)})` : null].filter(Boolean).join(" · ");
  const note = el("p", { class: "bulk-summary small" });
  const apply = el("button", { type: "button", class: "primary" }, "Apply");
  const changes = () => {
    const c = {};
    const entries = (list) => list.map((x) => (x.new ? { name: x.name } : { id: x.id }));
    const at = editors.tags.get(), ap = editors.performers.get();
    if (at.length) c.add_tags = entries(at);
    if (ap.length) c.add_performers = entries(ap);
    if (off.tags.size) c.remove_tags = [...off.tags];
    if (off.performers.size) c.remove_performers = [...off.performers];
    if (studioPick.value === "set" && editors.studio.get().length) c.studio = entries(editors.studio.get())[0];
    if (studioPick.value === "clear") c.studio = null;
    if (ratingPick.value === "set" && rating != null) c.rating100 = rating;
    if (ratingPick.value === "clear") c.rating100 = null;
    if (favPick.value) c.favorite = favPick.value === "on";
    if (orgPick.value) c.organized = orgPick.value === "on";
    return c;
  };
  const names = (list) => list.map((x) => x.name + (x.new ? " (new)" : "")).join(", ");
  const update = () => {
    studioBox.hidden = studioPick.value !== "set";
    ratingBox.hidden = ratingPick.value !== "set";
    const c = changes(), lines = [];
    if (c.add_tags) lines.push(`Add tags: ${names(editors.tags.get())}`);
    if (c.remove_tags) lines.push(`Take off tags: ${sum.tags.filter((t) => off.tags.has(t.id)).map((t) => t.name).join(", ")}`);
    if (c.add_performers) lines.push(`Add performers: ${names(editors.performers.get())}`);
    if (c.remove_performers) lines.push(`Take off performers: ${sum.performers.filter((p) => off.performers.has(p.id)).map((p) => p.name).join(", ")}`);
    if ("studio" in c) lines.push(c.studio ? `Studio: ${names(editors.studio.get())}` : `Clear the studio (on ${many(n - sum.no_studio)})`);
    if ("rating100" in c) lines.push(c.rating100 == null ? `Clear the rating (on ${many(sum.rated)})` : `Rating: ${(c.rating100 / 10).toFixed(1)} / 10, as yours (auto-rating leaves it alone)`);
    if ("favorite" in c) lines.push(c.favorite ? "Mark ♥ favorite" : "Unmark favorite");
    if ("organized" in c) lines.push(c.organized ? "Mark organized" : "Mark not organized");
    note.replaceChildren(...(lines.length ? [el("b", {}, `On all ${many(n)}:`), el("ul", {}, lines.map((l) => el("li", {}, l)))]
      : [el("span", { class: "muted" }, "Nothing to change yet.")]));
    apply.disabled = !lines.length;
    apply.textContent = lines.length ? `Apply to ${many(n)}` : "Apply";
  };
  apply.onclick = async () => {
    apply.disabled = true;
    apply.textContent = "Saving…";
    let r;
    try { r = await api("/api/library/galleries/bulk/edit", { method: "POST", body: { ids, changes: changes() } }); }
    catch (e) { toast(e.message, true); update(); return; }
    close();
    const made = Object.values(r.made || {}).flat().length;
    toast(`Edited ${many(r.galleries)}` + (made ? ` (made ${fmt(made)} new in Stash)` : ""), false, { label: "Undo", run: async () => {
      try { await api("/api/library/galleries/bulk/undo", { method: "POST", body: { undo: r.undo } }); }
      catch (e) { toast(e.message, true); return; }
      toast(`Put back ${many(r.galleries)} as they were`);
      await load();
    } });
    await load();
  };
  const row = (label, ...body) => el("div", { class: "bulk-row" }, el("span", { class: "bulk-label muted" }, label), el("div", { class: "bulk-body" }, ...body));
  d.append(el("form", { method: "dialog", onsubmit: (e) => e.preventDefault() },
    el("h2", {}, `Edit ${many(n)}`),
    row("Add tags", tagBox),
    row("Take off tags", take("tags")),
    row("Add performers", perfBox),
    row("Take off performers", take("performers")),
    row("Studio", el("div", { class: "row" }, studioPick, el("span", { class: "muted small" }, studioNow ? `Now: ${studioNow}` : "")), studioBox),
    row("Rating", el("div", { class: "row" }, ratingPick, ratingBox, el("span", { class: "muted small" }, `${fmt(sum.rated)} rated now`))),
    row("Favorite", el("div", { class: "row" }, favPick, el("span", { class: "muted small" }, `${fmt(sum.favorites)} favorite now`))),
    row("Organized", el("div", { class: "row" }, orgPick, el("span", { class: "muted small" }, `${fmt(sum.organized)} organized now`))),
    note,
    el("div", { class: "row" }, apply, el("button", { type: "button", onclick: close }, "Cancel"))));
  d.addEventListener("cancel", () => d.remove());
  document.body.append(d);
  update();
  d.showModal();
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
  for (const id of ["status", "pending", "rating", "favorites", "per-page", "series-cards"]) if ($(id)) $(id).onchange = restart;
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
  if ($("bulk-edit")) $("bulk-edit").onclick = editSelected;
  // ★ Saved (a studio's, performer's or tag's page saves its galleries with that one as a filter).
  $("saved-menu").onclick = () => savedMenu({ kind: "galleries", query: () => {
    if (state.similar) return null;
    const p = toParams();
    if (FIXED) { p.set(FIXED, FIXED_ID); p.set(`${FIXED}_name`, ($("name")?.textContent || "").trim() || FIXED_ID); }
    return p.toString();
  } });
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
