"use strict";
// An image's own page: the picture (or clip), its rating, ♥ and 💦, the galleries it's in (read from
// its page there), its details, and its tags, with the model's suggestions run when the page opens.
// Tag changes wait for Save, which works as the Tagging page's does (POST /api/images/save).

const imageId = decodeURIComponent(location.pathname.split("/").pop());
const state = {
  settings: null, image: null, preds: [], model: null,
  removed: new Set(),   // "tag:12" / "performer:5" on the image, to take off
  manual: new Map(),    // suggestion key -> ticked or not, where you changed it
  extra: [],            // tags added by hand: {kind: "tag", match_id, name, key}
  saving: false,
};
let typing;

const keyOf = (kind, id, name) => `${kind}:${id || name.toLowerCase()}`;
const stashLink = () => state.settings.stash_public_url || state.settings.stash_url;
const pct = (x) => `${Math.round(x * 100)}%`;

// ---------------------------------------------------------------- the picture and its marks
function renderMedia() {
  const img = state.image;
  $("media").replaceChildren(img.clip
    ? el("video", { src: imageUrl(img.id), autoplay: true, loop: true, muted: true, playsinline: true, controls: true })
    : el("a", { href: imageUrl(img.id), target: "_blank", rel: "noopener", title: "Open the full image in a new tab" },
      el("img", { src: imageUrl(img.id), alt: img.title || "" })));
}

function renderMarks() {
  const img = state.image;
  ratingControl($("rating"), { value: img.rating100, system: state.settings.rating_system, onChange: (v) => mark("rating", { rating100: v }) });
  const fav = $("fav");
  fav.textContent = img.favorite ? "♥" : "♡";
  fav.classList.toggle("on", !!img.favorite);
  fav.title = img.favorite ? "Favorite (click to unmark; its Favorite tag in Stash)" : "Mark as a favorite (its Favorite tag in Stash)";
  fav.setAttribute("aria-pressed", String(!!img.favorite));
  $("o").hidden = !("o_counter" in img);
  $("o").textContent = `💦 ${fmt(img.o_counter || 0)}`;
  $("o").title = `Add an O in Stash (O counter: ${fmt(img.o_counter || 0)})`;
}

// Rating, favorite and O are saved at once (not with Save), as everywhere in the Library.
async function mark(what, body) {
  try {
    const m = await api(`/api/library/image/${imageId}/${what}`, { method: "POST", body });
    Object.assign(state.image, { rating100: m.rating100, favorite: m.favorite, ...("o_counter" in m ? { o_counter: m.o_counter } : {}) });
    if (what === "favorite") await loadImage(); // (the Favorite tag is one of its tags: show it come or go)
  } catch (e) { toast(e.message, true); return null; }
  renderMarks();
  renderTags();
  return state.image;
}

