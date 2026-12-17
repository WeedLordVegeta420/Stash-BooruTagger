"use strict";
// Gallery studios (app/studios.py): galleries without a studio, grouped by the studio suggested for
// them with the evidence, to assign (making the studio if it's new) or turn down; and copying
// galleries' studios down to their images that have none.

const STEP = 30; // groups shown at a time
let data = null, shown = STEP;

const IMAGES_KEY = "gallery-studios-images";
$("with-images").checked = localStorage.getItem(IMAGES_KEY) !== "0";
$("with-images").onchange = () => localStorage.setItem(IMAGES_KEY, $("with-images").checked ? "1" : "0");

// ---------------------------------------------------------------- the suggestions
async function load(refresh = false) {
  $("summary").textContent = "Looking through your galleries…";
  try {
    data = await api("/api/gallery-studios" + (refresh ? "?refresh=1" : ""));
  } catch (e) {
    $("summary").textContent = "";
    toast(e.message, true);
    return;
  }
  render();
}

function summary() {
  const n = data.groups.reduce((s, g) => s + g.galleries.length, 0);
  const learned = data.learned;
  const how = learned.assigned >= 20
    ? `Learned from your ${fmt(learned.assigned)} galleries with a studio: ` +
      (learned.folder_names != null ? `${Math.round(learned.folder_names * 100)}% sit in a folder named after it; ` : "") +
      `studios follow the ${learned.prefer} in “[Circle (Artist)]” names`
    : "Few galleries have a studio yet, so suggestions lean on names and folders alone";
  $("summary").textContent = `${fmt(data.without)} of ${fmt(data.galleries)} galleries have no studio · ` +
    `suggestions for ${fmt(n)}` + (data.unsure ? ` (no idea for ${fmt(data.unsure)})` : "");
  $("summary").title = how;
}

function matches(g) {
  const show = $("show").value;
  if (show === "existing" && g.studio.new) return false;
  if (show === "new" && !g.studio.new) return false;
  if (show === "sure" && g.strong < g.galleries.length) return false;
  if (show === "single" && g.strong) return false;
  const q = $("q").value.trim().toLowerCase();
  return !q || g.studio.name.toLowerCase().includes(q) || (g.studio.alt || "").toLowerCase().includes(q) ||
    g.galleries.some((x) => x.full.toLowerCase().includes(q));
}

function render() {
  summary();
  const groups = data.groups.filter(matches);
  $("shown").textContent = `${fmt(groups.length)} ${groups.length === 1 ? "studio" : "studios"}`;
  $("groups").replaceChildren(...groups.slice(0, shown).map(groupCard));
  if (!groups.length) $("groups").append(el("p", { class: "muted" }, data.groups.length ? "No suggestions match." : "Nothing to suggest: every gallery has a studio, or there's nothing to go on."));
  $("more").hidden = groups.length <= shown;
  $("more").textContent = `Show more (${fmt(groups.length - shown)} left)`;
}

