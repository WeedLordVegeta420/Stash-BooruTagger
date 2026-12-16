"use strict";
// Duplicates: tags and performers that are probably the same, reviewed and merged one group at a
// time. Merging uses Stash's own merge; the app keeps what Stash would drop (see duplicates.py).

const $ = (id) => document.getElementById(id);
// groups: candidates from the server; log: past merges; current: the key being shown.
// choices: key -> {keep, merge: Set, name, disambiguation, description, image, nameEdited}
const state = { groups: [], log: [], current: null, choices: new Map(), saving: false, plan: null };
const POLL_MS = 1500;

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const init = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const r = await fetch(path, init);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((body && body.detail) || body || `HTTP ${r.status}`);
  return body;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) if (c != null && c !== false) e.append(c);
  return e;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 7000 : Math.max(3000, msg.length * 60));
}

const fmt = (n) => (n ?? 0).toLocaleString();
const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? "" : "s"}`;
const kind = () => $("kind").value;
const show = () => $("show").value;
const label = (m) => m.disambiguation ? `${m.name} (${m.disambiguation})` : m.name;
const byKey = (key) => state.groups.find((g) => g.key === key);
const member = (g, id) => g.members.find((m) => m.id === id);
const stashUrl = (k, id) => `${state.stashUrl}/${k === "tag" ? "tags" : "performers"}/${id}`;

function choice(g) {
  if (!state.choices.has(g.key)) {
    const keep = member(g, g.keep);
    const withText = [keep, ...g.members].find((m) => m.description);
    const withImage = [keep, ...g.members].find((m) => m.has_image);
    state.choices.set(g.key, {
      keep: g.keep, merge: new Set(g.members.filter((m) => m.id !== g.keep).map((m) => m.id)),
      name: keep.name.trim(), nameEdited: false,
      disambiguation: keep.disambiguation || g.members.find((m) => m.disambiguation)?.disambiguation || "",
      description: withText ? withText.id : "", image: withImage ? withImage.id : "",
    });
  }
  return state.choices.get(g.key);
}

function visible() {
  const q = $("filter").value.trim().toLowerCase();
  if (show() === "log") {
    return state.log.filter((e) => e.kind === kind() && (!q || e.name.toLowerCase().includes(q)
      || e.data.before.some((b) => b.name.toLowerCase().includes(q))));
  }
  return state.groups.filter((g) => (show() === "dismissed") === g.dismissed
    && (!q || g.members.some((m) => label(m).toLowerCase().includes(q))));
}

// ---------------------------------------------------------------- loading
async function load(keep) {
  const k = kind();
  if (k === "tag") {
    let st;
    try {
      st = await api("/api/duplicates/status");
    } catch (e) {
      return showMessage(el("p", { class: "err-text" }, e.message));
    }
    if (kind() !== k) return;
    if (st.running) {
      const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
      showMessage(el("h2", {}, "Asking Danbooru about your tags…"),
        el("p", { class: "muted" }, "Which names Danbooru treats as the same tag. This is done once: the answers are saved."),
        el("div", { class: "bl-bar hi-progress" }, el("span", { style: `width:${pct}%` })),
        el("p", { class: "muted small" }, st.total ? `${fmt(st.done)} of about ${fmt(st.total)} requests (one a second)` : "Starting…"));
      setTimeout(() => { if (kind() === k) load(keep); }, POLL_MS);
      return;
    }
    if (st.error) toast(st.error, true); // the list still works with what's saved
  }
  try {
    const [data, log] = await Promise.all([api("/api/duplicates?kind=" + k), api("/api/duplicates/log")]);
    if (kind() !== k) return;
    state.groups = data.groups;
    state.stashUrl = data.stash_url;
    state.log = log;
  } catch (e) {
    return showMessage(el("p", { class: "err-text" }, e.message));
  }
  renderList();
  const items = visible();
  select((keep && items.find((x) => itemKey(x) === keep)) || items[0] || null);
}

function showMessage(...children) {
  $("list").replaceChildren();
  $("summary").textContent = "";
  $("du-editor").replaceChildren(el("div", { class: "hi-message" }, children));
}

// ---------------------------------------------------------------- list
const itemKey = (x) => (x.key ?? `log-${x.id}`);

function renderList() {
  const items = visible();
  $("list").replaceChildren(...(items.length ? items.map((x) => show() === "log" ? logItem(x) : groupItem(x))
    : [el("li", { class: "muted" }, $("filter").value.trim() ? "Nothing matches." : "Nothing here.")]));
  const todo = state.groups.filter((g) => !g.dismissed);
  $("summary").textContent = `${plural(todo.length, "possible duplicate")} to review`
    + (todo.length ? `, ${fmt(todo.filter((g) => g.strong).length)} of them likely` : "");
}

function groupItem(g) {
  const keep = member(g, g.keep);
  return el("li", { "data-key": g.key, class: g.key === state.current ? "active" : "", onclick: () => select(g) },
    el("div", { class: "dl-name" }, label(keep), el("span", { class: "muted" }, ` + ${g.members.length - 1}`)),
    el("div", { class: "dl-meta muted small" }, g.strong ? el("span", { class: "tagkind likely" }, "likely") : null,
      `${g.members.filter((m) => m.id !== g.keep).map(label).join(", ")} · ${plural(g.images, "image")}`));
}

function logItem(e) {
  return el("li", { "data-key": itemKey(e), class: itemKey(e) === state.current ? "active" : "", onclick: () => select(e) },
    el("div", { class: "dl-name" }, e.name),
    el("div", { class: "dl-meta muted small" }, `${new Date(e.created * 1000).toLocaleString()} · merged `,
      e.data.before.filter((b) => b.id !== e.keep_id).map((b) => b.name).join(", ")));
}

function neighbour(step) {
  const items = visible();
  const i = items.findIndex((x) => itemKey(x) === state.current);
  return items[i + step] || null;
}

function select(x) {
  state.current = x ? itemKey(x) : null;
  state.plan = null;
  for (const li of $("list").querySelectorAll("li.active")) li.classList.remove("active");
  if (x) {
    const li = $("list").querySelector(`li[data-key="${CSS.escape(itemKey(x))}"]`);
    li?.classList.add("active");
    li?.scrollIntoView({ block: "nearest" });
  }
  if (!x) {
    $("du-editor").replaceChildren(el("div", { class: "de-empty muted" },
      show() === "log" ? "No merges yet." : state.groups.length ? "Nothing left in this list." : "No likely duplicates found."));
  } else if (show() === "log") renderLog(x);
  else { renderEditor(); refreshPlan(); }
}

// ---------------------------------------------------------------- the editor
function thumb(m) {
  return m.has_image ? el("img", { class: "du-thumb", src: `/api/info/image?kind=${kind()}&id=${m.id}`, alt: "", loading: "lazy" })
    : el("span", { class: "du-thumb none muted small" }, "no image");
}

function memberRow(g, m) {
  const c = choice(g);
  const isKeep = m.id === c.keep;
  const keepRadio = el("input", { type: "radio", name: "du-keep", checked: isKeep, disabled: state.saving,
    title: "Keep this one: the others are merged into it",
    onchange: () => {
      c.merge.delete(m.id);
      c.merge.add(c.keep);
      c.keep = m.id;
      if (!c.nameEdited) c.name = m.name.trim();
      if (kind() === "performer" && m.disambiguation) c.disambiguation = m.disambiguation;
      renderEditor();
      refreshPlan();
    } });
  const mergeBox = isKeep ? el("span", { class: "muted small" }, "kept")
    : el("label", { class: "inline small", title: "Untick to leave this one out of the merge" },
      el("input", { type: "checkbox", checked: c.merge.has(m.id), disabled: state.saving,
        onchange: (e) => { e.target.checked ? c.merge.add(m.id) : c.merge.delete(m.id); renderEditor(); refreshPlan(); } }),
      "merge");
  const facts = [];
  if (m.aliases.length) facts.push(["Aliases", m.aliases.join(", ")]);
  if (kind() === "tag") {
    if (m.parents.length) facts.push(["Parents", m.parents.join(", ")]);
    if (m.children.length) facts.push(["Children", m.children.join(", ")]);
    if (m.booru !== m.current) facts.push(["Danbooru", `${m.booru} is now ${m.current}`]);
    else if (m.danbooru_posts != null) facts.push(["Danbooru", `${m.booru}: ${fmt(m.danbooru_posts)} posts`]);
  }
  if (m.description) facts.push(["Description", m.description.length > 140 ? m.description.slice(0, 140) + "…" : m.description]);
  return el("div", { class: "du-member" + (isKeep ? " keep" : !c.merge.has(m.id) ? " out" : "") },
    el("div", { class: "du-pick" }, el("label", { class: "inline" }, keepRadio, "keep"), mergeBox),
    thumb(m),
    el("div", { class: "du-info" },
      el("div", {}, el("b", { class: "du-name", title: m.name !== m.name.trim() ? "This name has spaces or tabs around it" : null },
        m.name !== m.name.trim() ? `“${label(m)}”` : label(m)),
        el("span", { class: "muted small" }, ` · ${plural(m.images, "image")} · `),
        el("a", { href: stashUrl(kind(), m.id), target: "_blank", rel: "noopener", class: "small" }, "open in Stash ↗")),
      facts.map(([k, v]) => el("div", { class: "small" }, el("span", { class: "muted" }, k + ": "), v))));
}

function fromSelect(g, field, has, what, allowNone = true) {
  const c = choice(g);
  const options = g.members.filter(has);
  return el("select", { disabled: state.saving, onchange: (e) => { c[field] = e.target.value; refreshPreview(g); } },
    options.map((m) => el("option", { value: m.id, selected: c[field] === m.id }, `From ${label(m)}`)),
    allowNone ? el("option", { value: "", selected: c[field] === "" }, `no ${what}`) : null);
}

function renderEditor() {
  const g = byKey(state.current);
  if (!g) return;
  const c = choice(g);
  const k = kind();
  const head = el("div", { class: "de-head" },
    el("h2", {}, c.name || label(member(g, c.keep)), " ", g.strong ? el("span", { class: "tagkind likely" }, "likely") : null),
    el("div", { class: "muted small" }, g.reasons.join(" · "), ` · ${plural(g.images, "image")} in all`,
      k === "tag" ? [" · Danbooru: ", el("a", { href: `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(member(g, c.keep).current)}`,
        target: "_blank", rel: "noopener" }, member(g, c.keep).current + " ↗")] : null));
  const name = el("input", { type: "text", value: c.name, disabled: state.saving });
  name.addEventListener("input", () => { c.name = name.value; c.nameEdited = true; head.querySelector("h2").firstChild.textContent = c.name; refreshPreview(g); });
  const fields = [el("label", {}, "Name ", name)];
  if (k === "performer") {
    const dis = el("input", { type: "text", value: c.disambiguation, placeholder: "e.g. the series", disabled: state.saving });
    dis.addEventListener("input", () => { c.disambiguation = dis.value; refreshPreview(g); });
    fields.push(el("label", {}, "Series (disambiguation) ", dis));
  }
  if (g.members.some((m) => m.description)) fields.push(el("label", {}, "Description ", fromSelect(g, "description", (m) => m.description, "description")));
  if (g.members.some((m) => m.has_image)) fields.push(el("label", {}, "Image ", fromSelect(g, "image", (m) => m.has_image, "image", false)));
  const body = [
    el("section", { class: "de-block" }, el("h3", {}, k === "tag" ? "The tags" : "The performers"),
      el("div", { class: "du-members" }, g.members.map((m) => memberRow(g, m)))),
    el("section", { class: "de-block" }, el("h3", {}, "The kept " + k), el("div", { class: "du-fields" }, fields)),
    el("section", { class: "de-block" }, el("h3", {}, "After merging"), el("div", { id: "du-preview" }, preview(g))),
  ];
  $("du-editor").replaceChildren(head, el("div", { class: "de-body" }, body), footer(g));
}

function preview(g) {
  const c = choice(g);
  const merging = [...c.merge].map((id) => member(g, id));
  if (!merging.length) return el("p", { class: "muted" }, "Tick at least one to merge into the kept one.");
  const keep = member(g, c.keep);
  const name = (c.name || "").trim() || keep.name;
  const lines = [];
  const all = [keep, ...merging];
  const total = all.reduce((n, m) => n + m.images, 0);
  lines.push(el("div", {}, el("b", {}, kind() === "performer" && c.disambiguation.trim() ? `${name} (${c.disambiguation.trim()})` : name),
    el("span", { class: "muted" }, ` · up to ${plural(total, "image")}`)));
  const p = state.plan;
  let aliases;
  if (kind() === "tag") {
    if (!p) return el("p", { class: "muted" }, "Working it out…");
    aliases = [...p.aliases, keep.name].filter((a) => a.trim().toLowerCase() !== name.toLowerCase());
    lines.push(el("div", {}, el("span", { class: "muted" }, "Parents: "), p.parents.map((x) => x.name).join(", ") || "none"));
    lines.push(el("div", {}, el("span", { class: "muted" }, "Children: "), p.children.map((x) => x.name).join(", ") || "none"));
    if (p.dropped.length) lines.push(el("div", { class: "err-text" }, "Left out, as they'd make a loop: " + p.dropped.join(", ")));
  } else {
    aliases = all.flatMap((m) => [...m.aliases, m.name]);
  }
  const seen = new Set([name.toLowerCase()]);
  aliases = aliases.filter((a) => { const k = a.trim().toLowerCase(); if (!k || seen.has(k)) return false; seen.add(k); return true; });
  lines.push(el("div", {}, el("span", { class: "muted" }, "Aliases: "), aliases.join(", ") || "none",
    el("span", { class: "muted small" }, " (the merged names, so the model's tags still find it)")));
  const desc = c.description ? member(g, c.description) : null;
  const img = c.image ? member(g, c.image) : null;
  lines.push(el("div", {}, el("span", { class: "muted" }, "Description: "), desc ? `From ${label(desc)}` : "none"));
  lines.push(el("div", {}, el("span", { class: "muted" }, "Image: "), img ? `From ${label(img)}` : "none"));
  lines.push(el("p", { class: "muted small" }, `${merging.map(label).join(", ")} ${merging.length === 1 ? "is" : "are"} then deleted, `,
    "and all their images, scenes and galleries move to the kept one. This can't be undone; ",
    "the merge log (Merged) keeps what each looked like before."));
  return el("div", { class: "du-preview" }, lines);
}

function refreshPreview(g) {
  $("du-preview")?.replaceChildren(preview(g));
  $("du-footer")?.replaceWith(footer(g));
}

let planSeq = 0;
async function refreshPlan() {
  const g = byKey(state.current);
  if (!g || kind() !== "tag") return;
  const c = choice(g);
  const mine = ++planSeq;
  state.plan = null;
  refreshPreview(g);
  if (!c.merge.size) return;
  try {
    const p = await api("/api/duplicates/plan?" + new URLSearchParams({ keep: c.keep, ids: [...c.merge].join(",") }));
    if (mine !== planSeq) return;
    state.plan = p;
  } catch (e) {
    toast(e.message, true);
    return;
  }
  refreshPreview(g);
}

function footer(g) {
  const c = choice(g);
  const ready = c.merge.size && (kind() === "performer" || state.plan);
  return el("div", { class: "de-footer", id: "du-footer" },
    g.dismissed
      ? el("button", { type: "button", disabled: state.saving, onclick: () => dismiss(g, false) }, "They are duplicates")
      : el("button", { type: "button", disabled: state.saving, title: "Not the same: don't suggest these again (N)", onclick: () => dismiss(g, true) }, "Not duplicates"),
    el("span", { class: "muted small" }, "Enter merges (after a confirmation) · N: not duplicates · ↑↓ move"),
    el("div", { class: "spacer" }),
    state.saving ? el("span", { class: "spinner" }) : null,
    el("button", { type: "button", class: "primary", disabled: state.saving || !ready, onclick: merge },
      c.merge.size ? `Merge ${c.merge.size + 1}` : "Merge"));
}

function renderLog(e) {
  const rows = e.data.before.map((b) => el("div", { class: "du-member" + (b.id === e.keep_id ? " keep" : "") },
    el("div", { class: "du-info" },
      el("div", {}, el("b", {}, b.disambiguation ? `${b.name} (${b.disambiguation})` : b.name),
        el("span", { class: "muted small" }, ` · id ${b.id} · ${plural(b.image_count || 0, "image")}`, b.id === e.keep_id ? " · kept" : " · merged in")),
      (b.aliases || b.alias_list || []).length ? el("div", { class: "small" }, el("span", { class: "muted" }, "Aliases: "), (b.aliases || b.alias_list).join(", ")) : null,
      b.parents?.length ? el("div", { class: "small" }, el("span", { class: "muted" }, "Parents: "), b.parents.map((x) => x.name).join(", ")) : null,
      b.children?.length ? el("div", { class: "small" }, el("span", { class: "muted" }, "Children: "), b.children.map((x) => x.name).join(", ")) : null,
      (b.description || b.details) ? el("div", { class: "small" }, el("span", { class: "muted" }, "Description: "), b.description || b.details) : null)));
  $("du-editor").replaceChildren(
    el("div", { class: "de-head" }, el("h2", {}, e.name),
      el("div", { class: "muted small" }, `Merged ${new Date(e.created * 1000).toLocaleString()}. What each looked like before:`)),
    el("div", { class: "de-body" }, el("div", { class: "du-members" }, rows)));
}

// ---------------------------------------------------------------- actions
async function merge() {
  const g = byKey(state.current);
  if (!g || state.saving) return;
  const c = choice(g);
  if (!c.merge.size || (kind() === "tag" && !state.plan)) return;
  const keep = member(g, c.keep);
  const others = [...c.merge].map((id) => label(member(g, id)));
  const name = (c.name || "").trim() || keep.name;
  if (!confirm(`Merge ${others.join(", ")} into ${name}?\n\nTheir images move to ${name}, and they are deleted. This can't be undone.`)) return;
  const next = neighbour(1);
  state.saving = true;
  renderEditor();
  try {
    const res = await api("/api/duplicates/merge", { method: "POST", body: {
      kind: kind(), keep_id: c.keep, merge_ids: [...c.merge], name, disambiguation: c.disambiguation,
      description_from: c.description, image_from: c.image || null } });
    const extra = res.dropped?.length ? ` (left out: ${res.dropped.join(", ")})` : "";
    toast(`Merged ${res.merged.join(", ")} into ${res.kept.name}${extra}`);
    state.choices.delete(g.key);
  } catch (e) {
    toast(e.message, true);
    state.saving = false;
    renderEditor();
    return;
  }
  state.saving = false;
  await load(next ? itemKey(next) : null);
}

