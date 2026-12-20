// Want to Read (/library/want): your queue of galleries to read next, in your order (app/lists.py).
// A card's cover opens the reader; × takes it off; ⇅ Reorder puts the queue in order.
let settings = {}, queue = null;

function card(g, n) {
  const remove = el("button", { type: "button", class: "lib-shelf-x", title: "Take off Want to Read",
    "aria-label": "Take off Want to Read", onclick: (e) => { e.preventDefault(); e.stopPropagation(); takeOff(g, n); } }, "×");
  return galleryCard({ ...g, want: null }, { ratingSystem: settings.rating_system, coverHref: `/read/${g.id}`, corner: remove,
    meta: [`#${n + 1}`, g.circle || g.studio?.name, `${fmt(g.pages)} ${g.pages === 1 ? "page" : "pages"}`].filter(Boolean).join(" · ") });
}

async function takeOff(g, n) {
  try { await api("/api/want/remove", { method: "POST", body: { gallery_ids: [g.id] } }); } catch (e) { toast(e.message, true); return; }
  await load();
  toast("Taken off Want to Read", false, { label: "Undo", run: async () => {
    try { await api("/api/want/add", { method: "POST", body: { gallery_ids: [g.id], at: n } }); await load(); }
    catch (e) { toast(e.message, true); }
  } });
}

async function load() {
  try { queue = await api("/api/want"); } catch (e) { toast(e.message, true); return; }
  $("grid").replaceChildren(...queue.items.map(card));
  $("summary").textContent = queue.count ? `${fmt(queue.count)} ${queue.count === 1 ? "gallery" : "galleries"}` : "";
  $("empty").hidden = queue.count > 0;
  $("reorder").hidden = queue.count < 2;
}

// ⇅ Reorder: the queue as rows (drag, or ↑ ↓; × takes one off), saved together.
function startReorder() {
  let rows = queue.items.map((g) => ({ id: g.id, name: g.name, cover: g.cover_id }));
  const list = el("ol", { class: "series-parts" });
  let dragged = null;
  const draw = () => list.replaceChildren(...rows.map((r, i) => {
    const li = el("li", { class: "series-part", draggable: "true",
      ondragstart: (e) => { dragged = r; li.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; },
      ondragend: () => { dragged = null; draw(); },
      ondragover: (e) => {
        e.preventDefault();
        if (!dragged || dragged === r) return;
        // (Takes the place of the row it's over: before it going up, after it going down.)
        const from = rows.indexOf(dragged), to = rows.indexOf(r);
        rows.splice(from, 1);
        rows.splice(to, 0, dragged);
        draw();
        list.children[rows.indexOf(dragged)]?.classList.add("dragging");
      } },
      el("span", { class: "grip", title: "Drag to move" }, "⋮⋮"),
      el("span", { class: "muted small" }, `#${i + 1}`),
      el("img", { src: r.cover ? imageUrl(r.cover, "thumbnail") : "", alt: "" }),
      el("span", { class: "name", title: r.name }, r.name),
      el("button", { type: "button", title: "First", disabled: i === 0, onclick: () => { rows.unshift(rows.splice(i, 1)[0]); draw(); } }, "⤒"),
      el("button", { type: "button", title: "Move up", disabled: i === 0, onclick: () => { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↑"),
      el("button", { type: "button", title: "Move down", disabled: i === rows.length - 1, onclick: () => { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); draw(); } }, "↓"),
      el("button", { type: "button", title: "Take it off the queue", onclick: () => { rows = rows.filter((x) => x !== r); draw(); } }, "×"));
    return li;
  }));
  const stop = () => { $("order-form").hidden = true; $("order-form").replaceChildren(); $("grid").hidden = false; $("reorder").disabled = false; };
  const save = el("button", { type: "button", class: "primary", onclick: async () => {
    save.disabled = true;
    try { await api("/api/want/order", { method: "POST", body: { gallery_ids: rows.map((r) => r.id) } }); }
    catch (e) { save.disabled = false; toast(e.message, true); return; }
    stop();
    await load();
    toast("Saved");
  } }, "Save");
  $("order-form").replaceChildren(
    el("div", { class: "series-field" }, el("span", {}, "The queue ", el("span", { class: "muted small" }, "(drag or ↑ ↓; ⤒ puts one first)")), list),
    el("div", { class: "row" }, save, el("button", { type: "button", onclick: stop }, "Cancel")));
  draw();
  $("grid").hidden = true;
  $("order-form").hidden = false;
  $("reorder").disabled = true;
}

async function init() {
  settings = await loadSettings().catch(() => ({}));
  for (const b of $("views").querySelectorAll("button[data-href]")) b.onclick = () => { location.href = b.dataset.href; };
  sizeSlider({ slider: $("zoom"), smaller: $("zoom-out"), larger: $("zoom-in"), grid: $("grid"),
               storageKey: "library-cover-size", fallback: 170 });
  $("reorder").onclick = startReorder;
  await load();
}
init();
