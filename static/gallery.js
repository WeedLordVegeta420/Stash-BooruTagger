"use strict";
// One gallery: its details, reading progress, rating and Organized (written to Stash), and its pages.

const galleryId = decodeURIComponent(location.pathname.split("/").pop());
const SHOW_STEP = 120; // page thumbnails shown at a time (some galleries have thousands)
const ZOOM_KEY = "gallery-thumb-size";  // the thumbnails' width (px), the same for every gallery
let g, settings, shown = 0;

const libLink = (param, item) => `/library?${new URLSearchParams({ [param]: item.id, [`${param}_name`]: item.name })}`;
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
  const links = (items, param) => items.map((it, i) => [i ? ", " : "", el("a", { href: libLink(param, it) }, it.name)]);
  $("facts").replaceChildren(
    // The studio and performers open their own pages; tags list the Library's galleries with that tag.
    ...fact("Studio", g.studio ? el("a", { href: `/library/studio/${g.studio.id}` }, g.studio.name) : null),
    ...fact("Performers", g.performers.map((p, i) => [i ? ", " : "", el("a", { href: `/library/performer/${p.id}` }, p.name)])),
    ...fact("Pages", fmt(g.pages)),
    ...fact("Date", g.date),
    ...fact("Reading", progressText(g.progress)),
    ...(oCounts ? fact(el("span", { title: "O count: all its pages together" }, "💦"), fmt(oCounts.total)) : []),
    ...fact("Tags", links(g.tags, "tag")));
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
  $("tagging").href = `/tagging?${new URLSearchParams({ mode: "all", q: g.path })}`;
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

function renderPages(more = false) {
  if (!more) { $("pages").replaceChildren(); shown = 0; }
  const list = g.page_list;
  const next = list.slice(shown, shown + SHOW_STEP);
  $("pages").append(...next.map((pg, i) => {
    const n = shown + i;
    return el("a", { class: "gal-page" + (inProgress(g.progress) && n === g.position ? " current" : ""),
                     href: readUrl(n), "data-id": pg.id, title: `Page ${n + 1}` + (pg.clip ? " (clip)" : "") },
      el("img", { src: imageUrl(pg.id, "thumbnail"), alt: "", loading: "lazy" }),
      el("span", { class: "gal-page-n" }, pg.clip ? `▶ ${n + 1}` : String(n + 1)),
      oBadge(pg.id));
  }));
  shown += next.length;
  $("more").hidden = shown >= list.length;
  $("more").textContent = `Show ${fmt(Math.min(SHOW_STEP, list.length - shown))} more (${fmt(list.length - shown)} left)`;
  $("page-count").textContent = fmt(list.length);
  $("pages-section").hidden = false;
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
