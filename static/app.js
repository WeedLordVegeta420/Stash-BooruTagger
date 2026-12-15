"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  settings: null,
  list: { page: 1, perPage: 30, count: 0, images: [] },
  done: new Set(),        // image ids saved this session
  index: -1,              // position of the open image in list.images
  cur: null,              // { image, predictions, model }
  manual: new Map(),      // item key -> bool (user overrides of the suggestion ticks)
  removed: new Set(),     // "tag:<id>" / "performer:<id>" already on the image, to remove
  extra: [],              // manually added items (see pendingChanges)
  threshold: 0.35,
  loadToken: 0,
};

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((body && body.detail) || body || `HTTP ${r.status}`);
  return body;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : 3000);
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) e.append(c);
  return e;
}

// Identifies a suggestion / pending item: "tag:12", "performer:7", "tag:new:long hair".
const itemKey = (kind, id, name) => `${kind}:${id || "new:" + name.toLowerCase()}`;
const predKey = (p) => itemKey(p.kind, p.match_id, p.display);

// ---------------------------------------------------------------- status/settings
async function checkStatus() {
  const s = $("status");
  try {
    const st = await api("/api/status");
    s.textContent = st.ok ? `Stash ${st.version}` : "Not connected";
    s.className = "status " + (st.ok ? "ok" : "err");
    s.title = st.ok ? st.url : st.error;
    return st.ok;
  } catch (e) {
    s.textContent = "Server error";
    s.className = "status err";
    s.title = e.message;
    return false;
  }
}

async function loadSettings() {
  state.settings = await api("/api/settings");
  state.threshold = state.settings.threshold;
  $("threshold").value = state.threshold;
  $("threshold-val").textContent = state.threshold.toFixed(2);
  $("model").value = state.settings.model;
  // The "without marker tag" filter only exists when a marker tag is set.
  const opt = $("mode-unmarked");
  const marker = state.settings.marker_tag;
  opt.hidden = opt.disabled = !marker;
  opt.textContent = marker ? `Without the "${marker}" tag` : "Without the marker tag";
  if (!marker && $("mode").value === "unmarked") $("mode").value = "untagged";
}

async function loadModels() {
  const models = await api("/api/models");
  for (const sel of [$("model"), document.querySelector("#settings-form [name=model]")]) {
    sel.replaceChildren(...models.map((m) => el("option", { value: m.key }, m.label)));
  }
}

function openSettings() {
  const f = $("settings-form");
  const s = state.settings;
  for (const input of f.elements) {
    if (!input.name || !(input.name in s)) continue;
    if (input.type === "checkbox") input.checked = !!s[input.name];
    else if (input.name === "blacklist") input.value = s.blacklist.join(", ");
    else input.value = s[input.name];
  }
  f.stash_api_key.value = "";
  f.stash_api_key.placeholder = s.has_api_key ? "•••••• (saved — leave blank to keep)" : "(Settings → Security in Stash)";
  f.clear_api_key.checked = false;
  $("settings-msg").textContent = "";
  $("settings").showModal();
}

async function saveSettings() {
  const f = $("settings-form");
  const data = {};
  for (const input of f.elements) {
    if (!input.name) continue;
    data[input.name] = input.type === "checkbox" ? input.checked : input.value;
  }
  $("settings-msg").textContent = "Saving…";
  try {
    await api("/api/settings", { method: "POST", body: data });
    await loadSettings();
    $("settings").close();
    const ok = await checkStatus();
    if (ok) {
      state.list.page = 1;
      await loadList();
    } else toast("Saved, but Stash is not reachable: " + $("status").title, true);
  } catch (e) {
    $("settings-msg").textContent = e.message;
  }
}

// ---------------------------------------------------------------- image list
function listParams() {
  return new URLSearchParams({
    page: state.list.page,
    per_page: state.list.perPage,
    mode: $("mode").value,
    q: $("search").value.trim(),
    sort: $("sort").value,
    direction: $("direction").value,
  });
}