function groupCard(g) {
  const nameInput = g.studio.new ? el("input", { class: "gs-new-name", value: g.studio.name, "aria-label": "New studio's name",
    title: "The new studio's name (change it before assigning if you like)" }) : null;
  const rows = g.galleries.map((x) => {
    const box = el("input", { type: "checkbox", checked: true, "aria-label": `Include ${x.name}` });
    box.onchange = () => count();
    return { x, box, row: el("li", { class: "gs-gallery" },
      box,
      x.cover_id ? el("img", { src: imageUrl(x.cover_id, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "gs-nocover" }),
      el("div", { class: "gs-gallery-main" },
        el("a", { href: `/library/gallery/${x.id}`, title: x.full }, x.full),
        el("div", { class: "muted small gs-path", title: x.path }, x.path),
        el("div", { class: "gs-evidence" }, ...x.evidence.map((e) => el("span", { class: "gs-chip" }, e)),
          x.others.length ? el("span", { class: "muted small" }, `also: ${x.others.join(", ")}`) : null)),
      el("span", { class: "muted small" }, x.images ? `${fmt(x.images)} images` : "")) };
  });
  const chosen = () => rows.filter((r) => r.box.checked).map((r) => r.x.id);
  const assignBtn = el("button", { type: "button", class: "primary" });
  const notBtn = el("button", { type: "button", title: "Don't suggest this studio for the ticked galleries again" }, "Not this");
  const count = () => {
    const n = chosen().length;
    const who = g.studio.new ? `Create “${(nameInput.value || "").trim()}” and assign` : "Assign";
    assignBtn.textContent = `${who} to ${n} ${n === 1 ? "gallery" : "galleries"}`;
    assignBtn.disabled = notBtn.disabled = !n || (g.studio.new && !nameInput.value.trim());
  };
  if (nameInput) nameInput.oninput = () => { g.studio.name = nameInput.value; count(); }; // (kept when the list is redrawn)
  count();
  const card = el("section", { class: "card gs-group" },
    el("div", { class: "row gs-head" },
      g.studio.new
        ? [el("span", { class: "gs-badge" }, "New studio"), nameInput,
           g.studio.alt ? el("button", { type: "button", class: "small", title: "Use the other name from the galleries' names",
             onclick: (e) => { [g.studio.name, g.studio.alt] = [g.studio.alt, nameInput.value]; nameInput.value = g.studio.name;
               e.target.textContent = `Use “${g.studio.alt}” instead`; count(); } },
             `Use “${g.studio.alt}” instead`) : null]
        : el("a", { class: "gs-studio", href: `/library/studio/${g.studio.id}` }, g.studio.name),
      el("span", { class: "muted small" }, `${fmt(g.galleries.length)} ${g.galleries.length === 1 ? "gallery" : "galleries"}` +
        (g.strong ? ` · ${g.strong === g.galleries.length ? "signals agree" : `signals agree for ${fmt(g.strong)}`}` : " · one signal"))),
    el("ul", { class: "gs-galleries" }, ...rows.map((r) => r.row)),
    el("div", { class: "row" }, assignBtn, notBtn));
  assignBtn.onclick = async () => {
    const ids = chosen();
    assignBtn.disabled = notBtn.disabled = true;
    assignBtn.textContent = g.studio.new ? "Creating and assigning…" : "Assigning…";
    try {
      const r = await api("/api/gallery-studios/assign", { method: "POST", body: {
        gallery_ids: ids, ...(g.studio.new ? { new_name: nameInput.value.trim() } : { studio_id: g.studio.id }),
        images: $("with-images").checked } });
      const name = g.studio.new ? nameInput.value.trim() : g.studio.name;
      toast(`${r.created ? "Made the studio “" + name + "” and gave" : "Gave"} ${fmt(r.galleries)} ${r.galleries === 1 ? "gallery" : "galleries"}` +
        (r.images ? ` and ${fmt(r.images)} images` : "") + (r.created ? " it" : ` the studio “${name}”`), false,
        { label: "Undo", run: () => undo(r.log_id) });
      dropGalleries(g, ids);
    } catch (e) {
      toast(e.message, true);
      count();
    }
  };
  notBtn.onclick = async () => {
    const ids = chosen();
    try {
      await api("/api/gallery-studios/dismiss", { method: "POST", body: { gallery_ids: ids, studio_key: g.key } });
      toast(`Won't suggest “${g.studio.name}” for ${ids.length === 1 ? "that gallery" : `those ${fmt(ids.length)} galleries`} again (Refresh for their next best)`);
      dropGalleries(g, ids);
    } catch (e) { toast(e.message, true); }
  };
  return card;
}

function dropGalleries(g, ids) {
  const gone = new Set(ids);
  g.galleries = g.galleries.filter((x) => !gone.has(x.id));
  g.strong = Math.min(g.strong, g.galleries.length);
  if (!g.galleries.length) data.groups = data.groups.filter((x) => x !== g);
  data.without -= ids.length;
  render();
}

async function undo(logId) {
  try {
    const r = await api("/api/gallery-studios/undo", { method: "POST", body: { log_id: logId } });
    toast(`Undone: ${fmt(r.galleries)} ${r.galleries === 1 ? "gallery" : "galleries"}` + (r.images ? ` and ${fmt(r.images)} images` : "") +
      " have no studio again" + (r.deleted_studio ? "; the new studio was deleted" : ""));
    load();
    loadCopy();
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- copying studios down
let copyTimer;
async function loadCopy() {
  clearTimeout(copyTimer);
  let c;
  try { c = await api("/api/gallery-studios/copy"); } catch { return; }
  $("copy").hidden = !c.running && !c.waiting && !c.last;
  $("copy-start").hidden = c.running || !c.waiting;
  $("copy-stop").hidden = !c.running;
  $("copy-bar").hidden = !c.running;
  if (c.running) {
    $("copy-text").textContent = `Copying… ${fmt(c.done)} of ${fmt(c.total)} images` + (c.skipped ? ` (${fmt(c.skipped)} left alone: their galleries have different studios)` : "");
    $("copy-bar").firstElementChild.style.width = `${c.total ? Math.min(100, (c.done + c.skipped) / c.total * 100) : 0}%`;
    copyTimer = setTimeout(loadCopy, 1500);
  } else {
    $("copy-text").textContent = c.waiting
      ? `${fmt(c.waiting)} images have no studio, but their gallery has one. Give them their gallery's? (An image in galleries with different studios is left alone.)`
      : "Every image in a gallery with a studio has one too.";
  }
  if (c.error) $("copy-text").textContent += ` Stopped: ${c.error}`;
  const last = c.last;
  $("copy-last").replaceChildren(...(last && !c.running ? [
    `Last run (${new Date(last.at * 1000).toLocaleString()}) gave ${fmt(last.images)} images a studio`,
    last.undone ? " · undone" : last.images ? [" · ", el("a", { href: "#", onclick: (e) => { e.preventDefault(); undoCopy(last); } }, "Undo it")] : ""] : []));
}

async function undoCopy(last) {
  if (!confirm(`Take the studio back off the ${fmt(last.images)} images the last run gave one?`)) return;
  $("copy-last").textContent = "Undoing…";
  await undo(last.id);
}

$("copy-start").onclick = async () => {
  await api("/api/gallery-studios/copy", { method: "POST", body: { action: "start" } }).catch((e) => toast(e.message, true));
  loadCopy();
};
$("copy-stop").onclick = async () => {
  await api("/api/gallery-studios/copy", { method: "POST", body: { action: "stop" } }).catch((e) => toast(e.message, true));
  loadCopy();
};

// ---------------------------------------------------------------- wiring
let typing;
$("q").oninput = () => { clearTimeout(typing); typing = setTimeout(() => { shown = STEP; render(); }, 200); };
$("show").onchange = () => { shown = STEP; render(); };
$("more").onclick = () => { shown += STEP; render(); };
$("refresh").onclick = () => { load(true); loadCopy(); };
load();
loadCopy();
