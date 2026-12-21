"""Settings → Storage: what takes room in the app's database, trimming the plans of finished jobs,
and compacting the file.

A plan is what a tagging job decided for one image: the tags, performers and new ones with their
scores. The job's results page shows them, and the review queue uses those still waiting. Once a job
has finished, the plans of its applied, skipped and undone images (and of images already reviewed) are only
history: Undo job uses the IDs the job added, kept separately. So TRIM_DAYS after a tagging job
finished, those plans are dropped (each image's status and reasons stay). Never trimmed: images
still waiting for review, jobs that are paused or still running, and the other kinds of jobs (a
rating job's Undo needs its plans).

SQLite reuses the room a trim frees, so the file stops growing, but it only gets smaller when it is
compacted (VACUUM: a rewrite of the whole file, about half a minute a GB). Meanwhile no job starts,
and other writes wait for it.
"""
import logging
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from . import db
from .config import get_settings

log = logging.getLogger("boorutagger.storage")

FINISHED = ("done", "cancelled", "failed", "undone")
CHUNK = 20000              # plans dropped a transaction (so other writes never wait long)
CHECK_SECONDS = 6 * 3600   # how often the automatic trim looks for jobs old enough
BREAKDOWN_SECONDS = 60     # the breakdown is reused this long (it reads every row: seconds)

_TRIMMABLE = "(status IN ('applied', 'skipped', 'undone') OR (status = 'queued' AND reviewed IS NOT NULL))"

_lock = threading.Lock()
_state = {"compacting": False, "trimming": False, "step": "", "error": None, "last": None}
_cache: dict = {}


def busy() -> bool:
    """While compacting, no job starts (batch.Runner waits)."""
    return _state["compacting"]


def _jobs(days: float | None) -> list[dict]:
    """Finished tagging jobs whose plans may be trimmed: ended at least `days` ago (None: any)."""
    since = time.time() - days * 86400 if days is not None else None
    rows = db.conn().execute(
        f"""SELECT id, updated, stats_json FROM jobs WHERE kind = 'images' AND status IN ({",".join("?" * len(FINISHED))})
            {"AND updated <= ?" if since is not None else ""} ORDER BY id""",
        (*FINISHED, *([since] if since is not None else []))).fetchall()
    return [dict(r) for r in rows]


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def breakdown(fresh: bool = False) -> dict:
    """Sizes: the database file and its parts that grow (stored predictions by model, job plans by
    whether they can be trimmed), the room a compact would give back, the similarity index and
    backups. Sizes inside the file are the stored bytes (the file adds index and page overhead)."""
    if not fresh and _cache.get("at", 0) > time.time() - BREAKDOWN_SECONDS:
        return _cache["data"]
    from . import backup, similar
    c = db.conn()
    page = c.execute("PRAGMA page_size").fetchone()[0]
    file_size = sum(_size(db.DB_PATH.with_name(db.DB_PATH.name + x)) for x in ("", "-wal"))
    models = [{"model": m, "images": n, "bytes": b or 0} for m, n, b in c.execute(
        "SELECT model, COUNT(*), SUM(LENGTH(data)) FROM predictions GROUP BY model ORDER BY 3 DESC")]
    current = get_settings().model
    for m in models:
        m["current"] = m["model"] == current
    plans = {"waiting": [0, 0], "finished": [0, 0], "trimmed": [0, 0], "other": [0, 0]}
    jobs = _jobs(None)
    finished = {j["id"] for j in jobs}
    was_trimmed = {j["id"] for j in jobs if '"plans_trimmed"' in (j["stats_json"] or "")}
    for job_id, status, reviewed, has, n, b in c.execute(
            """SELECT job_id, status, reviewed IS NOT NULL, plan IS NOT NULL, COUNT(*), SUM(LENGTH(plan))
               FROM job_items GROUP BY job_id, status, reviewed IS NOT NULL, plan IS NOT NULL"""):
        if status == "queued" and not reviewed:
            key = "waiting"
        elif not has:
            key = "trimmed" if job_id in was_trimmed and status != "failed" else "other"
        elif job_id in finished and (status in ("applied", "skipped", "undone") or (status == "queued" and reviewed)):
            key = "finished"
        else:
            key = "other"   # paused or running jobs, other kinds of jobs, failed images
        plans[key][0] += n
        plans[key][1] += b or 0
    days = get_settings().trim_plans_days
    due = len([j for j in _jobs(days) if _untrimmed(j["id"])]) if days else 0
    data = {
        "file": file_size,
        "free": c.execute("PRAGMA freelist_count").fetchone()[0] * page,
        "predictions": models,
        "plans": {k: {"items": v[0], "bytes": v[1]} for k, v in plans.items()},
        "jobs_due": due,
        "similar_index": _size(similar.INDEX_HOME),
        "backups": _size(backup.folder()),
        "disk_free": shutil.disk_usage(db.DB_PATH.parent).free,
        "trim_days": days,
        "at": time.time(),
    }
    _cache.update(at=time.time(), data=data)
    return data


