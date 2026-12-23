"use strict";
// The reader: one or two pages at a time, left to right (Western) or right to left (manga), or
// webtoon: every page in one vertical strip, scrolled.
// Where you are, and each sitting, are saved in the app's database (see app/library.py).

const galleryId = decodeURIComponent(location.pathname.split("/").pop());
const SAVE_AFTER_MS = 2000;      // a page shown this long is where you are
const HEARTBEAT_MS = 60000;      // while reading a long page, the sitting's time still adds up
const ACTIVE_MS = 5 * 60000;     // no input for this long: away from the screen, no heartbeat
const HINT_MS = 4000;            // the opening hint stays this long, then fades
const EDGE_MS = 5000;            // "start/end of the gallery": turning again meanwhile goes back to it
const EDGE_ARM_MS = 600;         // …but not the same flick of the wheel or a held key

let g;                 // the gallery (from /api/library/gallery)
let pages = [];        // [{id, w, h, clip}] in reading order
let defaults = {};     // the Settings' reader choices
let own = {};          // this gallery's own choices (override defaults)
let views = [];        // what each turn shows: [[0], [1, 2], [3, 4], …]
let cur = 0;           // index into views
let saveTimer, lastActivity = Date.now();
const session = globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

const prefs = () => ({ ...defaults, ...own });
const webtoon = () => prefs().mode === "webtoon";
const rtl = () => prefs().direction === "rtl" && !webtoon(); // (a vertical strip has no left or right)

// ---------------------------------------------------------------- layout
// Two-page spreads pair up after the cover (when it's alone); a wide page (already a spread) and
// clips are always shown on their own.
function computeViews() {
  const p = prefs();
  const two = p.mode === "double";
  const alone = (i) => pages[i].clip || pages[i].w > pages[i].h;
  views = [];
  let i = 0;
  if (two && p.cover_alone && pages.length) { views.push([0]); i = 1; }
  while (i < pages.length) {
    if (!two || alone(i) || i + 1 >= pages.length || alone(i + 1)) { views.push([i]); i += 1; }
    else { views.push([i, i + 1]); i += 2; }
  }
}
const viewOf = (page) => Math.max(0, views.findIndex((v) => v.includes(page)));

function pageEl(i) {
  const p = pages[i];
  if (!p.clip) return el("img", { class: "page", src: imageUrl(p.id), alt: `Page ${i + 1}`, decoding: "async" });
  // Muted set on the element itself: the attribute, added after it's made, is ignored, and a clip
  // with sound isn't allowed to start on its own.
  const v = el("video", { class: "page", loop: true, playsinline: true });
  v.muted = clipMuted;
  v.volume = clipVolume;
  v.autoplay = true;
  v.src = imageUrl(p.id);
  return v;
}

function show(index, { save = true } = {}) {
  cur = Math.max(0, Math.min(views.length - 1, index));
  const stage = $("stage");
  if (webtoon()) {
    const page = stripPages()[cur];
    if (page && stage.scrollTop !== page.offsetTop) { stripScrolling = true; stage.scrollTop = page.offsetTop; }
  } else {
    const v = views[cur];
    const order = rtl() && v.length === 2 ? [v[1], v[0]] : v;
    stage.style.setProperty("--count", v.length);
    stage.replaceChildren(el("div", { class: "spread" }, ...order.map(pageEl)));
    stage.scrollTop = 0;
    stage.scrollLeft = rtl() ? stage.scrollWidth : 0;
    attachClip(stage.querySelector("video"));
  }
  arrived({ save });
}

// Showing (or, in webtoon, scrolling to) another page: the page number, slider and address follow.
function arrived({ save = true } = {}) {
  const v = views[cur];
  $("where").textContent = `${v.length === 2 ? `${v[0] + 1}–${v[1] + 1}` : v[0] + 1} / ${fmt(pages.length)}`;
  $("slider").value = v[0];
  const params = new URLSearchParams({ page: v[0] + 1 });
  if (incognito) params.set("incognito", "1"); // (a reload stays incognito)
  history.replaceState(null, "", `${location.pathname}?${params}`);
  if (webtoon()) attachClip(pages[cur].clip ? stripPages()[cur]?.querySelector("video") : null);
  if (edge) { // turned back into the gallery: the start/end notice goes, and the next try asks again
    edge = null;
    hideNext();
    clearTimeout(messageTimer);
    $("hint").hidden = true;
  }
  if (!webtoon()) preload();
  if (save) scheduleSave();
  marksSide = 0;
  showMarks();
}

