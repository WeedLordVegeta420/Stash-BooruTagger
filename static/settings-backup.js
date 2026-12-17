"use strict";
// Settings → Backup: make, download, delete and restore backups of the app's own data, and ask Stash
// to back up its database. (Uses api, toast and load from settings.js.) The folder and schedule are
// ordinary settings, saved with the form.

const KIND_LABEL = { manual: "Made by hand", auto: "Automatic", "before-restore": "Before a restore", upload: "Uploaded" };
let backupData = null;
let pollTimer = null;
let watching = null; // what we're waiting on: "backup" | "restore"

const bytes = (n) => n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} GB` : n >= 1 << 20 ? `${Math.round(n / (1 << 20))} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
const when = (ts) => new Date(ts * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function mk(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) e[k] = v;
    else if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...children.filter((c) => c != null));
  return e;
}

function renderBackups() {
  const d = backupData;
  const st = d.state;
  const busy = !!st.running;
  $("backup-now").disabled = busy;
  $("backup-upload").disabled = busy || !$("backup-file").files.length;
  $("backup-state").textContent = busy
    ? `${st.running === "restore" ? "Restoring" : "Backing up"}: ${st.step}…`
    : st.error ? st.error : `Folder: ${d.folder}`;
  $("backup-state").classList.toggle("err-text", !busy && !!st.error);
  $("backup-list").replaceChildren(...(d.backups.length ? d.backups.map((b) => mk("div", { class: "backup-item" },
    mk("div", {}, mk("div", {}, when(b.created)), mk("div", { class: "muted small" }, `${KIND_LABEL[b.kind] || b.kind} · ${b.name}`)),
    mk("div", { class: "muted small" }, bytes(b.size)),
    mk("div", { class: "backup-acts" },
      mk("a", { class: "button", href: `/api/backup/file/${encodeURIComponent(b.name)}`, download: b.name, title: "Download this backup" }, "Download"),
      mk("button", { type: "button", disabled: busy, title: "Replace the settings and database with this backup's", onclick: () => restoreFrom(b) }, "Restore"),
      mk("button", { type: "button", disabled: busy, title: "Delete this backup file", onclick: () => removeBackup(b) }, "Delete"))))
    : [mk("p", { class: "muted small" }, "No backups yet.")]));
  const next = d.next_auto;
  $("backup-next").textContent = next == null ? "" : next * 1000 <= Date.now() ? "The next automatic backup starts in a few minutes." : `Next automatic backup: ${when(next)}.`;
}

async function refreshBackups() {
  try {
    backupData = await api("/api/backup");
  } catch (e) {
    $("backup-state").textContent = e.message;
    return;
  }
  renderBackups();
  const st = backupData.state;
  clearTimeout(pollTimer);
  if (st.running) {
    watching = st.running;
    pollTimer = setTimeout(refreshBackups, 1500);
  } else if (watching) {
    const was = watching;
    watching = null;
    if (st.error) toast(st.error, true);
    else if (was === "restore") {
      toast("Restored. What it replaced was backed up first.");
      await load(); // (the restored settings)
    } else if (st.result) toast(`Backed up (${bytes(st.result.size)})`);
  }
}

async function backupNow() {
  try {
    backupData = await api("/api/backup", { method: "POST" });
  } catch (e) { toast(e.message, true); return; }
  watching = "backup";
  refreshBackups();
}

async function restoreFrom(b) {
  if (!confirm(`Restore the backup from ${when(b.created)}?\n\nThis replaces these settings and the app's database `
    + "(saved predictions, batch jobs, reading history). What it replaces is backed up first.")) return;
  try {
    backupData = await api(`/api/backup/restore/${encodeURIComponent(b.name)}`, { method: "POST" });
  } catch (e) { toast(e.message, true); return; }
  watching = "restore";
  refreshBackups();
}

async function removeBackup(b) {
  if (!confirm(`Delete the backup from ${when(b.created)} (${bytes(b.size)})?`)) return;
  try {
    backupData = await api(`/api/backup/file/${encodeURIComponent(b.name)}`, { method: "DELETE" });
  } catch (e) { toast(e.message, true); return; }
  renderBackups();
}

async function restoreFromFile() {
  const file = $("backup-file").files[0];
  if (!file) return;
  if (!confirm(`Restore from ${file.name} (${bytes(file.size)})?\n\nThis replaces these settings and the app's database. `
    + "What it replaces is backed up first.")) return;
  $("backup-upload").disabled = true;
  $("backup-state").textContent = `Sending ${file.name}…`;
  try {
    // The file as it is (it can be gigabytes): the server streams it to disk.
    const r = await fetch("/api/backup/upload", { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
    backupData = body;
  } catch (e) {
    toast(e.message, true);
    refreshBackups();
    return;
  }
  $("backup-file").value = "";
  watching = "restore";
  refreshBackups();
}

async function backupStash() {
  if (!confirm("Ask Stash to back up its database now? Stash saves it in its own backup folder.")) return;
  $("backup-stash").disabled = true;
  $("backup-stash-state").textContent = "Stash is backing up…";
  try {
    const r = await api("/api/backup/stash", { method: "POST" });
    $("backup-stash-state").textContent = r.result ? `Done: ${r.result}` : "Done.";
    toast("Stash backed up its database");
  } catch (e) {
    $("backup-stash-state").textContent = e.message;
    toast(e.message, true);
  } finally {
    $("backup-stash").disabled = false;
  }
}

$("backup-now").onclick = backupNow;
$("backup-upload").onclick = restoreFromFile;
$("backup-file").onchange = () => renderBackups();
$("backup-stash").onclick = backupStash;
refreshBackups();