def _untrimmed(job_id: int) -> bool:
    return db.conn().execute(
        f"SELECT 1 FROM job_items WHERE job_id = ? AND plan IS NOT NULL AND {_TRIMMABLE} LIMIT 1", (job_id,)).fetchone() is not None


def trim(days: float | None) -> dict:
    """Drop the plans of finished tagging jobs that ended at least `days` ago (None: every finished
    one). A job keeps a note of when (stats plans_trimmed), for its results page."""
    if not _lock.acquire(blocking=False):
        raise RuntimeError("The database is busy being trimmed or compacted")
    try:
        _state.update(trimming=True, error=None)
        c = db.conn()
        jobs = trimmed = 0
        for job in _jobs(days):
            n_job = 0
            while True:
                n = c.execute(
                    f"""UPDATE job_items SET plan = NULL WHERE rowid IN (SELECT rowid FROM job_items
                        WHERE job_id = ? AND plan IS NOT NULL AND {_TRIMMABLE} LIMIT ?)""", (job["id"], CHUNK)).rowcount
                n_job += n
                if n < CHUNK:
                    break
            if n_job:
                c.execute("UPDATE jobs SET stats_json = json_set(COALESCE(stats_json, '{}'), '$.plans_trimmed', ?) WHERE id = ?",
                          (time.time(), job["id"]))
                jobs += 1
                trimmed += n_job
        if trimmed:
            log.info("Trimmed the plans of %d images in %d finished jobs.", trimmed, jobs)
        _state["last"] = {"at": time.time(), "jobs": jobs, "items": trimmed}
        _cache.clear()
        return {"jobs": jobs, "items": trimmed}
    finally:
        _state["trimming"] = False
        _lock.release()


def compact() -> None:
    """Rewrite the database file without its unused room (in a background thread)."""
    running = db.conn().execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running', 'pending', 'undo_pending', 'undoing')").fetchone()[0]
    if running:
        raise RuntimeError("A job is running: compact when it has finished (or pause it)")
    size = db.DB_PATH.stat().st_size
    if shutil.disk_usage(db.DB_PATH.parent).free < size + (200 << 20):
        raise RuntimeError(f"Compacting needs about {size / 1e9:.1f} GB of free disk space next to the database")
    if not _lock.acquire(blocking=False):
        raise RuntimeError("The database is busy being trimmed or compacted")
    _state.update(compacting=True, step="Starting", error=None)
    threading.Thread(target=_compact, args=(size,), name="db-compact", daemon=True).start()


def _compact(before: int) -> None:
    started = time.time()
    c = None
    try:
        c = sqlite3.connect(db.DB_PATH, timeout=120, isolation_level=None)
        _state["step"] = "Compacting"
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("VACUUM")
        _state["step"] = "Finishing"
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after = db.DB_PATH.stat().st_size
        _state["last_compact"] = {"at": time.time(), "before": before, "after": after, "seconds": time.time() - started}
        log.warning("Database compacted in %d s: %.0f MB -> %.0f MB.", time.time() - started, before / 1e6, after / 1e6)
    except Exception as e:  # noqa: BLE001 - the database is unchanged when VACUUM fails
        _state["error"] = f"Compacting didn't finish: {e}"
        log.error("Compacting the database didn't finish: %s", e)
    finally:
        if c is not None:
            c.close()
        _state.update(compacting=False, step="")
        _cache.clear()
        _lock.release()
        from . import batch
        batch.runner.wake()


def state() -> dict:
    return {k: v for k, v in _state.items()}


class Trimmer:
    """Trims the plans of jobs finished trim_plans_days ago (checked every CHECK_SECONDS)."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="plan-trim", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(120):  # (not right at start)
            try:
                days = get_settings().trim_plans_days
                if days and not busy():
                    trim(days)
            except Exception as e:  # noqa: BLE001 - try again next time
                log.warning("Trimming old job plans didn't finish: %s", e)
            self._stop.wait(CHECK_SECONDS)

    def stop(self) -> None:
        self._stop.set()


trimmer = Trimmer()