// ---------------------------------------------------------------- the page's rating and O
// Saved in Stash. With two pages on screen, buttons with their numbers pick which one.
let settings = {};
const marks = new Map(); // image id -> {rating100, favorite, o_counter (left out when the O counter is off)}
let marksSide = 0;       // index into the view: 0 = the first page in reading order
let marksTimer;
const marksPage = () => { const v = views[cur]; return v[Math.min(marksSide, v.length - 1)]; };

function showMarks() { // after a short pause, so flicking through pages doesn't ask Stash for each
  clearTimeout(marksTimer);
  marksTimer = setTimeout(renderMarks, 200);
}

async function renderMarks() {
  const v = views[cur];
  const page = marksPage();
  const id = pages[page].id;
  $("marks-pick").hidden = v.length < 2;
  if (v.length === 2) {
    $("marks-pick").replaceChildren(...(rtl() ? [1, 0] : [0, 1]).map((i) => el("button", {
      type: "button", class: i === marksSide ? "on" : "", title: `Rate page ${v[i] + 1}`,
      onclick: () => { marksSide = i; renderMarks(); $("stage").focus(); },
    }, String(v[i] + 1))));
  }
  $("marks-label").textContent = v.length === 2 ? "Page" : `Page ${page + 1}`;
  let m = marks.get(id);
  if (!m) {
    try { m = await api(`/api/library/image/${id}/marks`); } catch { return; }
    marks.set(id, m);
    if (pages[marksPage()].id !== id) return; // turned the page meanwhile
  }
  ratingControl($("page-rating"), { value: m.rating100, system: settings.rating_system, onChange: async (r) => {
    $("stage").focus(); // (so Space and the arrows read the gallery, not the star)
    try {
      marks.set(id, await api(`/api/library/image/${id}/rating`, { method: "POST", body: { rating100: r } }));
    } catch (e) { toast(e.message, true); }
    renderMarks();
  } });
  const fav = $("fav-button");
  fav.textContent = m.favorite ? "♥" : "♡";
  fav.classList.toggle("on", !!m.favorite);
  fav.title = m.favorite ? `Page ${page + 1} is a favorite (click to unmark; its Favorite tag in Stash)` : `Mark page ${page + 1} as a favorite (its Favorite tag in Stash)`;
  fav.setAttribute("aria-label", fav.title);
  fav.setAttribute("aria-pressed", String(!!m.favorite));
  fav.onclick = () => { $("stage").focus(); toggleFavorite(false); };
  $("o-button").hidden = !("o_counter" in m);
  $("o-count").textContent = fmt(m.o_counter);
  $("o-button").title = `Add an O to page ${page + 1} in Stash (O counter: ${fmt(m.o_counter)})`;
  $("o-button").setAttribute("aria-label", $("o-button").title);
}

// The keys: L ♥ the page, O adds an O, + and − move its rating a step (a star, or 1.0 on the 0-10
// scale; below the first step clears it). They act on the page the controls show, and say what they
// did, as the controls may be hidden.
async function pageMarks() {
  const page = marksPage(), id = pages[page].id;
  let m = marks.get(id);
  if (!m) {
    try { m = await api(`/api/library/image/${id}/marks`); } catch (e) { toast(e.message, true); return null; }
    marks.set(id, m);
  }
  return { page, id, m };
}

async function toggleFavorite(say = true) {
  const at = await pageMarks();
  if (!at) return;
  let m;
  try { m = await api(`/api/library/image/${at.id}/favorite`, { method: "POST", body: { favorite: !at.m.favorite } }); }
  catch (e) { toast(e.message, true); return; }
  marks.set(at.id, m);
  renderMarks();
  if (say) toast(m.favorite ? `♥ Page ${at.page + 1} is a favorite` : `♡ Page ${at.page + 1} is no longer a favorite`);
}