async function loadList(selectFirst = false) {
  const grid = $("grid");
  grid.replaceChildren(el("div", { class: "muted" }, el("span", { class: "spinner" }), " Loading…"));
  try {
    const res = await api("/api/images?" + listParams());
    state.list.count = res.count;
    state.list.images = res.images;
  } catch (e) {
    grid.replaceChildren(el("div", { class: "muted" }, e.message));
    state.list.images = [];
    return;
  }
  renderList();
  if (selectFirst) {
    const i = state.list.images.findIndex((img) => !state.done.has(img.id));
    if (i >= 0) openImage(i);
    else if (state.list.page * state.list.perPage < state.list.count) {
      state.list.page++;
      await loadList(true);
    } else toast("No more images in this list 🎉");
  }
}

function renderList() {
  const { page, perPage, count, images } = state.list;
  const pages = Math.max(1, Math.ceil(count / perPage));
  $("count").textContent = `${count} image${count === 1 ? "" : "s"}`;
  $("page-label").textContent = `${page} / ${pages}`;
  $("prev-page").disabled = page <= 1;
  $("next-page").disabled = page >= pages;
  const curId = state.cur?.image.id;
  $("grid").replaceChildren(
    ...images.map((img, i) =>
      el("div", {
          class: "thumb" + (img.id === curId ? " active" : "") + (state.done.has(img.id) ? " done" : ""),
          title: img.title, onclick: () => openImage(i),
        },
        el("img", { src: `/api/image/${img.id}/file?kind=thumbnail`, loading: "lazy", alt: "" }),
        img.tags.length ? el("span", { class: "badge" }, img.tags.length) : null)
    )
  );
  if (!images.length) $("grid").append(el("div", { class: "muted" }, "No images match."));
}

// ---------------------------------------------------------------- editor
async function openImage(i) {
  const img = state.list.images[i];
  if (!img) return;
  state.index = i;
  const token = ++state.loadToken;
  state.cur = { image: img, predictions: [], model: null };
  state.manual.clear();
  state.removed.clear();
  state.extra = [];
  $("empty").hidden = true;
  $("editor").hidden = false;
  showPreview(img);
  $("img-title").textContent = img.title || `Image ${img.id}`;
  $("img-info").textContent = [img.width && `${img.width}×${img.height}`, img.is_clip && "clip: tags are suggested from its thumbnail"].filter(Boolean).join(" · ");
  $("img-link").href = `${state.settings.stash_url}/images/${img.id}`;
  $("organized").checked = img.organized || state.settings.mark_organized;
  $("save-summary").textContent = "";
  renderList();
  renderTags();
  await runPrediction(token, false);
  prefetch(i + 1);
}

// Clips (mp4/webm) play as a looping video; the model still tags their thumbnail.
function showPreview(img) {
  const pic = $("preview"), vid = $("preview-video");
  const src = `/api/image/${img.id}/file?kind=image`;
  if (img.is_clip) {
    pic.hidden = true;
    pic.removeAttribute("src");
    vid.hidden = false;
    vid.poster = `/api/image/${img.id}/file?kind=thumbnail`;
    vid.src = src;
  } else {
    vid.pause();
    vid.removeAttribute("src");
    vid.removeAttribute("poster");
    vid.load(); // stop downloading the previous clip
    vid.hidden = true;
    pic.hidden = false;
    pic.src = src;
  }
}

async function runPrediction(token, refresh) {
  const img = state.cur.image;
  $("pred-status").replaceChildren(el("span", { class: "spinner" }), " Running model (first run downloads it)…");
  $("save").disabled = true;
  try {
    const res = await api(`/api/image/${img.id}/predict`, { method: "POST", body: { model: $("model").value, refresh } });
    if (token !== state.loadToken) return;
    state.cur = { image: res.image, predictions: res.predictions, model: res.model };
    Object.assign(state.list.images[state.index] || {}, { tags: res.image.tags, performers: res.image.performers });
    $("pred-status").textContent = `${res.predictions.length} candidates`;
  } catch (e) {
    if (token !== state.loadToken) return;
    $("pred-status").textContent = "";
    toast(e.message, true);
  } finally {
    if (token === state.loadToken) $("save").disabled = false;
  }
  renderTags();
}

