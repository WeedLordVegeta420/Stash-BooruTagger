"use strict";
// One gallery: its details, reading progress, rating and Organized (written to Stash), and its pages.

const galleryId = decodeURIComponent(location.pathname.split("/").pop());
const SHOW_STEP = 120; // page thumbnails shown at a time (some galleries have thousands)
const ZOOM_KEY = "gallery-thumb-size";  // the thumbnails' width (px), the same for every gallery
let g, settings, shown = 0;

// Always with the page: without one the reader resumes where you are, which Start over and the
// first page's thumbnail must not do.
const readUrl = (page) => `/read/${galleryId}?page=${page + 1}`;

function render() {
  document.title = `${g.name} · Stash BooruTagger`;
  $("title").textContent = g.name;
  $("name").textContent = g.name;
  $("full").textContent = g.full !== g.name ? g.full : "";
  $("full").title = g.path;
  $("labels").replaceChildren(...[ // (replaceChildren would write a null out as "null")
    g.circle ? el("span", { class: "gal-label", title: "Circle / artist" }, g.circle) : null,
    g.series ? el("span", { class: "gal-label", title: "Series" }, g.series) : null].filter(Boolean));
  const fact = (term, ...value) => value.flat().some(Boolean) ? [el("dt", {}, term), el("dd", {}, ...value)] : [];
  const tagLinks = (items) => items.map((it, i) => [i ? ", " : "", el("a", { href: `/library/tag/${it.id}` }, it.name)]);
  $("facts").replaceChildren(
    // The studio, performers and tags open their own pages.
    ...fact("Studio", g.studio ? el("a", { href: `/library/studio/${g.studio.id}` }, g.studio.name) : studioTipLine()),
    ...fact("Performers", g.performers.map((p, i) => [i ? ", " : "", el("a", { href: `/library/performer/${p.id}` }, p.name)])),
    ...fact("Pages", fmt(g.pages)),
    ...fact("Date", g.date),
    ...fact("Reading", progressText(g.progress)),
    ...(oCounts ? fact(el("span", { title: "O count: all its pages together" }, "💦"), fmt(oCounts.total)) : []),
    ...fact("Tags", tagLinks(g.tags)),
    ...fact("Links", (g.urls || []).map((u, i) => [i ? " · " : "", el("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, linkLabel(u))])));
  $("details").hidden = !g.details;
  $("details").textContent = g.details || "";

  const p = g.progress;
  const resume = inProgress(p) && g.position > 0;
  $("read").textContent = resume ? `Continue · page ${fmt(g.position + 1)} of ${fmt(g.pages)}` : p?.finished ? "Read again" : "Read";
  $("read").href = readUrl(resume ? g.position : 0);
  $("cover-link").href = $("read").href;
  $("restart").hidden = !resume;
  $("restart").href = readUrl(0);
  // Incognito: the reader opens where you are but saves nothing (no place, no reading time).
  $("incognito").href = `${readUrl(resume ? g.position : 0)}&incognito=1`;
  $("mark-read").hidden = !!p?.finished && !p.rereading;
  $("unread").hidden = !p;

  ratingControl($("rating"), { value: g.rating100, system: settings.rating_system,
    onChange: (v) => edit(v == null ? { clear_rating: true } : { rating100: v }) });
  autoRatingNote($("rating"), "gallery", galleryId, g.rating100);
  $("organized").checked = !!g.organized;
  $("favorite").checked = !!g.favorite;
  // (By the gallery itself, not its folder: a zip or a gallery without a folder works too.)
  $("tagging").href = `/tagging?${new URLSearchParams({ mode: "all", gallery: g.id, gallery_name: g.title || `#${g.id}` })}`;
  $("stash").href = `${settings.stash_public_url || settings.stash_url}/galleries/${galleryId}`;
  const waiting = g.waiting_review || 0;
  $("review-line").hidden = !waiting;
  $("review-count").textContent = `${fmt(waiting)} of its images waiting`;
  $("review-link").href = `/tagging?${new URLSearchParams({ mode: "review", gallery: galleryId, gallery_name: g.name })}`;
  $("top").hidden = false;
}

// Its series: "▤ Series: Name · Part 3 of 7 · ‹ Part 2 · Part 4 ›" (app/lists.py).
let seriesInfo = null;
async function loadSeriesLine() {
  try { seriesInfo = await api(`/api/library/gallery/${galleryId}/series`); } catch { return; }
  const box = $("series-line");
  box.hidden = false;
  const s = seriesInfo;
  const add = el("button", { type: "button", class: "chip-add",
    title: s ? "Move it to another series, or change its part" : "Put it in a series (or make one)", onclick: async () => {
      const got = await addToList("series", [galleryId], { current: s && { id: s.id, name: s.name, part: s.part } });
      if (got) { toast(s && String(s.id) === String(got.id) ? "Part changed" : `In ${got.name} now`); loadSeriesLine(); }
    } }, "+ Series");
  if (!s) {
    box.replaceChildren(el("span", { class: "muted" }, "▤ Series:"), add);
    loadSeriesHint(box);
    return;
  }
  const near = (g, label) => g ? el("a", { href: `/library/gallery/${g.id}`, title: g.name }, label) : null;
  const out = el("button", { type: "button", class: "chip-x", title: `Take it out of ${s.name}`, "aria-label": `Take it out of ${s.name}`,
    onclick: async () => {
      try { await api(`/api/lists/${s.id}/remove?items=false`, { method: "POST", body: { gallery_ids: [galleryId] } }); }
      catch (e) { toast(e.message, true); return; }
      loadSeriesLine();
      toast(`Taken out of ${s.name}`, false, { label: "Undo", run: async () => {
        await api(`/api/lists/${s.id}/add?items=false`, { method: "POST", body: { gallery_ids: [galleryId], at: s.part - 1 } }).catch((e) => toast(e.message, true));
        loadSeriesLine();
      } });
    } }, "×");
  box.replaceChildren(...[
    el("span", { class: "muted" }, "▤ Series:"),
    el("span", { class: "chip" }, el("a", { href: `/library/series/${s.id}` }, s.name), out),
    el("span", { class: "muted" }, `Part ${fmt(s.part)} of ${fmt(s.parts)}`),
    near(s.prev, `‹ Part ${s.part - 1}`), near(s.next, `Part ${s.part + 1} ›`),
    s.first_unread ? el("a", { class: "muted", href: `/library/gallery/${s.first_unread.id}`,
      title: "An earlier part you haven't finished" }, `(Part ${s.first_unread.part} isn't finished)`) : null, add].filter(Boolean));
}

// In no series: say when its name looks like part of one (app/seriesfind.py), with a link to the
// suggestion to review and make it, or "Not a series".
async function loadSeriesHint(box) {
  const s = await api(`/api/library/gallery/${galleryId}/series-suggestion`).catch(() => null);
  if (!s || !box.isConnected || seriesInfo) return;
  const me = s.galleries.find((x) => x.id === galleryId);
  const others = s.galleries.length - 1;
  const where = s.series ? `of your series ${s.series.name}` : `of “${s.name}”`;
  const hint = el("span", { class: "series-hint small" },
    `Looks like ${me?.part == null ? "the first part" : me.part >= 999 ? "the last part" : `part ${+me.part.toFixed(1)}`} ${where} (with ${fmt(others)} ${others === 1 ? "other" : "others"}): `,
    el("a", { href: `/series-suggestions?q=${encodeURIComponent(s.series?.name || s.name)}` }, "Review…"), " · ",
    el("button", { type: "button", class: "link", title: "Don't suggest these as a series again", onclick: async () => {
      try { await api("/api/series-suggestions/dismiss", { method: "POST", body: { key: s.key } }); } catch (e) { toast(e.message, true); return; }
      hint.remove();
      toast("Won't suggest it again");
    } }, "Not a series"));
  box.querySelectorAll(".series-hint").forEach((h) => h.remove());
  box.append(hint);
}

// Its collections, as chips (× takes it out), and + Collection to add it to one (or a new one).
async function loadCollectionsLine() {
  let got;
  try { got = await api(`/api/library/gallery/${galleryId}/collections`); } catch { return; }
  const box = $("collections-line");
  const add = el("button", { type: "button", class: "chip-add", title: "Add it to a collection (or make one)", onclick: async () => {
    const c = await addToCollection([galleryId], "Add to a collection", got.map((x) => x.id));
    if (c) { toast(`Added to ${c.name}`); loadCollectionsLine(); }
  } }, "+ Collection");
  box.replaceChildren(el("span", { class: "muted" }, "▦ Collections:"),
    ...got.map((c) => el("span", { class: "chip" },
      el("a", { href: `/library/collections/${c.id}` }, c.name),
      el("button", { type: "button", class: "chip-x", title: `Take it out of ${c.name}`, "aria-label": `Take it out of ${c.name}`,
        onclick: async () => {
          try { await api(`/api/lists/${c.id}/remove?items=false`, { method: "POST", body: { gallery_ids: [galleryId] } }); }
          catch (e) { toast(e.message, true); return; }
          loadCollectionsLine();
          toast(`Taken out of ${c.name}`, false, { label: "Undo", run: async () => {
            await api(`/api/lists/${c.id}/add?items=false`, { method: "POST", body: { gallery_ids: [galleryId] } }).catch((e) => toast(e.message, true));
            loadCollectionsLine();
          } });
        } }, "×"))),
    add);
  box.hidden = false;
}

// A link shown by its site (and path, shortened): "example.com/works/123".
function linkLabel(u) {
  try {
    const x = new URL(u);
    const rest = (x.pathname + x.search).replace(/\/$/, "");
    return x.host.replace(/^www\./, "") + (rest.length > 30 ? rest.slice(0, 29) + "…" : rest);
  } catch { return u; }
}

// ---------------------------------------------------------------- the Edit form
// Everything is written to Stash in one Save (new tags, performers and studios are made then);
// Cancel drops it all. The cover is picked by clicking a page while the form is open.
let form = null; // while editing: {editors, cover, dirty}

function startEdit() {
  const editors = {};
  const box = $("edit-form");
  const field = (label, control, id) => [
    el("label", id ? { for: id } : { class: "gal-form-label" }, label), control];
  const title = el("input", { type: "text", id: "f-title", value: g.title,
    placeholder: g.title ? "" : `None (shown as “${g.name}”, from its file name)` });
  const date = el("input", { type: "text", id: "f-date", class: "gal-date", value: g.date || "", placeholder: "YYYY-MM-DD",
    pattern: "\\d{4}(-\\d{2}(-\\d{2})?)?", title: "YYYY-MM-DD (or just the year, or year and month)" });
  const details = el("textarea", { id: "f-details" });
  details.value = g.details || "";
  const box3 = (kind) => el("div", { class: "entry-editor", "data-kind": kind });
  const studioBox = box3("studio"), perfBox = box3("performer"), tagBox = box3("tag");
  const dirty = () => { form.dirty = true; };
  editors.studio = entryEditor(studioBox, { items: g.studio ? [g.studio] : [], search: "/api/studios/search", kind: "studio", single: true, onChange: dirty });
  editors.performers = entryEditor(perfBox, { items: g.performers, search: "/api/performers/search", kind: "performer", onChange: dirty });
  editors.tags = entryEditor(tagBox, { items: g.tags, search: "/api/tags/search", kind: "tag", onChange: dirty });
  const urls = el("div", { class: "gal-urls" });
  const urlRow = (value = "") => {
    const row = el("div", { class: "gal-url-row" },
      el("input", { type: "url", value, placeholder: "https://…", "aria-label": "Link" }),
      el("button", { type: "button", title: "Remove this link", "aria-label": "Remove this link",
                     onclick: () => { row.remove(); dirty(); } }, "×"));
    return row;
  };
  urls.append(...(g.urls || []).map((u) => urlRow(u)),
    el("button", { type: "button", class: "small", onclick: (e) => { e.target.before(urlRow()); e.target.previousSibling.querySelector("input").focus(); } },
      "+ Add a link"));
  const coverNote = el("span", { class: "muted small", id: "f-cover-note" });
  const coverReset = el("button", { type: "button", class: "small", title: "Let Stash pick the cover again (its first image, or one named cover)",
    onclick: () => { form.cover = ""; dirty(); showCoverPick(); } }, "Use Stash's own cover");
  const coverKeep = el("button", { type: "button", class: "small", hidden: true,
    onclick: () => { form.cover = undefined; showCoverPick(); } }, "Keep the current cover");
  const status = el("span", { class: "muted small", id: "f-status" });
  box.replaceChildren(
    ...field("Title", title, "f-title"),
    ...field("Date", date, "f-date"),
    ...field("Studio", studioBox),
    ...field("Performers", perfBox),
    ...field("Tags", tagBox),
    ...field("Links", urls),
    ...field("Details", details, "f-details"),
    ...field("Cover", el("div", { class: "gal-cover-pick" }, coverNote, coverReset, coverKeep)),
    el("div", { class: "gal-form-buttons" },
      el("button", { type: "submit", class: "primary", id: "f-save" }, "Save"),
      el("button", { type: "button", id: "f-cancel", onclick: () => stopEdit() }, "Cancel"),
      status));
  box.oninput = dirty;
  box.onsubmit = (e) => { e.preventDefault(); saveEdit(); };
  form = { editors, cover: undefined, dirty: false, coverKeep, coverNote };
  box.hidden = false;
  $("view").hidden = true;
  $("pages").classList.add("choosing-cover");
  showCoverPick();
  title.focus();
}

function stopEdit(force = false) {
  if (!force && form?.dirty && !confirm("Drop your changes to this gallery?")) return;
  form = null;
  $("edit-form").hidden = true;
  $("edit-form").replaceChildren();
  $("view").hidden = false;
  $("pages").classList.remove("choosing-cover");
  $("cover").src = g.cover_id ? imageUrl(g.cover_id, "thumbnail") : "";
  for (const a of $("pages").querySelectorAll(".gal-page")) {
    a.classList.remove("cover-pick");
    a.querySelector(".gal-page-cover")?.remove();
  }
}

// The page picked as the cover: marked in the Pages list, and shown as the cover for now.
function showCoverPick() {
  if (!form) return;
  const picked = form.cover === undefined ? g.cover_id : form.cover;
  for (const a of $("pages").querySelectorAll(".gal-page")) {
    const on = !!picked && a.dataset.id === picked;
    a.classList.toggle("cover-pick", on);
    a.querySelector(".gal-page-cover")?.remove();
    if (on) a.append(el("span", { class: "gal-page-cover" }, "Cover"));
  }
  const n = picked ? g.page_list.findIndex((p) => p.id === picked) : -1;
  form.coverNote.textContent = form.cover === "" ? "Stash will pick it when you save." :
    form.cover !== undefined ? `Page ${fmt(n + 1)}, when you save. Click another page to change it.` :
    `Click a page below to make it the cover${n >= 0 ? ` (now page ${fmt(n + 1)})` : ""}.`;
  form.coverKeep.hidden = form.cover === undefined;
  $("cover").src = picked ? imageUrl(picked, "thumbnail") : g.cover_id ? imageUrl(g.cover_id, "thumbnail") : "";
}

function pickCover(e) {
  if (!form) return;
  const page = e.target.closest(".gal-page");
  if (!page) return;
  e.preventDefault();
  form.cover = page.dataset.id === g.cover_id ? undefined : page.dataset.id;
  form.dirty = true;
  showCoverPick();
}

const entryKey = (x) => x.id || "new:" + x.name.toLowerCase();
const sameEntries = (a, b) => a.length === b.length && a.every((x, i) => entryKey(x) === entryKey(b[i]));

async function saveEdit() {
  const body = {};
  const title = $("f-title").value.trim(), date = $("f-date").value.trim(), details = $("f-details").value.trim();
  if (title !== (g.title || "")) body.title = title;
  if (date !== (g.date || "")) body.date = date;
  if (details !== (g.details || "").trim()) body.details = details;
  const urls = [...$("edit-form").querySelectorAll(".gal-url-row input")].map((i) => i.value.trim()).filter(Boolean);
  if (urls.join("\n") !== (g.urls || []).join("\n")) body.urls = urls;
  const strip = (x) => (x.id ? { id: x.id } : { name: x.name });
  const studio = form.editors.studio.get()[0] || null;
  if (entryKey(studio || { id: "" }) !== (g.studio?.id || "")) body.studio = studio && strip(studio);
  const performers = form.editors.performers.get(), tags = form.editors.tags.get();
  if (!sameEntries(performers, g.performers)) body.performers = performers.map(strip);
  if (!sameEntries(tags, g.tags)) body.tags = tags.map(strip);
  if (form.cover !== undefined) body.cover = form.cover;
  if (!Object.keys(body).length) {
    stopEdit(true);
    return;
  }
  $("f-save").disabled = true;
  $("f-status").textContent = "Saving in Stash…";
  let r;
  try {
    r = await api(`/api/library/gallery/${galleryId}/edit`, { method: "POST", body });
  } catch (e) {
    $("f-save").disabled = false;
    $("f-status").textContent = "";
    toast(e.message, true);
    return;
  }
  const made = Object.entries(r.made || {}).map(([k, xs]) =>
    `${xs.length === 1 ? `the ${k.slice(0, -1)}` : `${xs.length} ${k}`} ${xs.map((x) => `“${x.name}”`).join(", ")}`);
  delete r.made;
  const before = g.tags;
  g = r;
  offerNeverCopy("galleries", before, r.tags, loadFromImages);
  stopEdit(true);
  render();
  loadFromImages();
  loadStudioTip();
  toast("Saved in Stash" + (made.length ? ` (made ${made.join(" and ")})` : ""));
}

window.addEventListener("beforeunload", (e) => { if (form?.dirty) e.preventDefault(); });

// O counts (Settings → Library → O counter): the gallery's total, and a badge on each page with any.
let oCounts = null; // {total, images: {image id: count}}
function oBadge(id) {
  const n = oCounts?.images[id];
  return n ? el("span", { class: "gal-page-o", title: `O count: ${n}` }, `💦 ${fmt(n)}`) : null;
}

async function loadOCounts() {
  if (!settings.o_counter) return;
  try {
    oCounts = await api(`/api/library/gallery/${galleryId}/o`);
  } catch { return; }
  render();
  for (const a of $("pages").querySelectorAll(".gal-page")) {
    const badge = oBadge(a.dataset.id);
    if (badge) a.append(badge);
  }
}

// The ♥ on each page: the image's Favorite tag in Stash, toggled in one click.
let favImages = null; // Set of image ids, once loaded
function pageHeart(id) {
  const item = { kind: "image", id, favorite: !!favImages?.has(id) };
  const b = el("button", { type: "button", class: "lib-fav gal-page-fav",
    onclick: async (e) => {
      e.preventDefault(); e.stopPropagation();
      const next = !item.favorite;
      try {
        await api(`/api/library/image/${id}/favorite`, { method: "POST", body: { favorite: next } });
      } catch (err) { toast(err.message, true); return; }
      item.favorite = next;
      favImages?.[next ? "add" : "delete"](id);
      showFavorite(b, next);
      b.title = next ? "Favorite page (click to unmark)" : "Mark this page as a favorite";
    } });
  showFavorite(b, item.favorite);
  b.title = item.favorite ? "Favorite page (click to unmark)" : "Mark this page as a favorite";
  return b;
}

// Each page's rating, as a ribbon like other cards' (asked once the pages are shown).
let pageRatings = null;
async function loadPageRatings() {
  try {
    pageRatings = (await api(`/api/library/gallery/${galleryId}/page-ratings`)).ratings;
  } catch { return; }
  for (const a of $("pages").querySelectorAll(".gal-page")) {
    a.querySelector(".rating-banner")?.remove();
    const b = ratingBanner(pageRatings[a.dataset.id], settings.rating_system);
    if (b) a.querySelector(".gal-page-read").after(b);
  }
}

async function loadFavImages() {
  try {
    favImages = new Set((await api(`/api/library/gallery/${galleryId}/favorite-images`)).images);
  } catch { return; }
  for (const a of $("pages").querySelectorAll(".gal-page")) {
    a.querySelector(".gal-page-fav")?.replaceWith(pageHeart(a.dataset.id));
  }
}

function renderPages(more = false) {
  if (!more) { $("pages").replaceChildren(); shown = 0; }
  queueMicrotask(showCoverPick); // (newly shown pages, while picking a cover)
  const list = g.page_list;
  const next = list.slice(shown, shown + SHOW_STEP);
  $("pages").append(...next.map((pg, i) => {
    const n = shown + i;
    // A box rather than a link: the picture reads from this page, and ↗ (as on Images) opens the
    // image's own page.
    return el("div", { class: "gal-page" + (inProgress(g.progress) && n === g.position ? " current" : ""), "data-id": pg.id },
      el("a", { class: "gal-page-read", href: readUrl(n), title: `Read from page ${n + 1}` + (pg.clip ? " (clip)" : "") },
        el("img", { src: imageUrl(pg.id, "thumbnail"), alt: "", loading: "lazy" })),
      el("span", { class: "gal-page-n" }, pg.clip ? `▶ ${n + 1}` : String(n + 1)),
      el("a", { class: "img-open", href: `/library/image/${pg.id}`, title: "Open the image's page",
                "aria-label": `Open the page of page ${n + 1}` }, "↗"),
      ratingBanner(pageRatings?.[pg.id], settings.rating_system), oBadge(pg.id), pageHeart(pg.id));
  }));
  shown += next.length;
  $("more").hidden = shown >= list.length;
  $("more").textContent = `Show ${fmt(Math.min(SHOW_STEP, list.length - shown))} more (${fmt(list.length - shown)} left)`;
  $("page-count").textContent = fmt(list.length);
  $("pages-section").hidden = false;
}

// No studio: the one Gallery studios suggests (app/studios.py), to set here or turn down.
let studioTip = null;
async function loadStudioTip() {
  studioTip = null;
  if (!g.studio) {
    try { studioTip = (await api(`/api/library/gallery/${galleryId}/studio-suggestion`)).suggestion; } catch { /* just no tip */ }
  }
  render();
}

function studioTipLine() {
  const t = studioTip;
  if (!t) return null;
  const s = t.studio;
  const set = async () => {
    let r;
    try {
      r = await api("/api/gallery-studios/assign", { method: "POST", body: {
        gallery_ids: [galleryId], ...(s.new ? { new_name: s.name } : { studio_id: s.id }), images: true } });
      g = await api(`/api/library/gallery/${galleryId}`);
    } catch (e) { toast(e.message, true); return; }
    studioTip = null;
    render();
    toast(`${r.created ? `Made the studio “${s.name}” and set it` : `Set the studio “${s.name}”`}` +
      (r.images ? ` (and on ${fmt(r.images)} images)` : ""), false, { label: "Undo", run: async () => {
        try {
          await api("/api/gallery-studios/undo", { method: "POST", body: { log_id: r.log_id } });
          g = await api(`/api/library/gallery/${galleryId}`);
        } catch (e) { toast(e.message, true); return; }
        loadStudioTip();
      } });
  };
  const notThis = async () => {
    try {
      await api("/api/gallery-studios/dismiss", { method: "POST", body: { gallery_ids: [galleryId], studio_key: t.key } });
    } catch (e) { toast(e.message, true); return; }
    studioTip = null;
    render();
    toast(`Won't suggest “${s.name}” for this gallery again`);
  };
  return el("span", { class: "gal-studio-tip" },
    el("span", { class: "muted" }, "None · suggested: "),
    el("b", {}, s.name), s.new ? el("span", { class: "muted small" }, " (new studio)") : null,
    el("span", { class: "muted small" }, ` · ${t.evidence.join(" · ")}`),
    el("button", { type: "button", class: "small", onclick: set, title: s.new ? "Make this studio in Stash and give it to this gallery (and its images without a studio)"
      : "Give this gallery the studio (and its images without a studio)" }, "Set"),
    el("button", { type: "button", class: "small", onclick: notThis, title: "Don't suggest this studio for this gallery again" }, "Not this"));
}

async function edit(body) {
  try {
    g = await api(`/api/library/gallery/${galleryId}`, { method: "POST", body });
    render();
    toast("Saved in Stash");
  } catch (e) {
    toast(e.message, true);
    render();
  }
}

// ---- Tagging this gallery's images (a batch job on just them) ----------------------------------
// The line says how many of its images have no tags yet and offers Tag them… (a job with your usual
// rules: dry run, auto-apply + review, or auto-apply only). While its job runs, the line shows how
// far it is; once it's done, the review queue and "From its images" are looked at again.
const JOB_ACTIVE = new Set(["pending", "running", "paused"]);
let tagJob = null, tagCounts = null, tagTimer = null;
const TAG_MODES = [["auto_review", "Auto-apply + review", "write the confident tags, leave the rest for you to review"],
  ["auto_only", "Auto-apply only", "write every image's confident tags, queue nothing"],
  ["dry_run", "Dry run", "write nothing, show what would happen (on the Batch jobs page)"]];

async function loadTagJob() {
  try { tagJob = (await api(`/api/library/gallery/${galleryId}/tag-job`)).job; } catch { tagJob = null; }
  showTagLine();
  if (tagJob && JOB_ACTIVE.has(tagJob.status)) pollTagJob();
}

function pollTagJob() {
  clearTimeout(tagTimer);
  tagTimer = setTimeout(async () => {
    let j;
    try { j = await api(`/api/jobs/${tagJob.id}`); } catch { pollTagJob(); return; }
    const wasActive = JOB_ACTIVE.has(tagJob.status);
    tagJob = j;
    showTagLine();
    if (JOB_ACTIVE.has(j.status)) { pollTagJob(); return; }
    if (wasActive) {  // just finished: its tags are on the pages now
      try { g = await api(`/api/library/gallery/${galleryId}`); render(); } catch { /* keep what's shown */ }
      loadFromImages();
      if (j.status === "done") toast(j.mode === "dry_run" ? `Dry run done: job #${j.id}` : `Tagged: ${tagSummary(j)}`);
    }
  }, 2000);
}

function tagSummary(j) {
  const waiting = j.waiting || 0;
  return [j.mode === "dry_run" ? `${fmt(j.applied)} would get tags` : `${fmt(j.applied)} ${j.applied === 1 ? "image" : "images"} tagged`,
    waiting ? `${fmt(waiting)} waiting for review` : null].filter(Boolean).join(", ");
}

function showTagLine() {
  const line = $("tag-line"), j = tagJob;
  if (!tagCounts && !j) { line.hidden = true; return; }
  const jobLink = (text) => el("a", { href: `/batch?job=${j.id}` }, text);
  const bar = $("tag-progress");
  bar.hidden = true;
  if (j && JOB_ACTIVE.has(j.status)) {
    const target = j.target ?? j.total_estimate;
    $("tag-text").replaceChildren(jobLink(`Job #${j.id}`), j.mode === "dry_run" ? " (dry run): " : ": ",
      j.status === "pending" ? "waiting for its turn (another job runs first)"
        : j.status === "paused" ? `paused at ${fmt(j.processed)}${target != null ? ` of ${fmt(target)}` : ""} images`
        : `${fmt(j.processed)}${target != null ? ` of ${fmt(target)}` : ""} images${j.phase ? ` (${j.phase})` : ""}`);
    $("tag-actions").replaceChildren();
    if (j.status === "running" && target) {
      bar.hidden = false;
      bar.firstElementChild.style.width = `${Math.min(100, (j.processed / target) * 100)}%`;
    }
    line.hidden = false;
    return;
  }
  const untagged = tagCounts ? tagCounts.images - tagCounts.tagged : null;
  const parts = [];
  if (j && ["done", "cancelled", "failed"].includes(j.status)) {
    parts.push(jobLink(`Job #${j.id}`), j.mode === "dry_run" ? " (dry run)" : "", j.status === "done" ? `: ${tagSummary(j)}. ` : ` ${j.status}. `);
  }
  if (untagged != null) {
    parts.push(untagged > 0 ? `${fmt(untagged)} of its ${fmt(tagCounts.images)} images have no tags yet.`
      : tagCounts.images ? "Every image has tags." : "");
  }
  $("tag-text").replaceChildren(...parts);
  $("tag-actions").replaceChildren(el("button", { type: "button", class: "link", onclick: startTagJob },
    untagged > 0 ? "Tag them…" : "Tag again…"));
  line.hidden = !tagCounts?.images && !j;
}

async function startTagJob() {
  const untagged = tagCounts ? tagCounts.images - tagCounts.tagged : 0;
  const def = TAG_MODES.some(([v]) => v === settings.batch_mode) ? settings.batch_mode : "auto_review";
  const modes = el("fieldset", {}, el("legend", {}, "Mode"), ...TAG_MODES.map(([v, label, note]) =>
    el("label", { class: "inline" }, el("input", { type: "radio", name: "tag-mode", value: v, checked: v === def }),
      el("span", {}, `${label} `, el("span", { class: "muted" }, `· ${note}`)))));
  const which = el("fieldset", {}, el("legend", {}, "Images"),
    el("label", { class: "inline" }, el("input", { type: "radio", name: "tag-which", value: "untagged", checked: untagged > 0,
      disabled: untagged <= 0 }), el("span", {}, `Those with no tags yet${tagCounts ? ` (${fmt(untagged)})` : ""}`)),
    el("label", { class: "inline" }, el("input", { type: "radio", name: "tag-which", value: "all", checked: untagged <= 0 }),
      el("span", {}, `All its images${tagCounts ? ` (${fmt(tagCounts.images)}; tags already on them stay)` : ""}`)));
  const body = [el("p", { class: "muted small" }, "A batch job on just this gallery's images, with your usual rules and model ",
      el("a", { href: "/settings#batch" }, "(Settings)"), ". It runs after any job already running; this line shows how far it is."),
    modes, which];
  const go = await askDialog(`Tag the images of “${g.name}”`, body, [
    { label: "Start", value: "start", class: "primary" }, { label: "Cancel", value: null }]);
  if (go !== "start") return;
  const mode = modes.querySelector("input:checked").value, filter = which.querySelector("input:checked").value;
  try {
    tagJob = await api("/api/jobs", { method: "POST", body: { mode, filter_mode: filter, q: "", model: settings.model,
      rules: {}, max_images: null, gallery: galleryId, gallery_name: g.name } });
  } catch (e) { toast(e.message, true); return; }
  toast(`Started job #${tagJob.id}`);
  showTagLine();
  pollTagJob();
}

// "From its images": what the gallery tag rule would add, with an Add these button (Undo in the toast).
async function loadFromImages() {
  let p;
  try {
    p = await api(`/api/library/gallery/${galleryId}/image-tags`);
  } catch { return; }
  tagCounts = { images: p.images, tagged: p.tagged };
  showTagLine();
  const box = $("from-images");
  box.hidden = !p.tagged; // nothing tagged yet: nothing to say
  if (!p.tagged) return;
  const share = (x) => `${Math.round(x.share * 100)}%`;
  const add = [...p.performers, ...p.tags];
  // Tags and performers each have their own rule (Settings → Copying tags up).
  const pr = p.performer_rules || p.rules;
  $("from-note").textContent = p.few && (p.performers_few ?? true)
    ? `Too few of its images are tagged yet: ${fmt(p.tagged)} of ${fmt(p.images)} (needs ${fmt(Math.min(p.needed, p.performers_needed ?? p.needed))}).`
    : add.length ? `Tags on at least ${p.rules.tag_pct}% and performers on at least ${pr.tag_pct}% of its ${fmt(p.tagged)} tagged images:`
    : "Its images' common tags and performers are on it already.";
  $("from-chips").replaceChildren(...add.map((x) => el("span", {
    class: "chip added" + (x.performer ? " perf" : ""), title: `${x.performer ? "Performer · " : ""}on ${share(x)} of its tagged images`,
  }, `${x.name} ${share(x)}`)));
  $("from-chips").hidden = !add.length;
  $("from-add").hidden = !add.length;
  $("from-add").onclick = async () => {
    const body = { tag_ids: p.tags.map((t) => t.id), performer_ids: p.performers.map((x) => x.id) };
    try {
      g = await api(`/api/library/gallery/${galleryId}/image-tags`, { method: "POST", body });
    } catch (e) { toast(e.message, true); return; }
    render();
    loadFromImages();
    const what = [p.tags.length && `${p.tags.length} tag${p.tags.length === 1 ? "" : "s"}`,
      p.performers.length && `${p.performers.length} performer${p.performers.length === 1 ? "" : "s"}`].filter(Boolean).join(" and ");
    toast(`Added ${what}`, false, { label: "Undo", run: async () => {
      try {
        g = await api(`/api/library/gallery/${galleryId}/image-tags`, { method: "POST", body: { ...body, remove: true } });
      } catch (e) { toast(e.message, true); return; }
      render();
      loadFromImages();
    } });
  };
}

// Back goes to the library page it was opened from (its filters and page are in that page's URL),
// kept for this tab through a visit to the reader; otherwise to Galleries.
const BACK_FROM = [[/^\/library\/?$/, "Galleries"], [/^\/library\/dashboard\/?$/, "Dashboard"], [/^\/library\/images\/?$/, "Images"],
  [/^\/library\/studio\//, "Studio"], [/^\/library\/performer\//, "Performer"], [/^\/library\/tag\//, "Tag"],
  [/^\/library\/series\/\d/, "Series"], [/^\/library\/collections\/\d/, "Collection"], [/^\/library\/want\/?$/, "Want to Read"],
  [/^\/library\/gallery\//, "Gallery"], [/^\/library\/image\//, "Image"]];
function setBack() {
  const key = `gallery-back:${galleryId}`;
  let back = null;
  try {
    const from = new URL(document.referrer);
    const hit = from.origin === location.origin && from.pathname !== location.pathname && BACK_FROM.find(([re]) => re.test(from.pathname));
    if (hit) back = { href: from.pathname + from.search, label: hit[1] };
  } catch { /* (no referrer) */ }
  if (back) sessionStorage.setItem(key, JSON.stringify(back));
  else if (document.referrer.startsWith(location.origin + "/read/") || document.referrer === location.href) back = JSON.parse(sessionStorage.getItem(key) || "null");
  back ||= { href: "/library", label: "Galleries" };
  $("back").href = back.href;
  $("back").textContent = `← ${back.label}`;
  $("back").title = back.label === "Galleries" ? "Back to Galleries" : "Back to where you opened it from";
  // (Straight back when that's the page before: its scroll stays, and the page before it keeps its own Back.)
  $("back").onclick = (e) => {
    let prev = null;
    try { prev = new URL(document.referrer); } catch { /* none */ }
    if (prev && prev.origin === location.origin && prev.pathname + prev.search === back.href && history.length > 1) {
      e.preventDefault();
      history.back();
    }
  };
}

async function init() {
  setBack();
  [settings, g] = await Promise.all([loadSettings(), api(`/api/library/gallery/${galleryId}`)]);
  $("cover").src = g.cover_id ? imageUrl(g.cover_id, "thumbnail") : "";
  render();
  renderPages();
  loadFromImages();
  loadTagJob();
  loadOCounts();
  loadFavImages();
  loadPageRatings();
  loadStudioTip();
  loadSeriesLine();
  loadCollectionsLine();
  $("similar-section").hidden = false;
  similarRows($("similar"), { kind: "gallery", id: galleryId, limit: 12, ratingSystem: settings.rating_system });
  $("more").onclick = () => renderPages(true);
  $("edit").onclick = startEdit;
  const showWantHere = (on) => {
    $("want").textContent = on ? "🔖 In Want to Read" : "🔖 Want to read";
    $("want").classList.toggle("on", on);
    $("want").title = on ? "It's in your Want to Read queue (click to take it off)" : "Add it to your Want to Read queue";
  };
  showWantHere(!!g.want);
  $("want").onclick = () => toggleWant(g, showWantHere);
  $("pages").addEventListener("click", pickCover);
  $("organized").onchange = () => edit({ organized: $("organized").checked });
  $("favorite").onchange = () => edit({ favorite: $("favorite").checked });
  const mark = (what) => async () => {
    try {
      await api(`/api/reading/${galleryId}/${what}`, { method: "POST" });
      g = await api(`/api/library/gallery/${galleryId}`);
      render();
      renderPages();
    } catch (e) { toast(e.message, true); }
  };
  $("mark-read").onclick = mark("read");
  $("unread").onclick = mark("unread");

  // Thumbnail size, the same for every gallery.
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("pages"),
               storageKey: ZOOM_KEY, fallback: 110 });
}

init().catch((e) => { $("error").textContent = e.message; $("error").hidden = false; });
