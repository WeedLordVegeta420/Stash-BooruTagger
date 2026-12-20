// Series: every series (/library/series, a view of the Galleries tab), or one series
// (/library/series/{id}): its parts in order, Continue, and ✎ Edit (name, description, cover, parts
// and their order). Series are the app's own (app/lists.py): Stash's Groups hold only scenes.
const seriesId = (location.pathname.match(/^\/library\/series\/([^/]+)/) || [])[1] || null;
let settings = {}, series = null;

// ---------------------------------------------------------------- every series
let searchTimer;
async function loadList() {
  let all;
  try {
    all = await api("/api/lists?" + new URLSearchParams({ kind: "series", q: $("q").value.trim() }));
  } catch (e) { toast(e.message, true); return; }
  $("series-grid").replaceChildren(...all.map(seriesCard));
  $("summary").textContent = all.length ? `${fmt(all.length)} series` : "";
  $("list-empty").hidden = !!all.length;
  $("list-empty").textContent = $("q").value.trim() ? "No series by that name."
    : "No series yet. Start one with + New series, or from a gallery's page (✎ Edit → Series).";
}

async function newSeries() {
  const name = el("input", { type: "text", placeholder: "e.g. the story's title" });
  const about = el("textarea", { rows: 3, placeholder: "What it's about (optional)" });
  const go = await askDialog("New series", [
    el("label", { class: "series-field" }, "Name", name),
    el("label", { class: "series-field" }, "Description", about),
    el("p", { class: "muted small" }, "Then add its parts, in order, with ✎ Edit, or from each gallery's page.")],
    [{ label: "Create", value: "make", class: "primary" }, { label: "Cancel", value: null }]);
  if (go !== "make") return;
  try {
    const s = await api("/api/lists", { method: "POST", body: { kind: "series", name: name.value, description: about.value } });
    location.href = `/library/series/${s.id}?edit=1`;
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- one series
function readHref(c) { return `/read/${c.id}`; }

function render() {
  const s = series;
  document.title = `${s.name} · Series · Stash BooruTagger`;
  $("title").textContent = s.name;
  $("name").textContent = s.name;
  $("summary").textContent = "";
  $("cover").src = s.cover_image ? imageUrl(s.cover_image, "thumbnail") : "";
  $("cover").hidden = !s.cover_image;
  const facts = [["Parts", fmt(s.count)],
    ["Read", s.count ? `${fmt(s.read)} of ${fmt(s.count)}` + (s.finished ? ` (${fmt(s.finished)} finished)` : "") : "—"]];
  $("facts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
  $("details").textContent = s.description || "";
  $("details").hidden = !s.description;
  const c = s.continue, first = s.items[0];
  const go = c || first;
  $("continue").hidden = !go;
  if (go) {
    $("continue").href = readHref(go);
    $("continue").textContent = c ? `${c.started ? "Continue" : s.read ? "Next" : "Start"} · Part ${c.part}` : "Read again · Part 1";
    $("continue").title = go.name;
    $("cover-link").href = readHref(go);
  }
  $("parts-count").textContent = s.count ? `(${fmt(s.count)})` : "";
  $("parts").replaceChildren(...s.items.map((g) => galleryCard(g, { ratingSystem: settings.rating_system,
    meta: [`Part ${g.part}`, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].join(" · ") })));
  $("parts-empty").hidden = !!s.count;
  $("top").hidden = false;
  $("parts-section").hidden = false;
}

async function loadSeries() {
  try {
    series = await api(`/api/lists/${seriesId}`);
  } catch (e) {
    $("error").textContent = e.message.includes("404") || /No such/.test(e.message) ? "This series no longer exists." : e.message;
    $("error").hidden = false;
    return;
  }
  if (series.kind !== "series") { location.replace("/library/series"); return; }
  render();
}

// ✎ Edit: name, description, and the parts (drag or ↑↓ to order, × to take out, Cover to show it,
// and a search to add galleries at the end). One Save writes it all.
function startEdit() {
  const s = series;
  let rows = s.items.map((g) => ({ id: g.id, name: g.name, cover: g.cover_id, pages: g.pages }));
  let cover = s.cover_id && rows.some((r) => r.id === s.cover_id) ? s.cover_id : null;
  const name = el("input", { type: "text", value: s.name });
  const about = el("textarea", { rows: 3 });
  about.value = s.description || "";
  const list = el("ol", { class: "series-parts" });
  const addBox = el("div", { class: "entry-editor" });
  let dragged = null;
  const draw = () => {
    list.replaceChildren(...rows.map((r, i) => {
      const li = el("li", { class: "series-part", draggable: "true",
        ondragstart: (e) => { dragged = r; li.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; },
        ondragend: () => { dragged = null; draw(); },
        ondragover: (e) => {
          e.preventDefault();
          if (!dragged || dragged === r) return;
          const from = rows.indexOf(dragged), to = rows.indexOf(r);
          rows.splice(from, 1);
          rows.splice(to, 0, dragged);
          draw();
          list.children[rows.indexOf(dragged)]?.classList.add("dragging");
        } },
        el("span", { class: "grip", title: "Drag to move" }, "⋮⋮"),
        el("span", { class: "muted small" }, `Part ${i + 1}`),
        r.cover ? el("img", { src: imageUrl(r.cover, "thumbnail"), alt: "" }) : el("img", { alt: "" }),
        el("span", { class: "name", title: r.name }, r.name, r.new ? el("span", { class: "muted small" }, " (new)") : null),
        el("label", { class: "inline small", title: "Show this part's cover for the series" },
          el("input", { type: "radio", name: "series-cover", checked: cover === r.id || (!cover && i === 0),
            onchange: () => { cover = r.id; } }), " Cover"),
        el("button", { type: "button", title: "Move up", disabled: i === 0, onclick: () => { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↑"),
        el("button", { type: "button", title: "Move down", disabled: i === rows.length - 1, onclick: () => { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↓"),
        el("button", { type: "button", title: "Take it out of the series (it stays in Stash)", onclick: () => {
          rows = rows.filter((x) => x !== r);
          if (cover === r.id) cover = null;
          draw();
        } }, "×"));
      return li;
    }));
    makeAdder();
  };
  const makeAdder = () => {
    const picker = entryEditor(addBox, { items: [], search: "/api/galleries/search", kind: "gallery", create: false,
      exclude: rows.map((r) => r.id), onChange: () => {
        for (const g of picker.get()) if (!rows.some((r) => r.id === g.id)) rows.push({ id: g.id, name: g.name, new: true });
        draw();
        addBox.querySelector("input")?.focus();
      } });
  };
  const save = el("button", { type: "button", class: "primary" }, "Save");
  const cancel = el("button", { type: "button" }, "Cancel");
  const stop = () => { $("edit-form").hidden = true; $("edit-form").replaceChildren(); $("view").hidden = false; $("parts-section").hidden = false; };
  cancel.onclick = stop;
  save.onclick = async () => {
    save.disabled = true;
    try {
      const fresh = rows.filter((r) => r.new).map((r) => r.id);
      if (fresh.length) {
        const moving = [];
        for (const id of fresh) {
          const at = await api(`/api/library/gallery/${id}/series`).catch(() => null);
          if (at && String(at.id) !== String(s.id)) moving.push(`${rows.find((r) => r.id === id).name} (now in ${at.name})`);
        }
        if (moving.length && !confirm(`A gallery is in one series at a time. Move these here?\n\n${moving.join("\n")}`)) { save.disabled = false; return; }
        await api(`/api/lists/${s.id}/add`, { method: "POST", body: { gallery_ids: fresh } });
      }
      series = await api(`/api/lists/${s.id}/edit`, { method: "POST", body: {
        name: name.value, description: about.value, order: rows.map((r) => r.id),
        ...(cover && rows.some((r) => r.id === cover) ? { cover_id: cover } : { clear_cover: true }) } });
      stop();
      render();
      toast("Saved");
    } catch (e) { save.disabled = false; toast(e.message, true); }
  };
  $("edit-form").replaceChildren(
    el("label", { class: "series-field" }, "Name", name),
    el("label", { class: "series-field" }, "Description", about),
    el("div", { class: "series-field" }, el("span", {}, "Parts ", el("span", { class: "muted small" }, "(drag or ↑↓ to put them in order)")), list),
    el("label", { class: "series-field" }, "Add a gallery ", el("span", { class: "muted small" }, "(search by title or file name; it goes at the end)"), addBox),
    el("div", { class: "row" }, save, cancel));
  draw();
  $("view").hidden = true;
  $("parts-section").hidden = true;
  $("edit-form").hidden = false;
  name.focus();
}

async function deleteSeries() {
  if (!confirm(`Delete the series “${series.name}”?\n\nIts ${fmt(series.count)} galleries stay in Stash and in the Library; only the series goes.`)) return;
  try {
    await api(`/api/lists/${series.id}`, { method: "DELETE" });
    location.href = "/library/series";
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- wiring
async function init() {
  settings = await loadSettings().catch(() => ({}));
  for (const b of $("views").querySelectorAll("button[data-href]")) b.onclick = () => { location.href = b.dataset.href; };
  if (!seriesId) {
    $("list-view").hidden = false;
    $("new").hidden = false;
    $("new").onclick = newSeries;
    sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("series-grid"),
                 storageKey: "library-cover-size", fallback: 170 });
    $("q").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 250); });
    await loadList();
    return;
  }
  $("views").hidden = true;
  $("back").hidden = false;
  sizeSlider({ slider: $("pzoom"), smaller: $("pzoom-out"), larger: $("pzoom-in"), grid: $("parts"),
               storageKey: "library-cover-size", fallback: 170 });
  $("edit").hidden = $("delete").hidden = false;
  $("edit").onclick = startEdit;
  $("delete").onclick = deleteSeries;
  await loadSeries();
  if (series && new URLSearchParams(location.search).get("edit")) {
    history.replaceState(null, "", location.pathname);
    startEdit();
  }
}
init();