const ratingStep = () => (settings.rating_system === "stars5" ? 20 : 10);
async function stepRating(dir) {
  const at = await pageMarks();
  if (!at) return;
  const step = ratingStep(), v = at.m.rating100;
  let r;
  if (dir > 0) r = Math.min(100, (v == null ? 0 : Math.floor(v / step) * step) + step);
  else if (v == null) return;
  else { r = Math.ceil(v / step) * step - step; if (r <= 0) r = null; }
  if (r === v) return;
  let m;
  try { m = await api(`/api/library/image/${at.id}/rating`, { method: "POST", body: { rating100: r } }); }
  catch (e) { toast(e.message, true); return; }
  marks.set(at.id, m);
  renderMarks();
  toast(`Page ${at.page + 1}: ${m.rating100 == null ? "not rated" : ratingText(m.rating100, settings.rating_system)}`);
}

async function changeO(id, up) {
  try {
    marks.set(id, await api(`/api/library/image/${id}/o`, { method: "POST", body: { up, gallery_id: galleryId } }));
  } catch (e) { toast(e.message, true); return null; }
  renderMarks();
  return marks.get(id);
}

async function addO() {
  $("stage").focus();
  const page = marksPage();
  const id = pages[page].id;
  const m = await changeO(id, true);
  if (m) toast(`💦 added to page ${page + 1} (now ${fmt(m.o_counter)})`, false, { label: "Undo", run: () => changeO(id, false) });
}

// ---------------------------------------------------------------- webtoon
// Every page in one strip, each taking its known size before it loads (so the place never jumps);
// pictures load as they come near, clips play only while on screen. The page in the top part of
// the screen is where you are.
let stripScrolling = false; // a scroll the reader made itself (no need to work out the page)
const stripPages = () => $("stage").querySelectorAll(".strip > .strip-page");

function renderStrip() {
  const stage = $("stage");
  const strip = el("div", { class: "strip" }, ...pages.map((p, i) => {
    const w = p.w || 800, h = p.h || 1200;
    const media = p.clip
      ? el("video", { class: "page", width: w, height: h, loop: true, playsinline: true, preload: "none", "data-src": imageUrl(p.id) })
      : el("img", { class: "page", src: imageUrl(p.id), width: w, height: h, loading: "lazy", decoding: "async", alt: `Page ${i + 1}` });
    if (p.clip) { media.muted = clipMuted; media.volume = clipVolume; }
    return el("div", { class: "strip-page", "data-i": i }, media);
  }));
  stage.replaceChildren(strip);
  // Clips near the screen are loaded (and let go of, with their connection, once far away);
  // only those on screen play.
  clipWatchers.forEach((w) => w.disconnect());
  const near = new IntersectionObserver((entries) => {
    for (const { target: v, isIntersecting } of entries) {
      if (isIntersecting && !v.src) v.src = v.dataset.src;
      else if (!isIntersecting && v.src) { v.pause(); v.removeAttribute("src"); v.load(); }
    }
  }, { root: stage, rootMargin: "50% 0px" });
  const onScreen = new IntersectionObserver((entries) => {
    for (const { target: v, intersectionRatio } of entries) {
      if (intersectionRatio < 0.02) { v.pause(); continue; } // (one just touching the edge isn't on screen)
      if (!v.src) v.src = v.dataset.src;
      v.muted = clipMuted;
      v.volume = clipVolume;
      v.play().catch(() => {});
    }
  }, { root: stage, threshold: [0, 0.02] });
  clipWatchers = [near, onScreen];
  for (const v of strip.querySelectorAll("video")) { near.observe(v); onScreen.observe(v); }
}
let clipWatchers = [];

// Which page is in the top part of the screen (the last page once the bottom is reached).
function stripPageAtTop() {
  const stage = $("stage");
  const items = stripPages();
  if (stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 2) return items.length - 1;
  const line = stage.scrollTop + stage.clientHeight * 0.25;
  let lo = 0, hi = items.length - 1;
  while (lo < hi) { // the last page starting above the line
    const mid = (lo + hi + 1) >> 1;
    if (items[mid].offsetTop <= line) lo = mid; else hi = mid - 1;
  }
  return lo;
}

function onStripScroll() {
  if (!webtoon()) return;
  if (stripScrolling) { stripScrolling = false; return; }
  const i = stripPageAtTop();
  if (i !== cur) { cur = i; arrived(); }
}