function prefetch(i) {
  const img = state.list.images[i];
  if (img) api(`/api/image/${img.id}/predict`, { method: "POST", body: { model: $("model").value } }).catch(() => {});
}

function threshFor(p) {
  return p.category === "character" ? Math.max(state.threshold, state.settings.character_threshold) : state.threshold;
}

function isChecked(p) {
  if (p.on_image) return !state.removed.has(`${p.kind}:${p.match_id}`);
  const k = predKey(p);
  if (state.manual.has(k)) return state.manual.get(k);
  return p.score >= threshFor(p);
}

function toggle(p) {
  if (p.on_image) {
    const k = `${p.kind}:${p.match_id}`;
    state.removed.has(k) ? state.removed.delete(k) : state.removed.add(k);
  } else {
    state.manual.set(predKey(p), !isChecked(p));
  }
  renderTags();
}

function suggestionRow(p) {
  const checked = isChecked(p);
  const kinds = [];
  if (p.kind === "performer") kinds.push(el("span", { class: "tagkind performer", title: "Character → Stash performer" }, "performer"));
  else if (p.category === "rating") kinds.push(el("span", { class: "tagkind rating" }, "rating"));
  if (p.on_image) kinds.push(el("span", { class: "tagkind on" }, "on image"));
  else if (!p.match_id) kinds.push(el("span", { class: "tagkind new", title: "Not in Stash yet" }, "new"));
  return el("li", { class: checked ? "" : "unchecked", onclick: () => toggle(p), title: `${p.display}  (model: ${p.name})` },
    el("input", { type: "checkbox", checked, tabindex: -1, onclick: (e) => e.preventDefault() }),
    el("span", { class: "name" }, p.display),
    el("span", { class: "row" }, kinds),
    el("span", { class: "score" }, (p.score * 100).toFixed(0) + "%",
      el("span", { class: "bar", style: `width:${Math.round(p.score * 100)}%` })));
}

// What will be added on save: [{ kind, name, match_id, new_name, new_disambiguation, alias, key }]
function pendingChanges() {
  const img = state.cur.image;
  const seen = new Set([...img.tags.map((t) => `tag:${t.id}`), ...img.performers.map((p) => `performer:${p.id}`)]);
  const add = [];
  const push = (item) => {
    if (seen.has(item.key)) return;
    seen.add(item.key);
    add.push(item);
  };
  for (const p of state.cur.predictions) {
    if (p.on_image || !isChecked(p)) continue;
    push({ kind: p.kind, name: p.display, match_id: p.match_id, new_name: p.new_name,
           new_disambiguation: p.new_disambiguation, alias: p.name, key: predKey(p) });
  }
  for (const x of state.extra) push(x);
  return {
    add,
    keepTags: img.tags.filter((t) => !state.removed.has(`tag:${t.id}`)),
    keepPerfs: img.performers.filter((p) => !state.removed.has(`performer:${p.id}`)),
  };
}

function chipsFor(kind, existing, add) {
  const chips = existing.map((t) => {
    const k = `${kind}:${t.id}`;
    const removed = state.removed.has(k);
    return el("span", { class: "chip" + (kind === "performer" ? " perf" : "") + (removed ? " removed" : "") }, t.name,
      el("button", {
        type: "button", title: removed ? "Keep" : "Remove",
        onclick: () => { removed ? state.removed.delete(k) : state.removed.add(k); renderTags(); },
      }, removed ? "↺" : "×"));
  });
  for (const a of add.filter((a) => a.kind === kind)) {
    chips.push(el("span", {
        class: "chip added" + (a.match_id ? "" : " new"),
        title: a.match_id ? "Will be added" : `Will be created in Stash as a new ${kind}`,
      }, a.name,
      el("button", { type: "button", title: "Don't add", onclick: () => unAdd(a) }, "×")));
  }
  if (!chips.length) chips.push(el("span", { class: "muted small" }, kind === "performer" ? "No performers" : "No tags"));
  return chips;
}