function renderFacts() {
  const img = state.image;
  $("places").replaceChildren(...(img.places.length ? img.places.map((p) => el("div", { class: "ip-place" },
    el("a", { href: `/library/gallery/${p.id}`, title: "The gallery's page" }, p.name),
    el("span", { class: "muted small" }, p.page ? ` page ${fmt(p.page)} of ${fmt(p.pages)}` : ""),
    p.page ? el("a", { class: "button ip-read", href: `/read/${p.id}?page=${p.page}`, title: "Read the gallery from this page" }, "📖 Read from here") : ""))
    : [el("p", { class: "muted small" }, "Not in any gallery.")]));
  const facts = [
    ["Studio", img.studio ? el("a", { href: `/library/studio/${img.studio.id}` }, img.studio.name) : el("span", { class: "muted" }, "None")],
    ["Size", img.width ? `${fmt(img.width)} × ${fmt(img.height)}${img.size ? ` · ${(img.size / 1048576).toFixed(1)} MB` : ""}` : "–"],
    ["Date", img.date || el("span", { class: "muted" }, "None")],
    ["Added", img.created_at ? new Date(img.created_at).toLocaleDateString() : "–"],
    ["File", el("span", { class: "ip-path" }, img.path || "–")],
    ["Stash", el("a", { href: `${stashLink()}/images/${img.id}`, target: "_blank", rel: "noopener" }, "Open in Stash ↗")],
  ];
  $("facts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
}

// ---------------------------------------------------------------- tags
function threshFor(p) {
  if (p.own_threshold != null) return p.own_threshold; // set on the Accuracy page
  return p.category === "character" || p.category === "copyright"
    ? Math.max(state.settings.threshold, state.settings.character_threshold) : state.settings.threshold;
}

function onImage(kind, id) {
  return !!id && (kind === "performer" ? state.image.performers : state.image.tags).some((x) => x.id === id);
}

function isTicked(p) {
  if (p.on_image) return !state.removed.has(`${p.kind}:${p.match_id}`);
  if (state.manual.has(p.key)) return state.manual.get(p.key);
  return p.score >= threshFor(p);
}

// What Save will do: [{kind, category, name, match_id, ...}] to add, and "kind:id" keys to remove.
function plan() {
  const add = [];
  const seen = new Set();
  for (const p of state.preds) {
    if (p.on_image || !isTicked(p) || seen.has(p.key)) continue;
    seen.add(p.key);
    add.push({ kind: p.kind, category: p.category, name: p.display, match_id: p.match_id, alias: p.name,
               new_name: p.new_name, new_disambiguation: p.new_disambiguation });
  }
  for (const x of state.extra) {
    if (seen.has(x.key) || onImage(x.kind, x.match_id)) continue;
    seen.add(x.key);
    add.push(x);
  }
  const adding = new Set(add.filter((a) => a.match_id).map((a) => `${a.kind}:${a.match_id}`));
  return { add, removed: [...state.removed].filter((k) => !adding.has(k)) };
}

const dirty = () => { const p = plan(); return p.add.length + p.removed.length > 0; };
// Changes you made (not just the model's ticks): only these ask before leaving the page.
const touched = () => state.removed.size > 0 || state.manual.size > 0 || state.extra.length > 0;

function chip(kind, x) {
  const k = `${kind}:${x.id}`;
  const removed = state.removed.has(k);
  const href = kind === "performer" ? `/library/performer/${x.id}` : `/library/images?${new URLSearchParams({ tag: `${x.id}:${x.name}` })}`;
  return el("span", { class: "chip" + (kind === "performer" ? " perf" : "") + (removed ? " removed" : "") },
    el("a", { href, title: kind === "performer" ? "The performer's page" : "Images with this tag" }, x.name),
    el("button", { type: "button", title: removed ? "Keep it" : "Take it off (when you save)", "aria-label": removed ? `Keep ${x.name}` : `Remove ${x.name}`,
      onclick: () => { removed ? state.removed.delete(k) : state.removed.add(k); renderTags(); } }, removed ? "↺" : "×"));
}

// As on the Tagging page: what's on the image, then what saving adds (ticked suggestions and what you
// added by hand) in green, with new names (created when you save) marked as new.
function chipsFor(kind, p) {
  const chips = (kind === "performer" ? state.image.performers : state.image.tags).map((x) => chip(kind, x));
  for (const a of p.add.filter((a) => a.kind === kind)) {
    chips.push(el("span", { class: "chip added" + (kind === "performer" ? " perf" : "") + (a.match_id ? "" : " new"),
        title: a.match_id ? "Added when you save" : `A new ${kind}: created in Stash when you save` },
      a.name, el("button", { type: "button", title: "Don't add it", "aria-label": `Don't add ${a.name}`, onclick: () => unadd(a) }, "×")));
  }
  if (!chips.length) chips.push(el("span", { class: "muted small" }, kind === "performer" ? "No performers" : "No tags"));
  return chips;
}

function renderTags() {
  const p = plan();
  $("performers").replaceChildren(...chipsFor("performer", p));
  $("tags").replaceChildren(...chipsFor("tag", p));
  // (counts as on the Tagging page: those kept, + those added)
  const count = (kind) => {
    const on = kind === "performer" ? state.image.performers : state.image.tags;
    const kept = on.filter((x) => !p.removed.includes(`${kind}:${x.id}`)).length;
    const adds = p.add.filter((a) => a.kind === kind).length;
    return `(${fmt(kept)}${adds ? ` + ${fmt(adds)}` : ""})`;
  };
  $("perf-count").textContent = count("performer");
  $("tag-count").textContent = count("tag");
  renderSuggestions();
  showDirty();
}

function unadd(a) {
  const key = state.preds.find((p) => p.kind === a.kind && (a.match_id ? p.match_id === a.match_id : p.display === a.name))?.key;
  if (key) state.manual.set(key, false);
  state.extra = state.extra.filter((x) => !(x.kind === a.kind && x.name === a.name));
  renderTags();
}

function renderSuggestions() {
  // As on the Tagging page: those on the image, ticked or over the threshold up top; the rest
  // (unticked and under it) in the collapsible "Lower-confidence" list.
  const high = [], low = [];
  for (const p of state.preds) (p.on_image || isTicked(p) || p.score >= threshFor(p) ? high : low).push(p);
  $("suggestions").replaceChildren(...high.map(row));
  $("suggestions-low").replaceChildren(...low.map(row));
  $("more-count").textContent = fmt(low.length);
  $("more").hidden = !low.length;
}

function row(p) {
  const ticked = isTicked(p);
  const badges = [];
  if (p.kind === "performer") badges.push(el("span", { class: "tagkind performer" }, "performer"));
  else if (p.category === "rating") badges.push(el("span", { class: "tagkind rating" }, "rating"));
  else if (p.category === "copyright") badges.push(el("span", { class: "tagkind series" }, "series"));
  if (p.on_image) badges.push(el("span", { class: "tagkind on" }, "on image"));
  else if (!p.match_id) badges.push(el("span", { class: "tagkind new" }, "new"));
  return el("li", { class: ticked ? "" : "unchecked", title: [`Model tag: ${p.name}`, `Confidence: ${pct(p.score)}`,
      !p.match_id ? `Not in Stash yet: created as a new ${p.kind} when you save` : null].filter(Boolean).join("\n"),
    onclick: () => toggle(p) },
    el("input", { type: "checkbox", checked: ticked, tabindex: -1, "aria-label": p.display, onclick: (e) => e.preventDefault() }),
    el("span", { class: "name" }, p.display), el("span", { class: "row" }, badges),
    el("span", { class: "score" }, pct(p.score), el("span", { class: "bar", style: `width:${Math.round(p.score * 100)}%` })));
}

function toggle(p) {
  if (p.on_image) {
    const k = `${p.kind}:${p.match_id}`;
    state.removed.has(k) ? state.removed.delete(k) : state.removed.add(k);
  } else state.manual.set(p.key, !isTicked(p));
  renderTags();
}

// Adding by hand, as on the Tagging page: pick Tag or Performer, type a name (Stash's are offered as
// you type), then Add or Enter. A name Stash doesn't have is created when you save.
const searchUrl = (kind, q, limit = 15) =>
  `/api/${kind === "performer" ? "performers" : "tags"}/search?` + new URLSearchParams({ q, limit });

async function addManual() {
  const input = $("add-tag");
  const kind = $("add-kind").value;
  const name = input.value.trim();
  if (!name) return;
  let hit = null;
  try {
    const hits = await api(searchUrl(kind, name, 50));
    hit = hits.find((t) => t.name.toLowerCase() === name.toLowerCase()) || null;
  } catch { /* offline: treat as new */ }
  const key = keyOf(kind, hit?.id, hit ? hit.name : name);
  if (hit && state.removed.has(`${kind}:${hit.id}`)) state.removed.delete(`${kind}:${hit.id}`);
  else if (!(hit && onImage(kind, hit.id))) {
    state.manual.set(key, true); // (in case it's also a suggestion that was unticked)
    if (!state.extra.some((x) => x.key === key)) {
      state.extra.push({ kind, match_id: hit?.id || null, name: hit ? hit.name : name, new_name: name, key });
    }
  }
  input.value = "";
  renderTags();
}

function wireAdd() {
  const input = $("add-tag");
  const autocomplete = () => {
    clearTimeout(typing);
    const q = input.value.trim();
    if (q.length < 2) return;
    typing = setTimeout(async () => {
      const hits = await api(searchUrl($("add-kind").value, q)).catch(() => []);
      $("pick-options").replaceChildren(...hits.map((m) => el("option", { value: m.name })));
    }, 200);
  };
  input.addEventListener("input", autocomplete);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.ctrlKey) { e.preventDefault(); addManual(); } });
  $("add-btn").onclick = addManual;
  $("add-kind").onchange = () => { $("pick-options").replaceChildren(); autocomplete(); };
}