// Turning in a webtoon moves a screen down or up (a long page isn't skipped), and past the
// bottom or top gives the end/start notice as usual.
function stripNext() {
  const stage = $("stage");
  if (stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 2) { pastEdge("end"); return; }
  stage.scrollBy({ top: stage.clientHeight * 0.9 });
}
function stripPrev() {
  const stage = $("stage");
  if (stage.scrollTop <= 2) { pastEdge("start"); return; }
  stage.scrollBy({ top: -stage.clientHeight * 0.9 });
}

// ---------------------------------------------------------------- clips
// A clip (always shown alone) is driven from the footer's clip row: play/pause, position, sound.
// Sound stays as last set while reading (clips start muted).
let clip = null;
let clipMuted = true;
// The volume (0-1) is remembered between visits; sound itself starts off each time.
let clipVolume = Math.min(1, Math.max(0, parseFloat(localStorage.getItem("reader-volume") ?? "1"))) || 0;
const clock = (s) => (Number.isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}` : "0:00");

// The message box sits just above the footer, which is taller with a clip's row.
new ResizeObserver(([entry]) => document.body.style.setProperty("--foot-h", `${Math.round(entry.target.offsetHeight)}px`))
  .observe(document.querySelector(".reader-bottom"));

function attachClip(video) {
  clip = video || null;
  $("clip-bar").hidden = !clip;
  if (!clip) return;
  const seek = $("clip-seek");
  const showPlay = () => { $("clip-play").textContent = clip.paused ? "▶" : "⏸"; };
  const showSound = () => {
    const silent = clip.muted || clip.volume === 0;
    $("clip-mute").textContent = silent ? "🔇" : clip.volume < 0.5 ? "🔉" : "🔊";
    $("clip-volume").value = Math.round(clip.volume * 100);
    $("clip-volume").classList.toggle("muted-volume", clip.muted);
  };
  const showTime = () => {
    $("clip-time").textContent = clock(clip.currentTime);
    $("clip-length").textContent = clock(clip.duration);
    if (!seek.matches(":active")) seek.value = clip.duration ? Math.round((clip.currentTime / clip.duration) * 1000) : 0;
  };
  for (const ev of ["play", "pause"]) clip.addEventListener(ev, showPlay);
  for (const ev of ["timeupdate", "loadedmetadata", "durationchange"]) clip.addEventListener(ev, showTime);
  clip.addEventListener("volumechange", showSound);
  showPlay(); showSound(); showTime();
}
function clipPlay() { if (clip) clip.paused ? clip.play().catch(() => {}) : clip.pause(); }
function clipSound() {
  if (!clip) return;
  clip.muted = !clip.muted;
  if (!clip.muted && clip.volume === 0) setVolume(0.5); // sound on at no volume: something to hear
  clipMuted = clip.muted;
}
function setVolume(v) {
  clipVolume = Math.min(1, Math.max(0, v));
  localStorage.setItem("reader-volume", clipVolume);
  if (!clip) return;
  clip.volume = clipVolume;
  if (clipVolume > 0 && clip.muted) { clip.muted = false; clipMuted = false; } // moving it means "I want sound"
}

// The next two turns and the previous one, so turning is instant.
function preload() {
  for (const k of [cur + 1, cur + 2, cur - 1]) {
    for (const i of views[k] || []) if (!pages[i].clip) new Image().src = imageUrl(pages[i].id);
  }
}

function next() {
  if (webtoon()) { stripNext(); return; }
  if (cur >= views.length - 1) { pastEdge("end"); return; }
  show(cur + 1);
}
function prev() {
  if (webtoon()) { stripPrev(); return; }
  if (cur <= 0) { pastEdge("start"); return; }
  show(cur - 1);
}
// Screen sides follow the reading direction: in manga order the left side is forward.
const goLeft = () => (rtl() ? next() : prev());
const goRight = () => (rtl() ? prev() : next());

// Turning past the first or last page: say so first; turning that way again while it's shown goes
// back to the gallery's page. Once the message has gone, the next try says so again.
let edge = null; // {which, from, until}
function pastEdge(which) {
  const now = Date.now();
  if (edge?.which === which && now < edge.until) {
    if (now >= edge.from) leave();
    return;
  }
  edge = { which, from: now + EDGE_ARM_MS, until: now + EDGE_MS };
  flash(`${which === "end" ? "End" : "Start"} of the gallery · Turn the page again to go back to the gallery's page`, EDGE_MS);
  if (which === "end") {
    save(); // the last page was reached: finished
    showNext();
  }
}