function renderTags() {
  if (!state.cur) return;
  const img = state.cur.image;
  const { add, keepTags, keepPerfs } = pendingChanges();
  const nAdd = (kind) => add.filter((a) => a.kind === kind).length;

  $("current-perfs").replaceChildren(...chipsFor("performer", img.performers, add));
  $("current").replaceChildren(...chipsFor("tag", img.tags, add));
  $("perf-count").textContent = `(${keepPerfs.length}${nAdd("performer") ? ` + ${nAdd("performer")}` : ""})`;
  $("current-count").textContent = `(${keepTags.length}${nAdd("tag") ? ` + ${nAdd("tag")}` : ""})`;

  const high = [], low = [];
  for (const p of state.cur.predictions) {
    (p.on_image || isChecked(p) || p.score >= state.threshold ? high : low).push(suggestionRow(p));
  }
  $("suggestions").replaceChildren(...high);
  $("suggestions-low").replaceChildren(...low);
  $("more-count").textContent = low.length;
  $("more").hidden = !low.length;
}

function unAdd(a) {
  const before = state.extra.length;
  state.extra = state.extra.filter((x) => x.key !== a.key);
  if (state.extra.length === before) state.manual.set(a.key, false);
  renderTags();
}

const searchUrl = (kind, q, limit = 15) =>
  `/api/${kind === "performer" ? "performers" : "tags"}/search?` + new URLSearchParams({ q, limit });

async function addManual() {
  const input = $("add-tag");
  const kind = $("add-kind").value;
  const name = input.value.trim();
  if (!name || !state.cur) return;
  let hit = null;
  try {
    const hits = await api(searchUrl(kind, name, 50));
    hit = hits.find((t) => t.name.toLowerCase() === name.toLowerCase()) || null;
  } catch { /* offline: treat as new */ }
  const existing = kind === "performer" ? state.cur.image.performers : state.cur.image.tags;
  const onImage = hit && existing.find((t) => t.id === hit.id);
  if (onImage) state.removed.delete(`${kind}:${onImage.id}`);
  else {
    const key = itemKey(kind, hit?.id, hit ? hit.name : name);
    state.manual.set(key, true); // in case it is also a suggestion that was unticked
    state.extra.push({ kind, name: hit ? hit.name : name, match_id: hit?.id || null, new_name: name, key });
  }
  input.value = "";
  renderTags();
}

let searchTimer;
function autocomplete() {
  clearTimeout(searchTimer);
  const q = $("add-tag").value.trim();
  if (q.length < 2) return;
  searchTimer = setTimeout(async () => {
    try {
      const hits = await api(searchUrl($("add-kind").value, q));
      $("tag-suggestions").replaceChildren(...hits.map((t) => el("option", { value: t.name })));
    } catch { /* ignore */ }
  }, 200);
}

