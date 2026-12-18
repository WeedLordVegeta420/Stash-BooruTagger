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
    ...fact("Tags", tagLinks(g.tags)));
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
  $("organized").checked = !!g.organized;
  $("favorite").checked = !!g.favorite;
  // Quoted, or Stash's search matches any of the path's words; and ending in a separator, so a
  // gallery whose path only starts the same ("…Clips 2" for "…Clips") isn't matched too. (A zip's
  // images have paths inside it: "…\book.zip\1.jpg".)
  const sep = g.path.includes("\\") ? "\\" : "/";
  $("tagging").href = `/tagging?${new URLSearchParams({ mode: "all", q: `"${g.path}${sep}"` })}`;
  $("stash").href = `${settings.stash_public_url || settings.stash_url}/galleries/${galleryId}`;
  const waiting = g.waiting_review || 0;
  $("review-line").hidden = !waiting;
  $("review-count").textContent = `${fmt(waiting)} of its images waiting`;
  $("review-link").href = `/tagging?${new URLSearchParams({ mode: "review", gallery: galleryId, gallery_name: g.name })}`;
  $("top").hidden = false;
}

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
      oBadge(pg.id), pageHeart(pg.id));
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

// "From its images": what the gallery tag rule would add, with an Add these button (Undo in the toast).
async function loadFromImages() {
  let p;
  try {
    p = await api(`/api/library/gallery/${galleryId}/image-tags`);
  } catch { return; }
  const box = $("from-images");
  box.hidden = !p.tagged; // nothing tagged yet: nothing to say
  if (!p.tagged) return;
  const share = (x) => `${Math.round(x.share * 100)}%`;
  const add = [...p.performers, ...p.tags];
  $("from-note").textContent = p.few
    ? `Too few of its images are tagged yet: ${fmt(p.tagged)} of ${fmt(p.images)} (needs ${fmt(p.needed)}).`
    : add.length ? `On at least ${p.rules.tag_pct}% of its ${fmt(p.tagged)} tagged images:`
    : "Its images' common tags are on it already.";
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

async function init() {
  // Back to the list it came from (its filters and page are in that page's URL).
  if (document.referrer.startsWith(location.origin + "/library?") || document.referrer === location.origin + "/library") {
    $("back").href = document.referrer;
  }
  [settings, g] = await Promise.all([loadSettings(), api(`/api/library/gallery/${galleryId}`)]);
  $("cover").src = g.cover_id ? imageUrl(g.cover_id, "thumbnail") : "";
  render();
  renderPages();
  loadFromImages();
  loadOCounts();
  loadFavImages();
  loadStudioTip();
  $("similar-section").hidden = false;
  similarRows($("similar"), { kind: "gallery", id: galleryId, limit: 12, ratingSystem: settings.rating_system });
  $("more").onclick = () => renderPages(true);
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
