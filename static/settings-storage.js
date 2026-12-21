"use strict";
// Settings → Storage: what takes room in the app's database (app/storage.py), Trim now and Compact
// now. (Uses api and toast from settings.js, and bytes and mk from settings-backup.js.)
// The number of days is an ordinary setting, saved with the form.

let storageTimer = null;
let storageWas = null; // what we're waiting on: "compact"

const count = (n) => Number(n).toLocaleString();

function storageRow(label, size, note, sub = false) {
  return [mk("span", { class: sub ? "sub" : "" }, label), mk("span", { class: "num" }, size == null ? "" : size ? bytes(size) : "–"),
    mk("span", { class: "muted small" }, note || "")];
}

function renderStorage(d) {
  const st = d.state, busy = st.compacting || st.trimming;
  const p = d.plans, preds = d.predictions.reduce((s, m) => s + m.bytes, 0);
  const days = d.trim_days;
  $("storage-sizes").replaceChildren(
    ...storageRow("Database file", d.file, d.free ? `${bytes(d.free)} of it unused (Compact now gives it back)` : ""),
    ...storageRow("Stored predictions", preds, `${count(d.predictions.reduce((s, m) => s + m.images, 0))} images`),
    ...d.predictions.map((m) => storageRow(m.model, m.bytes, `${count(m.images)} images${m.current ? " · the model in use" : ""}`, true)).flat(),
    ...storageRow("Job plans", p.waiting.bytes + p.finished.bytes + p.other.bytes, ""),
    ...storageRow("Waiting for review", p.waiting.bytes, `${count(p.waiting.items)} images (always kept)`, true),
    ...storageRow("Finished jobs", p.finished.bytes, !p.finished.items ? "nothing left to trim"
      : `${count(p.finished.items)} images: ` + (days ? `trimmed ${days} days after the job ended${d.jobs_due ? ` (${d.jobs_due} jobs due now)` : ""}` : "trimmed only with Trim now"), true),
    ...storageRow("Other jobs", p.other.bytes, "paused or running jobs, and rating and copy jobs (kept)", true),
    ...(p.trimmed.items ? storageRow("Trimmed so far", null, `${count(p.trimmed.items)} images' plans`, true) : []),
    ...storageRow("Similarity index", d.similar_index, "its own folder, next to the database"),
    ...storageRow("Backups", d.backups, "in the backup folder"),
    ...storageRow("Free disk space", d.disk_free, ""));
  $("storage-trim").disabled = busy || !p.finished.items;
  $("storage-compact").disabled = busy;
  const last = st.last_compact;
  $("storage-state").textContent = st.compacting ? `Compacting: ${st.step}…` : st.trimming ? "Trimming…"
    : st.error ? st.error
    : last ? `Last compact: ${bytes(last.before)} → ${bytes(last.after)} in ${Math.round(last.seconds)} s` : "";
  $("storage-state").classList.toggle("err-text", !busy && !!st.error);
}

async function refreshStorage(fresh = false) {
  let d;
  try { d = await api(`/api/storage${fresh ? "?fresh=true" : ""}`); }
  catch (e) { $("storage-state").textContent = e.message; return; }
  renderStorage(d);
  clearTimeout(storageTimer);
  if (d.state.compacting) {
    storageWas = "compact";
    storageTimer = setTimeout(() => refreshStorage(), 2000);
  } else if (storageWas) {
    storageWas = null;
    if (d.state.error) toast(d.state.error, true);
    else if (d.state.last_compact) toast(`Compacted: ${bytes(d.state.last_compact.before)} → ${bytes(d.state.last_compact.after)}`);
    refreshStorage(true);
  }
}

$("storage-trim").onclick = async () => {
  if (!confirm("Trim the plans of every finished tagging job now, whatever its age?\n\n"
    + "Each image's result stays and Undo job still works; the results page no longer shows the tags each image was planned. "
    + "Images waiting for review keep theirs.")) return;
  $("storage-trim").disabled = true;
  $("storage-state").textContent = "Trimming…";
  try {
    const r = await api("/api/storage/trim", { method: "POST" });
    toast(r.items ? `Trimmed the plans of ${count(r.items)} images in ${count(r.jobs)} jobs` : "Nothing to trim");
  } catch (e) { toast(e.message, true); }
  refreshStorage(true);
};

$("storage-compact").onclick = async () => {
  if (!confirm("Compact the database now?\n\nIt rewrites the whole file (about half a minute a GB). "
    + "Jobs don't start meanwhile, and the app may pause briefly when it saves something.")) return;
  try { await api("/api/storage/compact", { method: "POST" }); }
  catch (e) { toast(e.message, true); return; }
  storageWas = "compact";
  refreshStorage();
};

refreshStorage();