async function save() {
  if (!state.cur || $("save").disabled) return;
  const { add, keepTags, keepPerfs } = pendingChanges();
  const tags = add.filter((a) => a.kind === "tag");
  const perfs = add.filter((a) => a.kind === "performer");
  const body = {
    keep_tag_ids: [...keepTags.map((t) => t.id), ...tags.filter((a) => a.match_id).map((a) => a.match_id)],
    new_tags: tags.filter((a) => !a.match_id).map((a) => a.name),
    keep_performer_ids: [...keepPerfs.map((p) => p.id), ...perfs.filter((a) => a.match_id).map((a) => a.match_id)],
    new_performers: perfs.filter((a) => !a.match_id).map((a) => ({
      name: a.new_name || a.name, disambiguation: a.new_disambiguation || "", alias: a.alias || "",
    })),
    organized: $("organized").checked,
  };
  $("save").disabled = true;
  try {
    const res = await api(`/api/image/${state.cur.image.id}/save`, { method: "POST", body });
    state.done.add(res.image.id);
    Object.assign(state.list.images[state.index] || {}, res.image);
    let msg = `Saved ${res.image.tags.length} tags, ${res.image.performers.length} performers`;
    if (res.created.length) msg += `; created ${res.created.join(", ")}`;
    if (res.skipped.length) msg += `; skipped ${res.skipped.join(", ")}`;
    toast(msg);
    await next();
  } catch (e) {
    toast("Save failed: " + e.message, true);
    $("save").disabled = false;
  }
}

async function next() {
  const i = state.list.images.findIndex((img, j) => j > state.index && !state.done.has(img.id));
  if (i >= 0) return openImage(i);
  // End of page. In filtered modes saved images drop out of the list, so reload the same page.
  const filtered = $("mode").value !== "all";
  const savedHere = state.list.images.some((img) => state.done.has(img.id));
  if (!(filtered && savedHere)) state.list.page++;
  if ((state.list.page - 1) * state.list.perPage >= state.list.count && !(filtered && savedHere)) {
    state.list.page--;
    toast("That was the last image in this list.");
    return;
  }
  await loadList(true);
}

function prev() {
  if (state.index > 0) openImage(state.index - 1);
}

// ---------------------------------------------------------------- wiring
function wire() {
  $("open-settings").onclick = openSettings;
  $("settings-save").onclick = saveSettings;
  for (const id of ["mode", "sort", "direction"]) $(id).onchange = () => { state.list.page = 1; loadList(); };
  let t;
  $("search").oninput = () => { clearTimeout(t); t = setTimeout(() => { state.list.page = 1; loadList(); }, 350); };
  $("prev-page").onclick = () => { state.list.page--; loadList(); };
  $("next-page").onclick = () => { state.list.page++; loadList(); };
  $("model").onchange = () => state.cur && runPrediction(++state.loadToken, false);
  $("retag").onclick = () => state.cur && runPrediction(++state.loadToken, true);
  $("threshold").oninput = (e) => {
    state.threshold = parseFloat(e.target.value);
    $("threshold-val").textContent = state.threshold.toFixed(2);
    renderTags();
  };
  $("check-all").onclick = () => {
    for (const p of state.cur?.predictions || []) {
      if (p.on_image) state.removed.delete(`${p.kind}:${p.match_id}`);
      else if (p.score >= state.threshold) state.manual.set(predKey(p), true);
    }
    renderTags();
  };
  $("check-none").onclick = () => {
    for (const p of state.cur?.predictions || []) if (!p.on_image) state.manual.set(predKey(p), false);
    renderTags();
  };
  $("add-btn").onclick = addManual;
  $("add-tag").oninput = autocomplete;
  $("add-kind").onchange = () => { $("tag-suggestions").replaceChildren(); autocomplete(); };
  $("add-tag").onkeydown = (e) => { if (e.key === "Enter" && !e.ctrlKey) { e.preventDefault(); addManual(); } };
  $("save").onclick = save;
  $("skip").onclick = next;

  document.addEventListener("keydown", (e) => {
    if ($("settings").open) return;
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); return; }
    if (e.target.matches("input, textarea, select")) return;
    if (e.key === "ArrowRight") next();
    else if (e.key === "ArrowLeft") prev();
  });
}

(async function init() {
  wire();
  await loadModels();
  await loadSettings();
  const ok = await checkStatus();
  if (!ok) {
    openSettings();
    $("settings-msg").textContent = "Can't reach Stash: " + $("status").title;
    return;
  }
  await loadList();
})();
