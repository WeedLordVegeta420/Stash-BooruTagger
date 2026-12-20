"use strict";
// Series suggestions (app/seriesfind.py): galleries that look like the parts of one story. Each
// can be trimmed (untick), put in order (↑ ↓) and made into a series (or added to the series its
// other parts are in), or turned down ("Not a series", remembered).

const STEP = 30; // suggestions shown at a time
let data = null, shown = STEP;

async function load(refresh = false) {
  $("summary").textContent = "Looking through your galleries…";
  $("refresh").disabled = true;
  try {
    data = await api("/api/series-suggestions" + (refresh ? "?refresh=1" : ""));
  } catch (e) {
    $("summary").textContent = "";
    toast(e.message, true);
    return;
  } finally { $("refresh").disabled = false; }
  render();
}

const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many}`;
const partLabel = (p) => p == null ? "Part 1?" : p >= 999 ? "Final" : `Part ${+p.toFixed(1)}`;

function matches(s) {
  const show = $("show").value;
  if (show === "new" && s.series) return false;
  if (show === "existing" && !s.series) return false;
  if (show === "big" && s.galleries.length < 3) return false;
  // (Paths match with either slash: "Manga/Other" finds "Z:\H\Manga\Other\…".)
  const q = $("q").value.trim().toLowerCase(), qp = q.replaceAll("\\", "/");
  return !q || s.name.toLowerCase().includes(q) || (s.maker || "").toLowerCase().includes(q) ||
    s.galleries.some((x) => x.full.toLowerCase().includes(q) || (x.path || "").toLowerCase().replaceAll("\\", "/").includes(qp));
}

function render() {
  const all = data.suggestions;
  $("summary").textContent = `${plural(all.length, "suggestion", "suggestions")} among ${fmt(data.galleries)} galleries`;
  const list = all.filter(matches);
  $("shown").textContent = list.length === all.length ? "" : `${fmt(list.length)} shown`;
  $("groups").replaceChildren(...list.slice(0, shown).map(card));
  if (!list.length) $("groups").append(el("p", { class: "muted" }, all.length ? "No suggestions match." : "Nothing to suggest: no galleries look like parts of one story (or you've made them all into series)."));
  $("more").hidden = list.length <= shown;
  $("more").textContent = `Show more (${fmt(list.length - shown)} left)`;
}

function card(s) {
  const nameInput = s.series ? null : el("input", { class: "gs-new-name", value: s.name, "aria-label": "The series' name",
    title: "The new series' name (change it before making it if you like)", oninput: () => { s.name = nameInput.value; count(); } });
  // Rows in their order; a second copy of a part (the same part number again) starts unticked.
  const seen = new Set();
  let rows = s.galleries.map((x) => {
    const dup = x.part != null && seen.has(x.part);
    seen.add(x.part ?? 1);
    const box = el("input", { type: "checkbox", checked: x.in_series || !dup, disabled: x.in_series,
      "aria-label": `Include ${x.name}`, onchange: () => count() });
    return { x, box, dup };
  });
  const list = el("ol", { class: "gs-galleries ss-parts" });
  const draw = () => list.replaceChildren(...rows.map((r, i) => el("li", { class: "gs-gallery" + (r.box.checked ? "" : " off") },
    r.box,
    el("span", { class: "ss-part", title: r.x.part == null ? "No number in its name: taken for part 1" : "" }, partLabel(r.x.part)),
    r.x.cover_id ? el("img", { src: imageUrl(r.x.cover_id, "thumbnail"), alt: "", loading: "lazy" }) : el("span", { class: "gs-nocover" }),
    el("div", { class: "gs-gallery-main" },
      el("a", { href: `/library/gallery/${r.x.id}`, title: r.x.full }, r.x.full),
      el("div", { class: "muted small gs-path", title: r.x.path }, r.x.path),
      r.dup ? el("div", { class: "small ss-note" }, "The same part as another: a copy or another version?") : null,
      r.x.in_series ? el("div", { class: "small muted" }, `In ${s.series.name} already`) : null),
    el("span", { class: "muted small" }, [r.x.pages ? plural(r.x.pages, "page", "pages") : "", r.x.date || ""].filter(Boolean).join(" · ")),
    el("span", { class: "ss-move" },
      el("button", { type: "button", title: "Move up", disabled: i === 0, onclick: () => { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↑"),
      el("button", { type: "button", title: "Move down", disabled: i === rows.length - 1, onclick: () => { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↓")))));
  const chosen = () => rows.filter((r) => r.box.checked).map((r) => r.x.id);
  const fresh = () => rows.filter((r) => r.box.checked && !r.x.in_series).length;
  const makeBtn = el("button", { type: "button", class: "primary" });
  const notBtn = el("button", { type: "button", title: "Don't suggest these as a series again" }, "Not a series");
  const count = () => {
    const n = chosen().length;
    makeBtn.textContent = s.series ? `Add ${plural(fresh(), "part", "parts")} to ${s.series.name}` : `Make the series from ${plural(n, "gallery", "galleries")}`;
    makeBtn.disabled = s.series ? !fresh() : n < 2 || !(nameInput.value || "").trim();
    draw();
  };
  const head = el("div", { class: "row gs-head" },
    s.series ? [el("span", { class: "gs-badge" }, "More parts"), el("a", { class: "gs-studio", href: `/library/series/${s.series.id}` }, `▤ ${s.series.name}`)]
      : [el("span", { class: "gs-badge" }, "New series"), nameInput],
    el("span", { class: "muted small" }, [s.maker, s.language ? s.language[0].toUpperCase() + s.language.slice(1) : "",
      plural(s.galleries.length, "gallery", "galleries")].filter(Boolean).join(" · ")));
  makeBtn.onclick = async () => {
    makeBtn.disabled = notBtn.disabled = true;
    try {
      const made = await api("/api/series-suggestions/accept", { method: "POST", body: {
        name: nameInput ? nameInput.value.trim() : "", gallery_ids: chosen(), series_id: s.series?.id ?? null, key: s.key } });
      toast(s.series ? `Added to ${made.name}` : `Made the series “${made.name}”`, false,
        { label: "Open it", run: () => { location.href = `/library/series/${made.id}`; } });
      drop(s);
    } catch (e) { toast(e.message, true); count(); notBtn.disabled = false; }
  };
  notBtn.onclick = async () => {
    try { await api("/api/series-suggestions/dismiss", { method: "POST", body: { key: s.key } }); }
    catch (e) { toast(e.message, true); return; }
    const at = data.suggestions.indexOf(s);
    drop(s);
    toast(`Won't suggest “${s.series?.name || s.name}” again`, false, { label: "Undo", run: async () => {
      try { await api("/api/series-suggestions/undismiss", { method: "POST", body: { key: s.key } }); }
      catch (e) { toast(e.message, true); return; }
      data.suggestions.splice(at, 0, s);
      render();
    } });
  };
  count();
  return el("section", { class: "card gs-group" }, head, list, el("div", { class: "row" }, makeBtn, notBtn));
}

function drop(s) {
  data.suggestions = data.suggestions.filter((x) => x !== s);
  render();
}

$("refresh").onclick = () => load(true);
let typing;
$("q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(() => { shown = STEP; render(); }, 200); });
$("show").onchange = () => { shown = STEP; render(); };
$("more").onclick = () => { shown += STEP; render(); };
{
  const q = new URLSearchParams(location.search).get("q");
  if (q) $("q").value = q;
}
load();