// ---------------------------------------------------------------- saving
function feedback(p) {
  const out = [];
  const removed = new Set(p.removed);
  const kindOf = (x) => (x.kind === "performer" ? "performer" : x.category === "copyright" ? "series" : "tag");
  for (const x of state.preds) {
    const thr = threshFor(x);
    let decision = null;
    if (x.on_image) decision = removed.has(`${x.kind}:${x.match_id}`) ? "removed" : null;
    else if (isTicked(x)) decision = x.score >= thr ? "accepted" : "added_low";
    else if (x.score >= thr) decision = "rejected";
    if (decision) out.push({ image_id: imageId, kind: kindOf(x), tag: x.name, score: x.score, decision });
  }
  const suggested = new Set(state.preds.map((x) => x.key));
  const prefix = (state.settings.tag_prefix || "").toLowerCase();
  for (const x of state.extra) {
    if (suggested.has(x.key)) continue;
    const n = prefix && x.name.toLowerCase().startsWith(prefix) ? x.name.slice(prefix.length) : x.name;
    out.push({ image_id: imageId, kind: x.kind === "performer" ? "performer" : "tag", tag: n.trim().toLowerCase().replace(/ /g, "_"), score: null, decision: "missed" });
  }
  return out;
}

async function save() {
  if (state.saving || !dirty()) return;
  const p = plan();
  const pick = (kind, known) => p.add.filter((a) => a.kind === kind && !!a.match_id === known);
  const removed = (kind) => p.removed.filter((k) => k.startsWith(kind + ":")).map((k) => k.slice(kind.length + 1));
  const body = {
    image_ids: [imageId],
    add_tag_ids: pick("tag", true).map((a) => a.match_id),
    new_tags: pick("tag", false).map((a) => a.name),
    series_tags: pick("tag", false).filter((a) => a.category === "copyright").map((a) => a.name),
    tag_sources: Object.fromEntries(pick("tag", false).filter((a) => a.alias).map((a) => [a.name, a.alias])),
    remove_tag_ids: removed("tag"),
    add_performer_ids: pick("performer", true).map((a) => a.match_id),
    new_performers: pick("performer", false).map((a) => ({ name: a.new_name || a.name, disambiguation: a.new_disambiguation || "", alias: a.alias || "" })),
    remove_performer_ids: removed("performer"),
    model: state.model,
    feedback: feedback(p),
  };
  state.saving = true;
  showDirty();
  $("save-msg").textContent = "Saving…";
  try {
    const res = await api("/api/images/save", { method: "POST", body });
    let msg = `Saved: ${fmt(res.images[0].tags.length)} tags, ${fmt(res.images[0].performers.length)} performers`;
    if (res.created.length) msg += `; created ${res.created.join(", ")}`;
    if (res.skipped.length) msg += `; skipped ${res.skipped.join(", ")} (Settings don't allow creating them)`;
    toast(msg, res.skipped.length > 0);
    state.removed.clear();
    state.manual.clear();
    state.extra = [];
    await loadImage();
    await predict();
  } catch (e) {
    toast("Save failed: " + e.message, true);
  } finally {
    state.saving = false;
    $("save-msg").textContent = "";
    showDirty();
  }
}

