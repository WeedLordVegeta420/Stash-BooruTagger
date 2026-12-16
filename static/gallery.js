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
    ...fact("Studio", g.studio ? el("a", { href: libLink("studio", g.studio) }, g.studio.name) : null),
    ...fact("Performers", links(g.performers, "performer")),
    ...fact("Pages", fmt(g.pages)),
    ...fact("Date", g.date),
    ...fact("Reading", progressText(g.progress)),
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

  $("rating").replaceChildren(el("option", { value: "" }, "None"),
    ...ratingChoices(settings.rating_system).map(([v, label]) => el("option", { value: v }, label)));
  // The choice nearest Stash's rating (set in Stash with another scale, it may fall between two).
  const values = [...$("rating").options].map((o) => o.value).filter(Boolean);
  $("rating").value = g.rating100 == null ? ""
    : values.reduce((best, v) => (Math.abs(v - g.rating100) < Math.abs(best - g.rating100) ? v : best), values[0]);
  $("organized").checked = !!g.organized;
  $("tagging").href = `/tagging?${new URLSearchParams({ mode: "all", q: g.path })}`;
  $("stash").href = `${settings.stash_public_url || settings.stash_url}/galleries/${galleryId}`;
  $("top").hidden = false;
}

function renderPages(more = false) {
  if (!more) { $("pages").replaceChildren(); shown = 0; }
  const list = g.page_list;
  const next = list.slice(shown, shown + SHOW_STEP);
  $("pages").append(...next.map((pg, i) => {
    const n = shown + i;
    return el("a", { class: "gal-page" + (inProgress(g.progress) && n === g.position ? " current" : ""),
                     href: readUrl(n), title: `Page ${n + 1}` + (pg.clip ? " (clip)" : "") },
      el("img", { src: imageUrl(pg.id, "thumbnail"), alt: "", loading: "lazy" }),
      el("span", { class: "gal-page-n" }, pg.clip ? `▶ ${n + 1}` : String(n + 1)));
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

async function init() {
  // Back to the list it came from (its filters and page are in that page's URL).
  if (document.referrer.startsWith(location.origin + "/library?") || document.referrer === location.origin + "/library") {
    $("back").href = document.referrer;
  }
  [settings, g] = await Promise.all([loadSettings(), api(`/api/library/gallery/${galleryId}`)]);
  $("cover").src = g.cover_id ? imageUrl(g.cover_id, "thumbnail") : "";
  render();
  renderPages();
  $("more").onclick = () => renderPages(true);
  $("rating").onchange = () => edit($("rating").value ? { rating100: parseInt($("rating").value, 10) } : { clear_rating: true });
  $("organized").onchange = () => edit({ organized: $("organized").checked });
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

  // Thumbnail size: the slider, or − and + a step at a time; remembered for every gallery.
  const zoom = $("zoom");
  const setZoom = (px) => {
    px = Math.min(+zoom.max, Math.max(+zoom.min, Math.round(px / 10) * 10));
    zoom.value = px;
    $("pages").style.setProperty("--thumb", `${px}px`);
    localStorage.setItem(ZOOM_KEY, px);
  };
  setZoom(parseInt(localStorage.getItem(ZOOM_KEY), 10) || 110);
  zoom.oninput = () => setZoom(+zoom.value);
  $("zoom-out").onclick = () => setZoom(+zoom.value - 30);
  $("zoom-in").onclick = () => setZoom(+zoom.value + 30);
}

init().catch((e) => { $("error").textContent = e.message; $("error").hidden = false; });