// "Read next": galleries like this one, offered at the end (looked up the first time it's reached).
let nextLoaded = false;
// Its series (app/lists.py): the next part leads "Read next"; opening a part with an earlier one
// unfinished says so (once, on a part not started yet).
let seriesAt = null;
const seriesLoaded = api(`/api/library/gallery/${galleryId}/series`).then((s) => (seriesAt = s)).catch(() => null);

function drawNextInSeries() {
  const n = seriesAt?.next;
  $("next-series").hidden = !n;
  if (!n) return;
  $("next-series").replaceChildren(
    el("div", { class: "muted small" }, `Next in ${seriesAt.name}`),
    el("a", { class: "button primary", href: `/read/${n.id}`, title: n.name }, `Part ${seriesAt.part + 1} ›`),
    el("span", { class: "reader-next-series-name" }, n.name));
}

function showNext() {
  $("next-panel").hidden = false;
  seriesLoaded.then(drawNextInSeries);
  if (nextLoaded) return;
  nextLoaded = true;
  similarRows($("next-similar"), { kind: "gallery", id: galleryId, limit: 8, ratingSystem: settings.rating_system,
                                   link: (g) => `/read/${g.id}` });
}
const hideNext = () => { $("next-panel").hidden = true; };

function leave() {
  save(true);
  location.href = $("back").href;
}

// The message box above the footer (the opening hint, the start/end notice).
let messageTimer;
function flash(text, ms) {
  const box = $("hint");
  clearTimeout(messageTimer);
  box.textContent = text;
  box.classList.remove("fading");
  box.hidden = false;
  messageTimer = setTimeout(() => {
    box.classList.add("fading");
    messageTimer = setTimeout(() => { box.hidden = true; }, 600); // after the fade
  }, ms);
}

// ---------------------------------------------------------------- saving
// Incognito (?incognito=1): nothing is saved, neither the place, the reading time nor the
// reader choices (those still apply while reading).
const incognito = new URLSearchParams(location.search).get("incognito") === "1";
function body() {
  const v = views[cur];
  return { session, page: v[0], pages: pages.length, shown: v.length, finished: cur === views.length - 1 };
}
function save(final = false) {
  clearTimeout(saveTimer);
  if (!views.length || incognito) return;
  fetch(`/api/reading/${galleryId}/position`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body()), keepalive: final }).catch(() => {});
}
function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, SAVE_AFTER_MS);
}

// ---------------------------------------------------------------- choices
async function setChoice(key, value) {
  const page = views[cur]?.[0] ?? 0;
  own = { ...own, [key]: value };
  for (const k of Object.keys(own)) if (own[k] === defaults[k]) delete own[k]; // same as Settings: not its own
  applyChoices(page);
  try {
    if (!incognito) await api(`/api/reading/${galleryId}/prefs`, { method: "POST", body: { prefs: Object.keys(own).length ? own : null } });
  } catch (e) { toast(e.message, true); }
}

function applyChoices(page) {
  const p = prefs();
  for (const id of ["direction", "mode"]) {
    for (const b of $(id).querySelectorAll("button")) b.classList.toggle("on", b.dataset.value === p[id]);
  }
  $("cover-alone").checked = p.cover_alone;
  $("cover-alone-label").hidden = p.mode !== "double";
  for (const b of $("direction").querySelectorAll("button")) {
    b.disabled = p.mode === "webtoon";
    b.title = p.mode === "webtoon" ? "A webtoon reads top to bottom" : b.dataset.value === "rtl" ? "Manga: right to left" : "Western: left to right";
  }
  $("fit").value = p.fit;
  $("stage").className = `reader-stage fit-${p.fit}` + (p.mode === "webtoon" ? " webtoon" : "");
  $("slider").dir = p.direction === "rtl" ? "rtl" : "ltr";
  $("bottom-bar").classList.toggle("rtl", p.direction === "rtl"); // (the page slider's row)
  $("use-defaults").hidden = !Object.keys(own).length;
  computeViews();
  if (p.mode === "webtoon") renderStrip();
  else clipWatchers.forEach((w) => w.disconnect());
  show(viewOf(page), { save: false });
}