async function dismiss(g, dismissed) {
  const next = dismissed ? neighbour(1) : null;
  try {
    await api("/api/duplicates/dismiss", { method: "POST", body: { kind: kind(), key: g.key, dismissed } });
  } catch (e) {
    return toast(e.message, true);
  }
  g.dismissed = dismissed;
  renderList();
  select(next && next !== g ? next : visible()[0] || null);
}

// ---------------------------------------------------------------- keys and init
function onKey(e) {
  if (e.altKey || e.ctrlKey || e.metaKey) return;
  const tag = e.target.tagName;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") {
    if (e.key === "Escape") e.target.blur();
    return;
  }
  if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); const n = neighbour(1); if (n) select(n); return; }
  if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); const n = neighbour(-1); if (n) select(n); return; }
  const g = show() !== "log" && byKey(state.current);
  if (!g) return;
  if (e.key === "Enter" && tag !== "BUTTON" && tag !== "A") { e.preventDefault(); merge(); }
  else if (e.key === "n" || e.key === "N") { e.preventDefault(); dismiss(g, !g.dismissed); }
}

function init() {
  const params = new URLSearchParams(location.search);
  if (params.get("kind") === "performer") $("kind").value = "performer";
  $("kind").onchange = () => {
    const url = new URL(location.href);
    url.searchParams.set("kind", kind());
    history.replaceState(null, "", url);
    state.groups = [];
    state.current = null;
    showMessage(el("p", { class: "muted" }, "Loading…"));
    load();
  };
  const relist = () => { renderList(); select(visible()[0] || null); };
  $("show").onchange = relist;
  let typing;
  $("filter").oninput = () => { clearTimeout(typing); typing = setTimeout(relist, 150); };
  document.addEventListener("keydown", onKey);
  load();
}

init();
