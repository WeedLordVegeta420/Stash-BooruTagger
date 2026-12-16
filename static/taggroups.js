"use strict";
// Tag hierarchy, "From tag groups": categories from Danbooru's tag groups (Hair styles > Ponytails).
// Loaded after hierarchy.js, whose helpers (state, el, api, plural, …) it uses. Each group, and
// each heading in it, maps to one of the user's tags through a "tag group:…" alias in Stash.

// Per group (by page): {group: target, nodes: Map(pathKey -> {own, target}), ticks: Set of tag ids}.
// A target is {id, name} for one of the user's tags, or {id: null, name} for a new one.
const plans = new Map();
const pathKey = (path) => path.join("\u0001");
const titleCase = (s) => s.replace(/(^|[\s(/-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase());

sources.groups = {
  base: "/api/hierarchy/groups",
  fetching: ["Reading Danbooru's tag groups…", "The tag group pages list tags by category (Hair styles > Ponytails). "],
  refreshConfirm: "Read every Danbooru tag group page again? It takes a minute or two. If it can't finish, the saved pages are still used.",
  empty: "None of Danbooru's tag groups list any of your tags.",
  summary: (todo, tags) => `${plural(todo, "group")} to review, placing ${plural(tags, "tag")}`,
  meta: (g) => `${plural(g.todo, "tag")} to place · ${plural(g.score, "image")}${g.mapped ? " · → " + g.mapped.name : ""}`,
  isNew: () => false,
  matches: (g, q) => allTags(g).some((c) => c.name.toLowerCase().includes(q)),
  editor: (g) => renderGroupEditor(g),
  apply: () => applyGroup(),
};

const allTags = (g) => [...g.top, ...g.nodes.flatMap((n) => n.tags)];

function plan(g) {
  if (!plans.has(g.key)) {
    const target = (t, title) => t ? { id: t.id, name: t.name } : { id: null, name: titleCase(title) };
    plans.set(g.key, {
      group: target(g.mapped || g.suggested, g.title),
      nodes: new Map(g.nodes.map((n) => [pathKey(n.path), { own: n.own, target: target(n.mapped || n.suggested, n.title) }])),
      ticks: new Set(allTags(g).filter((c) => !c.linked && !c.unticked).map((c) => c.id)),
    });
  }
  return plans.get(g.key);
}

// ---------------------------------------------------------------- choosing a parent tag
// One of the user's tags (searched by name, picked from a menu) or a new tag (named here).
// onChange(target, typing) is called with {id, name}, {id: null, name} for a new tag, or
// {id: null, name, unresolved: true} while the typed text isn't one of the user's tags. typing is
// true while the input should keep focus (the caller then only refreshes the footer and preview).
let focusPicker = null; // the target whose picker should take focus once drawn again

function targetPicker(target, onChange) {
  const yours = !!target.id || !!target.unresolved;
  const kind = el("select", { disabled: state.saving, title: "Use one of your tags, or create a new one" },
    el("option", { value: "yours", selected: yours }, "Your tag"),
    el("option", { value: "new", selected: !yours }, "New tag"));
  const input = el("input", { type: "text", value: target.name, disabled: state.saving, autocomplete: "off",
    placeholder: yours ? "Search your tags…" : "Name of the new tag" });
  const note = el("span", { class: "small" });
  const menu = el("ul", { class: "tg-menu", hidden: true });
  const showNote = () => {
    const bad = kind.value === "yours" && !target.id;
    note.className = "small " + (bad ? "err-text" : "muted");
    note.textContent = kind.value === "new" ? "created when you apply"
      : target.id ? "✓ yours" : input.value.trim() ? "pick one of your tags from the list" : "";
  };
  showNote();
  kind.onchange = () => {
    const next = kind.value === "new" ? { id: null, name: input.value.trim() || target.name }
      : { id: null, name: input.value.trim(), unresolved: true };
    focusPicker = next; // type straight away: the text is selected, so typing replaces it
    onChange(next);
  };
  if (focusPicker === target) {
    focusPicker = null;
    setTimeout(() => { input.focus(); input.select(); });
  }

  let matches = [], active = -1, seq = 0, timer;
  const close = () => { menu.hidden = true; active = -1; };
  const pick = (m) => {
    Object.assign(target, { id: m.id, name: m.name, unresolved: false });
    input.value = m.name;
    close();
    showNote();
    onChange(target, true);
  };
  const draw = () => {
    menu.replaceChildren(...(matches.length ? matches.map((m, i) => el("li", {
      class: i === active ? "active" : "",
      onmousedown: (e) => { e.preventDefault(); pick(m); }, // before the input loses focus
    }, m.name)) : [el("li", { class: "muted" }, "No tag by that name")]));
    menu.hidden = false;
  };
  const search = async () => {
    const q = input.value.trim();
    const mine = ++seq;
    if (!q) { matches = []; close(); return; }
    const found = await api("/api/tags/search?" + new URLSearchParams({ q, limit: 12 })).catch(() => []);
    if (mine !== seq) return; // a newer search is on its way
    matches = found;
    active = matches.findIndex((m) => m.name.toLowerCase() === q.toLowerCase());
    if (active >= 0 && !target.id) pick(matches[active]); // typed a tag's exact name
    else if (document.activeElement === input) draw();
  };
  input.addEventListener("input", () => {
    if (kind.value === "new") { target.name = input.value.trim(); onChange(target, true); return; }
    if (target.id || !target.unresolved) { // edited away from a picked tag
      Object.assign(target, { id: null, name: input.value.trim(), unresolved: true });
      onChange(target, true);
    }
    target.name = input.value.trim();
    showNote();
    clearTimeout(timer);
    timer = setTimeout(search, 150);
  });
  input.addEventListener("focus", () => { if (kind.value === "yours" && input.value.trim()) search(); });
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (e) => {
    if (kind.value !== "yours" || menu.hidden) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (matches.length) active = (active + (e.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
      draw();
    } else if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation(); // not "apply"
      if (matches[active >= 0 ? active : 0]) pick(matches[active >= 0 ? active : 0]);
    } else if (e.key === "Escape") {
      e.stopPropagation();
      close();
    }
  });
  return el("span", { class: "tg-picker" }, kind, el("span", { class: "tg-combo" }, input, menu), note);
}

// ---------------------------------------------------------------- the editor
function tagChip(g, c) {
  const p = plan(g);
  const tip = [c.under.length ? "Now under: " + c.under.join(", ") : "No parent yet",
    c.also_in.length ? "Also in the tag groups: " + c.also_in.join(", ") : null, "Danbooru: " + c.from].filter(Boolean).join("\n");
  if (c.linked) {
    return el("span", { class: "tg-tag linked", title: tip + "\nAlready under the group's parent tag" }, "✓ ", el("span", { class: "hi-name" }, c.name));
  }
  const box = el("input", { type: "checkbox", checked: p.ticks.has(c.id), disabled: state.saving,
    onchange: (e) => { e.target.checked ? p.ticks.add(c.id) : p.ticks.delete(c.id); refreshGroup(g); } });
  return el("label", { class: "tg-tag", title: tip }, box, el("span", { class: "hi-name" }, c.name),
    el("span", { class: "muted small" }, fmt(c.images)), c.also_in.length ? el("span", { class: "tg-also", title: tip }, "+" + c.also_in.length) : null);
}

function subtree(g, n) {
  const k = pathKey(n.path);
  return g.nodes.filter((m) => pathKey(m.path) === k || pathKey(m.path).startsWith(k + "\u0001"));
}

function nodeBlock(g, n) {
  const p = plan(g);
  const np = p.nodes.get(pathKey(n.path));
  const open = subtree(g, n).flatMap((m) => m.tags).filter((c) => !c.linked);
  const ticked = open.filter((c) => p.ticks.has(c.id)).length;
  const all = el("input", { type: "checkbox", checked: ticked > 0 && ticked === open.length, disabled: state.saving || !open.length,
    title: "Tick or untick every tag under this heading",
    onchange: (e) => { open.forEach((c) => (e.target.checked ? p.ticks.add(c.id) : p.ticks.delete(c.id))); refreshGroup(g); } });
  all.indeterminate = ticked > 0 && ticked < open.length;
  const mode = el("select", { disabled: state.saving, title: "Give this heading a parent tag of its own, or put its tags in the one above" },
    el("option", { value: "own", selected: np.own }, "its own parent tag:"),
    el("option", { value: "up", selected: !np.own }, n.depth > 1 ? "into the heading above" : "straight into the group's tag"));
  mode.onchange = () => { np.own = mode.value === "own"; refreshGroup(g); };
  const head = el("div", { class: "tg-node-head" }, el("label", {}, all, el("b", {}, n.title)),
    el("span", { class: "muted small" }, open.length ? `${ticked}/${open.length}` : "all placed"), mode,
    np.own ? targetPicker(np.target, (t, keepFocus) => { np.target = t; if (!keepFocus) refreshGroup(g); else renderGroupFooter(g); }) : null);
  return el("div", { class: "tg-node", style: `margin-left:${(n.depth - 1) * 22}px` }, head,
    n.tags.length ? el("div", { class: "tg-tags" }, n.tags.map((c) => tagChip(g, c))) : null);
}

// What applying would do, as a tree: the group's tag, the headings with a parent of their own, and
// how many ticked tags go under each.
function preview(g) {
  const p = plan(g);
  const lines = [];
  const count = (tags) => tags.filter((c) => p.ticks.has(c.id) && !c.linked).length;
  const label = (t) => [el("b", {}, t.name || "?"), t.id ? null : [" ", el("span", { class: "tagkind new" }, "new")]];
  const direct = count(g.top) + g.nodes.filter((n) => !ownOf(g, n)).reduce((s, n) => s + count(n.tags), 0);
  lines.push(el("div", {}, label(p.group), direct ? el("span", { class: "muted" }, ` ← ${plural(direct, "tag")}`) : null));
  for (const n of g.nodes) {
    if (!p.nodes.get(pathKey(n.path)).own) continue;
    const n_tags = subtree(g, n).filter((m) => m === n || !hasOwnBetween(g, m, n)).reduce((s, m) => s + count(m.tags), 0);
    const total = subtree(g, n).reduce((s, m) => s + count(m.tags), 0);
    if (!total) continue;
    lines.push(el("div", { style: `padding-left:${depthOwn(g, n) * 22}px` }, "└ ", label(p.nodes.get(pathKey(n.path)).target),
      n_tags ? el("span", { class: "muted" }, ` ← ${plural(n_tags, "tag")}`) : null));
  }
  return el("div", { class: "tg-preview" }, lines);
}

// The nearest heading at or above n with a parent tag of its own (null: the group's tag).
function ownOf(g, n) {
  for (let path = n.path; path.length; path = path.slice(0, -1)) {
    const np = plan(g).nodes.get(pathKey(path));
    if (np && np.own) return path;
  }
  return null;
}
// Whether a heading between m (below) and n (above) has its own parent tag.
function hasOwnBetween(g, m, n) {
  for (let path = m.path; path.length > n.path.length; path = path.slice(0, -1)) {
    if (plan(g).nodes.get(pathKey(path))?.own) return true;
  }
  return false;
}
// How many headings above n (n included) have a parent tag of their own: its depth in the result.
function depthOwn(g, n) {
  let d = 0;
  for (let path = n.path; path.length; path = path.slice(0, -1)) if (plan(g).nodes.get(pathKey(path))?.own) d++;
  return d;
}

function pendingGroup(g) {
  const p = plan(g);
  const placements = [];
  const unticked = [];
  for (const [path, tags] of [[[], g.top], ...g.nodes.map((n) => [n.path, n.tags])]) {
    for (const c of tags) {
      if (c.linked) continue;
      if (p.ticks.has(c.id)) placements.push({ id: c.id, path });
      else unticked.push(c.id);
    }
  }
  // Headings (with their own parent tag) that have ticked tags at or below them.
  const used = g.nodes.filter((n) => p.nodes.get(pathKey(n.path)).own
    && placements.some((x) => pathKey(x.path) === pathKey(n.path) || pathKey(x.path).startsWith(pathKey(n.path) + "\u0001")));
  const nodes = used.map((n) => ({ path: n.path, ...p.nodes.get(pathKey(n.path)).target }));
  const unresolved = [p.group, ...nodes].some((t) => t.unresolved || !(t.name || "").trim());
  return { placements, unticked, nodes, unresolved };
}

function groupFooter(g) {
  const pend = pendingGroup(g);
  const untickChanged = pend.unticked.some((id) => !allTags(g).find((c) => c.id === id).unticked);
  const label = pend.placements.length ? `Apply (${fmt(pend.placements.length)})` : untickChanged ? "Save" : "Next";
  return el("div", { class: "de-footer", id: "hi-footer" },
    g.skipped
      ? el("button", { type: "button", disabled: state.saving, onclick: () => setSkip(g, false) }, "Unskip")
      : el("button", { type: "button", disabled: state.saving, title: "Leave this group out and hide it (S)", onclick: () => setSkip(g, true) }, "Skip"),
    el("span", { class: "muted small" }, pend.unresolved && pend.placements.length
      ? el("span", { class: "err-text" }, "Pick one of your tags, or choose New tag, for every parent") : "Enter applies · S skips · ↑↓ move"),
    el("div", { class: "spacer" }),
    state.saving ? el("span", { class: "spinner" }) : null,
    el("button", { type: "button", class: "primary", disabled: state.saving || (pend.unresolved && pend.placements.length > 0),
      onclick: applyAndNext }, label));
}

function renderGroupFooter(g) {
  $("hi-footer")?.replaceWith(groupFooter(g));
  $("tg-preview")?.replaceChildren(preview(g));
}

function refreshGroup(g) {
  const scroll = $("hi-editor").querySelector(".de-body")?.scrollTop;
  renderGroupEditor(g);
  const body = $("hi-editor").querySelector(".de-body");
  if (body && scroll) body.scrollTop = scroll;
}

function renderGroupEditor(g) {
  const p = plan(g);
  const url = `https://danbooru.donmai.us/wiki_pages/${encodeURIComponent(g.page)}`;
  const head = el("div", { class: "de-head" },
    el("h2", {}, g.name),
    el("div", { class: "muted small" }, g.category ? `${g.category} · ` : "", `${fmt(g.total)} of your tags listed · Danbooru: `,
      el("a", { href: url, target: "_blank", rel: "noopener" }, g.page + " ↗")));
  const body = [];
  body.push(el("section", { class: "de-block" }, el("h3", {}, "The group's parent tag"),
    el("div", { class: "row" }, targetPicker(p.group, (t, keepFocus) => { p.group = t; if (!keepFocus) refreshGroup(g); else renderGroupFooter(g); })),
    el("p", { class: "muted small" }, g.mapped
      ? ["Mapped to ", el("b", {}, g.mapped.name), " by its alias ", el("code", {}, g.alias), ". Pick another tag to move the alias there."]
      : ["Applying gives it the alias ", el("code", {}, g.alias), ": that's how the app knows this group is yours to map, ",
        "and where new tags from it go if that setting is on. You can see and change it in Stash."])));
  const nodes = [];
  if (g.top.length) nodes.push(el("div", { class: "tg-node" }, el("div", { class: "tg-node-head" }, el("b", {}, "Listed at the top")),
    el("div", { class: "tg-tags" }, g.top.map((c) => tagChip(g, c)))));
  for (const n of g.nodes) nodes.push(nodeBlock(g, n));
  const tags = allTags(g).filter((c) => !c.linked);
  body.push(el("section", { class: "de-block" }, el("h3", {}, "Headings and their tags"),
    tags.length > 1 ? el("div", { class: "row small hi-all" },
      el("button", { type: "button", class: "link", disabled: state.saving, onclick: () => { tags.forEach((c) => p.ticks.add(c.id)); refreshGroup(g); } }, "all"),
      el("button", { type: "button", class: "link", disabled: state.saving, onclick: () => { p.ticks.clear(); refreshGroup(g); } }, "none")) : null,
    nodes,
    el("p", { class: "muted small" }, "Only your tags are shown. A heading's parent tag gets an alias too (",
      el("code", {}, g.alias + "/…"), "). Tags keep their other parents: Stash tags can have several. ",
      "Hover a tag to see where it is now; +N means it's in N other groups.")));
  body.push(el("section", { class: "de-block" }, el("h3", {}, "What applying does"), el("div", { id: "tg-preview" }, preview(g))));
  $("hi-editor").replaceChildren(head, el("div", { class: "de-body" }, body), groupFooter(g));
}

// ---------------------------------------------------------------- applying
async function applyGroup() {
  const g = byKey(state.current);
  if (!g || state.saving) return;
  const pend = pendingGroup(g);
  const untickChanged = pend.unticked.some((id) => !allTags(g).find((c) => c.id === id).unticked);
  const next = neighbour(g, 1, true);
  if (!pend.placements.length && !untickChanged) {
    if (next) select(next);
    return;
  }
  if (pend.placements.length && pend.unresolved) {
    toast("Pick one of your tags, or choose New tag, for every parent.", true);
    return;
  }
  state.saving = true;
  renderGroupEditor(g);
  const p = plan(g);
  try {
    const res = await api("/api/hierarchy/groups/apply", { method: "POST", body: {
      page: g.page, group: { id: p.group.id, name: p.group.name }, nodes: pend.nodes.map((n) => ({ id: n.id, name: n.name, path: n.path })),
      placements: pend.placements, unticked_ids: pend.unticked } });
    const bits = [];
    if (res.created.length) bits.push(`created ${res.created.join(", ")}`);
    if (res.added) bits.push(`added ${plural(res.added, "link")}`);
    const skipped = res.left_out.length ? ` (left out: ${res.left_out.map((x) => `${x.name || x.id} ${x.reason}`).join("; ")})` : "";
    toast(`${res.parent ? res.parent.name : g.name}: ${bits.join(", ") || "saved"}${skipped}`, res.left_out.length > 0);
    plans.delete(g.key);
  } catch (e) {
    toast(e.message, true);
    state.saving = false;
    renderGroupEditor(g);
    return;
  }
  state.saving = false;
  await loadGroups(next?.key);
}

init();