function wire() {
  for (const id of ["direction", "mode"]) {
    $(id).addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setChoice(id, b.dataset.value); });
  }
  $("cover-alone").onchange = () => setChoice("cover_alone", $("cover-alone").checked);
  $("fit").onchange = () => setChoice("fit", $("fit").value);
  $("use-defaults").onclick = async () => {
    const page = views[cur][0];
    own = {};
    applyChoices(page);
    if (!incognito) await api(`/api/reading/${galleryId}/prefs`, { method: "POST", body: { prefs: null } }).catch((e) => toast(e.message, true));
  };
  const toggleFull = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {});
  $("fullscreen").onclick = toggleFull;
  $("o-button").onclick = addO;
  $("clip-play").onclick = clipPlay;
  $("clip-mute").onclick = clipSound;
  $("clip-volume").addEventListener("input", () => setVolume($("clip-volume").value / 100));
  $("clip-seek").addEventListener("input", () => {
    if (clip?.duration) clip.currentTime = ($("clip-seek").value / 1000) * clip.duration;
  });

  // Clicking the left or right side turns the page that way (in manga order the left side is
  // forward); the middle shows or hides the header and footer, which stay as they are otherwise.
  // In a webtoon the sides scroll a screen up (left) or down (right).
  $("stage").addEventListener("scroll", onStripScroll, { passive: true });
  window.addEventListener("resize", () => { if (webtoon()) show(cur, { save: false }); }); // the strip reflowed: keep the page
  $("next-close").onclick = hideNext;
  $("stage").addEventListener("click", (e) => {
    const x = e.clientX / window.innerWidth;
    if (x < 0.35) goLeft();
    else if (x > 0.65) goRight();
    else document.body.classList.toggle("ui-hidden");
  });

  document.addEventListener("keydown", (e) => {
    lastActivity = Date.now();
    if (window.helpOpen?.()) return; // (help's own: Esc closes it rather than leaving the reader)
    if (e.target.matches("input, select, textarea") && e.target.id !== "slider") return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const stage = $("stage");
    const canScrollDown = stage.scrollTop + stage.clientHeight < stage.scrollHeight - 2;
    const canScrollUp = stage.scrollTop > 2;
    const key = e.key;
    if (key === "ArrowLeft") goLeft();
    else if (key === "ArrowRight") goRight();
    else if (key === "c" || key === "C" || (key === "Enter" && !e.target.closest("button, a, input"))) {
      document.body.classList.toggle("ui-hidden");
    } else if (key === " " && clip && !webtoon()) clipPlay(); // on a clip, Space plays or pauses it (in a webtoon it scrolls)
    else if ((key === "m" || key === "M") && clip) clipSound();
    else if ((key === " " && !e.shiftKey) || key === "PageDown") {
      if (canScrollDown) stage.scrollBy({ top: stage.clientHeight * 0.9 }); else next();
    } else if ((key === " " && e.shiftKey) || key === "PageUp") {
      if (canScrollUp) stage.scrollBy({ top: -stage.clientHeight * 0.9 }); else prev();
    } else if (key === "Home") show(0);
    else if (key === "End") show(views.length - 1);
    else if (key === "f" || key === "F") toggleFull();
    else if (key === "l" || key === "L") toggleFavorite();
    else if (key === "o" || key === "O") { if (settings.o_counter) addO(); }
    else if (key === "+" || key === "=") stepRating(1);
    else if (key === "-" || key === "_") stepRating(-1);
    else if (key === "Escape") {
      if (!$("next-panel").hidden) hideNext(); // (the "Read next" panel first)
      else if (!document.fullscreenElement) leave();
    }
    else return;
    e.preventDefault();
  });

  // The wheel turns pages when the page fits the screen; otherwise it scrolls, turning at the ends.
  let wheelAt = 0;
  $("stage").addEventListener("wheel", (e) => {
    lastActivity = Date.now();
    const stage = $("stage");
    const atBottom = stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 2;
    const atTop = stage.scrollTop <= 2;
    if ((webtoon() || prefs().fit !== "height") && !(e.deltaY > 0 ? atBottom : atTop)) return; // (a webtoon just scrolls)
    e.preventDefault();
    if (Date.now() - wheelAt < 350 || Math.abs(e.deltaY) < 4) return;
    wheelAt = Date.now();
    e.deltaY > 0 ? next() : prev();
  }, { passive: false });

  // Swipes: the page follows the finger, so in manga order swiping right goes forward.
  let touchX = null;
  $("stage").addEventListener("touchstart", (e) => { touchX = e.touches[0].clientX; }, { passive: true });
  $("stage").addEventListener("touchend", (e) => {
    if (touchX == null) return;
    const dx = e.changedTouches[0].clientX - touchX;
    touchX = null;
    lastActivity = Date.now();
    if (Math.abs(dx) > 60) (dx < 0 ? goRight : goLeft)();
  });

  // The slider jumps anywhere; hovering it shows that page.
  const slider = $("slider");
  const bubbleAt = (page, x) => {
    const b = $("bubble");
    b.hidden = false;
    $("bubble-img").src = imageUrl(pages[page].id, "thumbnail");
    $("bubble-n").textContent = `Page ${page + 1}`;
    const rect = slider.getBoundingClientRect();
    b.style.left = `${Math.min(Math.max(x - rect.left, 50), rect.width - 50)}px`;
  };
  slider.addEventListener("mousemove", (e) => {
    const rect = slider.getBoundingClientRect();
    let frac = (e.clientX - rect.left) / rect.width;
    if (rtl()) frac = 1 - frac;
    bubbleAt(Math.round(Math.min(1, Math.max(0, frac)) * (pages.length - 1)), e.clientX);
  });
  slider.addEventListener("mouseleave", () => { $("bubble").hidden = true; });
  slider.addEventListener("input", () => {
    const rect = slider.getBoundingClientRect();
    const frac = pages.length > 1 ? slider.value / (pages.length - 1) : 0;
    bubbleAt(parseInt(slider.value, 10), rect.left + (rtl() ? 1 - frac : frac) * rect.width);
  });
  slider.addEventListener("change", () => { $("bubble").hidden = true; show(viewOf(parseInt(slider.value, 10))); });

  // Any input means you're still there (for the reading time; see HEARTBEAT_MS).
  for (const ev of ["mousemove", "mousedown", "keydown", "touchstart"]) {
    document.addEventListener(ev, () => { lastActivity = Date.now(); }, { passive: true });
  }

  // Long pages still count as reading while you're there; leaving saves at once.
  setInterval(() => {
    if (document.visibilityState === "visible" && Date.now() - lastActivity < ACTIVE_MS) save();
  }, HEARTBEAT_MS);
  window.addEventListener("pagehide", () => save(true));
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") save(true); });
}