function revert() {
  state.removed.clear();
  state.manual.clear();
  state.extra = [];
  renderTags();
}

function showDirty() {
  const d = dirty();
  $("save").disabled = !d || state.saving;
  $("revert").disabled = !d || state.saving;
  document.title = `${touched() ? "• " : ""}${state.image?.title || "Image"} · Stash BooruTagger`;
}

// ---------------------------------------------------------------- loading
async function loadImage() {
  const img = await api(`/api/library/image/${imageId}`);
  state.image = img;
  $("title").textContent = img.title || `Image ${img.id}`;
  $("title").title = img.path || "";
  renderMarks();
  renderFacts();
  renderTags();
}

// The model runs when the page opens (saved predictions are reused when the file hasn't changed).
async function predict() {
  $("pred-status").textContent = "Running the model…";
  try {
    const r = await api(`/api/image/${imageId}/predict`, { method: "POST", body: { model: state.settings.model } });
    state.model = r.model;
    state.preds = r.predictions.map((p) => ({ ...p, key: keyOf(p.kind, p.match_id, p.display) })).sort((a, b) => b.score - a.score);
    // (what the model saw is the latest: keep the tags in step)
    Object.assign(state.image, { tags: r.image.tags, performers: r.image.performers });
    $("pred-status").textContent = fmt(state.preds.length);
    // The model and the thresholds that decide which suggestions start ticked (from Settings;
    // a tag with its own threshold, set on the Accuracy page, uses that instead).
    const s = state.settings;
    const chars = s.character_threshold > s.threshold ? `, characters and series ${pct(s.character_threshold)}` : "";
    const own = state.preds.filter((x) => x.own_threshold != null).length;
    $("pred-model").textContent = `Model ${r.model}${r.device ? ` on ${r.device.replace(/ \(.*\)$/, "")}` : ""} · threshold ${pct(s.threshold)}${chars}` +
      (own ? ` · ${fmt(own)} with their own threshold` : "");
    $("pred-model").title = "The default model and thresholds from Settings: suggestions scoring at least the threshold start ticked.";
  } catch (e) {
    $("pred-status").textContent = e.message;
  }
  renderTags();
}

async function init() {
  state.settings = await loadSettings();
  $("tagging-link").href = `/tagging?image=${encodeURIComponent(imageId)}`;
  // Back to the list it came from, when it did.
  if (document.referrer.includes("/library/images")) $("back").onclick = (e) => { e.preventDefault(); history.back(); };
  try {
    await loadImage();
  } catch (e) {
    $("title").textContent = "No such image";
    toast(e.message, true);
    return;
  }
  renderMedia();
  $("fav").onclick = () => mark("favorite", { favorite: !state.image.favorite });
  $("o").onclick = async () => {
    const img = await mark("o", { up: true });
    if (img) toast(`💦 added (now ${fmt(img.o_counter)})`, false, { label: "Undo", run: () => mark("o", { up: false }) });
  };
  $("save").onclick = save;
  $("revert").onclick = revert;
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save(); }
  });
  window.addEventListener("beforeunload", (e) => { if (touched()) { e.preventDefault(); e.returnValue = ""; } });
  wireAdd();
  const ran = predict();
  // (after the model has run: an image it hadn't seen before then finds others too)
  similarRows($("similar"), { kind: "image", id: imageId, limit: 12, wait: ran });
}

init().catch((e) => toast(e.message, true));
