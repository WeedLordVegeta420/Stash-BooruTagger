"use strict";
// The image viewer: one image (or clip) over the page, ← / → through a list, with its rating, ♥ and
// 💦 at hand, and links to its own page and to the galleries it's in (at its page there).
// openViewer({ items, index, settings, turn, changed }):
//   items: [{id, title, clip, rating100, favorite, o_counter?}] (the page of results);
//   turn(dir): when going past either end, resolves to {items, index} of the next or previous page, or null;
//   changed(item): after its rating, favorite or O count changed (to update the grid).
// Uses el, api, toast, fmt, imageUrl, ratingControl, HEART from library-common.js.

const FIT_KEY = "viewer-fit";

function openViewer({ items, index, settings, turn, changed }) {
  let list = items;
  let i = index;
  let busy = false;
  const places = new Map(); // image id -> its galleries, once asked
  const before = document.activeElement;

  const media = el("div", { class: "iv-media" });
  // How the image is sized (remembered): fit the height (the default), the width, the whole screen,
  // or its actual size. Whatever doesn't fit scrolls.
  const FITS = [["height", "Fit height", "H"], ["width", "Fit width", "W"], ["screen", "Fit screen", "S"], ["original", "Actual size", "A"]];
  let fit = FITS.some(([k]) => k === localStorage.getItem(FIT_KEY)) ? localStorage.getItem(FIT_KEY) : "height";
  // (a dropdown at the top, as in the reader)
  const fitBox = el("select", { class: "iv-fit", title: "Image size (keys H, W, S, A)", "aria-label": "Image size",
    onchange: (e) => { setFit(e.target.value); e.target.blur(); } },
    ...FITS.map(([k, label]) => el("option", { value: k }, label)));
  function setFit(k) {
    fit = k;
    localStorage.setItem(FIT_KEY, k);
    media.className = `iv-media fit-${k}`;
    fitBox.value = k;
    media.scrollTo(0, 0);
  }
  const counter = el("span", { class: "iv-count muted small" });
  const title = el("span", { class: "iv-title" });
  const pageLink = el("a", { class: "button iv-link", title: "This image's own page: its tags, the model's suggestions, its galleries" }, "Image page ↗");
  const simLink = el("a", { class: "button iv-link", title: "Images like this one (same characters, or similar content), in the Images view" }, "Similar");
  const where = el("span", { class: "iv-where small" });
  const close = el("button", { type: "button", class: "iv-close", title: "Close (Esc)", "aria-label": "Close" }, "×");
  const rating = el("span", { class: "lib-rating-box iv-rating" });
  const fav = el("button", { type: "button", class: "iv-fav" });
  const o = el("button", { type: "button", class: "iv-o", hidden: !settings.o_counter });
  const prev = el("button", { type: "button", class: "iv-nav iv-prev", title: "Previous (←)", "aria-label": "Previous image" }, "‹");
  const next = el("button", { type: "button", class: "iv-nav iv-next", title: "Next (→)", "aria-label": "Next image" }, "›");
  const box = el("div", { class: "iv", role: "dialog", "aria-modal": "true", "aria-label": "Image viewer", tabindex: "-1" },
    el("div", { class: "iv-top" }, counter, title, el("span", { class: "spacer" }), where, fitBox, simLink, pageLink, close),
    el("div", { class: "iv-stage" }, prev, media, next),
    el("div", { class: "iv-bottom" }, rating, fav, o));
  document.body.append(box);
  document.body.classList.add("iv-open");
  box.focus();

  const item = () => list[i];

  async function showPlaces(it) {
    if (!places.has(it.id)) {
      places.set(it.id, null);
      try {
        places.set(it.id, (await api(`/api/library/image/${it.id}`)).places);
      } catch { places.delete(it.id); return; }
    }
    if (item() !== it) return;
    const ps = places.get(it.id) || [];
    where.replaceChildren(...ps.slice(0, 2).map((p) => el("a", {
      href: p.page ? `/read/${p.id}?page=${p.page}` : `/library/gallery/${p.id}`,
      title: p.page ? `Read "${p.name}" from this page (${p.page} of ${p.pages})` : `Open "${p.name}"`,
    }, `📖 ${p.name}${p.page ? ` · p. ${p.page}` : ""}`)), ps.length > 2 ? el("span", { class: "muted" }, ` +${ps.length - 2}`) : "");
  }

  function showMarks() {
    const it = item();
    ratingControl(rating, { value: it.rating100, system: settings.rating_system, onChange: async (v) => {
      try {
        Object.assign(it, await api(`/api/library/image/${it.id}/rating`, { method: "POST", body: { rating100: v } }));
        changed?.(it);
      } catch (e) { toast(e.message, true); }
    } });
    fav.textContent = it.favorite ? HEART.on : HEART.off;
    fav.classList.toggle("on", !!it.favorite);
    fav.title = it.favorite ? "Favorite (click to unmark; its Favorite tag in Stash)" : "Mark as a favorite (its Favorite tag in Stash)";
    fav.setAttribute("aria-pressed", String(!!it.favorite));
    if (settings.o_counter) {
      o.textContent = `💦 ${fmt(it.o_counter || 0)}`;
      o.title = `Add an O in Stash (O counter: ${fmt(it.o_counter || 0)})`;
    }
  }

  function show() {
    const it = item();
    counter.textContent = `${i + 1} / ${list.length}`;
    title.textContent = it.title || "";
    title.title = it.title || "";
    pageLink.href = `/library/image/${it.id}`;
    simLink.href = `/library/images?${new URLSearchParams({ similar: it.id, by: "content" })}`;
    where.replaceChildren();
    media.scrollTo(0, 0);
    media.replaceChildren(it.clip
      ? el("video", { src: imageUrl(it.id), autoplay: true, loop: true, muted: true, playsinline: true, controls: true })
      : el("img", { src: imageUrl(it.id), alt: it.title || "", decoding: "async" }));
    // The neighbours load meanwhile, so turning is instant.
    for (const n of [list[i + 1], list[i - 1]]) if (n && !n.clip) new Image().src = imageUrl(n.id);
    showMarks();
    showPlaces(it);
  }

  async function go(step) {
    if (busy) return;
    const j = i + step;
    if (j >= 0 && j < list.length) { i = j; show(); return; }
    if (!turn) return;
    busy = true;
    try {
      const got = await turn(step > 0 ? 1 : -1);
      if (got && got.items.length) { list = got.items; i = got.index; show(); }
    } finally { busy = false; }
  }

  async function addO(up = true) {
    const it = item();
    try {
      Object.assign(it, await api(`/api/library/image/${it.id}/o`, { method: "POST", body: { up } }));
    } catch (e) { toast(e.message, true); return; }
    changed?.(it);
    if (item() === it) showMarks();
    if (up) toast(`💦 added (now ${fmt(it.o_counter)})`, false, { label: "Undo", run: () => addO(false) });
  }

  fav.onclick = async () => {
    const it = item();
    try {
      Object.assign(it, await api(`/api/library/image/${it.id}/favorite`, { method: "POST", body: { favorite: !it.favorite } }));
    } catch (e) { toast(e.message, true); return; }
    changed?.(it);
    if (item() === it) showMarks();
  };
  o.onclick = () => addO(true);
  prev.onclick = () => go(-1);
  next.onclick = () => go(1);

  function shut() {
    document.removeEventListener("keydown", keys, true);
    media.replaceChildren(); // (stops a clip)
    box.remove();
    document.body.classList.remove("iv-open");
    before?.focus?.();
  }
  close.onclick = shut;
  function keys(e) {
    if (e.target.matches?.("input, select, textarea")) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); shut(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); go(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); go(-1); }
    else if (!e.ctrlKey && !e.metaKey && !e.altKey) {
      const f = FITS.find(([, , keyName]) => keyName === e.key.toUpperCase());
      if (f) { e.preventDefault(); setFit(f[0]); }
    }
  }
  document.addEventListener("keydown", keys, true);
  // A click on the dark around the image closes it too.
  box.querySelector(".iv-stage").addEventListener("click", (e) => { if (e.target.classList.contains("iv-stage")) shut(); });

  setFit(fit);
  show();
  return { close: shut };
}