// On opening: which way this gallery reads, and how to show or hide the controls.
function showHint() {
  flash((incognito ? "Incognito: nothing is saved · " : "") + (webtoon()
    ? "Webtoon: scroll down to read (or click the sides) · Click the middle (or C) for the controls"
    : (rtl() ? "Reading right to left (manga)" : "Reading left to right") +
      " · Click the sides to turn pages, the middle (or C) for the controls"), HINT_MS);
}

async function init() {
  [g, settings] = await Promise.all([api(`/api/library/gallery/${galleryId}`), loadSettings()]);
  pages = g.page_list;
  defaults = g.defaults;
  own = g.prefs || {};
  document.title = `${g.name} · Reader`;
  $("name").textContent = g.name;
  $("name").title = g.full;
  $("back").href = `/library/gallery/${galleryId}`;
  $("incognito").hidden = !incognito;
  if (!pages.length) throw new Error("This gallery has no pages.");
  $("slider").max = pages.length - 1;
  $("last-label").textContent = fmt(pages.length);
  wire();
  const asked = parseInt(new URLSearchParams(location.search).get("page"), 10);
  const start = Number.isFinite(asked) ? asked - 1 : inProgress(g.progress) ? g.position : 0;
  applyChoices(Math.min(Math.max(start, 0), pages.length - 1));
  scheduleSave();
  showHint();
  $("stage").focus();
  seriesLoaded.then((s) => {
    if (s?.first_unread && !g.progress && !incognito) {
      toast(`Part ${s.first_unread.part} of ${s.name} isn't finished yet`, false,
            { label: `Read part ${s.first_unread.part}`, run: () => { location.href = `/read/${s.first_unread.id}`; } });
    }
  });
}

init().catch((e) => { $("error").textContent = e.message; $("error").hidden = false; });
