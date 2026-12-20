"""Keeping new images tagged: a background check for images added to Stash since the last time.

Stash numbers images in the order they're added and never reuses a number, so "new" is simply
"an id above the mark": the highest id an automatic job has covered (when this is turned on, the
newest image then, so only images added from then on count). Every keep_tagged_every minutes the
checker asks Stash for images above the mark. Stash adds them in bursts while it scans, so once
some have arrived it looks again after keep_tagged_quiet minutes, and when nothing more has
arrived in that time it makes one ordinary writing batch job (origin "auto") for the ids between
the mark and the newest, and moves the mark there. The job uses the model in Settings and the
batch rules' defaults; uncertain images go to the review queue as in any job. When it's done, a
gallery job copies tags up to those images' galleries (only adds).

It stays out of the way: no new job while an automatic one is unfinished (waiting, running or
paused), checks only (no jobs) outside the time window, and an automatic job running when the
window closes is paused and resumed when it opens again (unless you paused it yourself, or
resumed it by hand in between). Pausing this (the Dashboard's switch) stops the checks and keeps
the mark, so it catches up when resumed; turning it off in Settings and on again starts afresh.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict

from . import batch, db, gallerytags
from .config import Settings, get_settings
from .stash import StashClient

log = logging.getLogger("boorutagger")
TICK_SECONDS = 30
UNFINISHED = ("pending", "running", "paused", "undo_pending", "undoing")

# app_state keys
MARK = "keep_tagged.mark"            # highest image id covered
PAUSED = "keep_tagged.paused"        # "1": the Dashboard's Pause
NEWEST = "keep_tagged.newest"        # newest new image seen at the last check
WAITING = "keep_tagged.waiting"      # how many new images then
CHANGED = "keep_tagged.changed"      # when the newest last changed (for the quiet time)
CHECKED = "keep_tagged.checked"      # when Stash was last asked
NEXT = "keep_tagged.next"            # when to ask next
ERROR = "keep_tagged.error"          # the last check's problem, if it failed
WINDOW_PAUSED = "keep_tagged.window_paused"  # JSON ids of automatic jobs paused because the window closed
RESUME = "keep_tagged.resume"        # JSON ids of automatic jobs a server stop interrupted


# ---- state --------------------------------------------------------------------------------
def _get(key: str, default=None):
    row = db.conn().execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def _set(key: str, value) -> None:
    if value is None:
        db.conn().execute("DELETE FROM app_state WHERE key = ?", (key,))
    else:
        db.conn().execute("INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                          (key, json.dumps(value)))


def restart() -> None:
    """Start afresh (turned on in Settings): only images added from now on count."""
    for key in (MARK, NEWEST, WAITING, CHANGED, CHECKED, NEXT, ERROR):
        _set(key, None)
    checker.wake()


def set_paused(paused: bool) -> None:
    _set(PAUSED, True if paused else None)
    if not paused:
        _set(NEXT, None)  # look straight away
    checker.wake()


# ---- the time window --------------------------------------------------------------------------
def _minutes(hhmm: str) -> int | None:
    try:
        h, m = (int(x) for x in hhmm.strip().split(":"))
    except (ValueError, AttributeError):
        return None
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None


def valid_time(hhmm: str) -> bool:
    return hhmm == "" or _minutes(hhmm) is not None


def in_window(s: Settings, now: float) -> bool:
    start, end = _minutes(s.keep_tagged_from), _minutes(s.keep_tagged_until)
    if start is None or end is None or start == end:
        return True  # (no window: any time)
    t = time.localtime(now)
    at = t.tm_hour * 60 + t.tm_min
    return start <= at < end if start < end else (at >= start or at < end)  # (overnight: 23:00-07:00)


# ---- jobs ---------------------------------------------------------------------------------------
def _auto_jobs(statuses: tuple[str, ...], kind: str = "images") -> list[dict]:
    marks = ",".join("?" * len(statuses))
    return [dict(r) for r in db.conn().execute(
        f"SELECT id, status, applied, stats_json FROM jobs WHERE origin = 'auto' AND kind = ? AND status IN ({marks}) ORDER BY id",
        (kind, *statuses))]


def note_interrupted() -> None:
    """At startup, before the runner pauses the jobs a server stop interrupted: automatic ones are
    resumed (within the window) rather than left paused."""
    ids = [j["id"] for j in _auto_jobs(("running",))]
    if ids:
        _set(RESUME, sorted(set(_get(RESUME, [])) | set(ids)))


def _window(inside: bool) -> None:
    """Pause automatic tagging outside the window, and resume what was paused for it inside."""
    if inside:
        for job_id in _get(WINDOW_PAUSED, []) + _get(RESUME, []):
            job = batch.job_row(job_id)
            if job and job["status"] == "paused":
                batch.set_status(job_id, "resume")
        _set(WINDOW_PAUSED, None)
        _set(RESUME, None)
        return
    paused = _get(WINDOW_PAUSED, [])
    for job in _auto_jobs(("pending", "running")):
        if job["id"] not in paused:  # (once per closing: resumed by hand, it's left to run)
            batch.set_status(job["id"], "pause")
            paused.append(job["id"])
    _set(WINDOW_PAUSED, paused or None)


def _follow_up() -> None:
    """Copy tags, then performers, up to the galleries of each finished automatic job's images (once
    per job)."""
    for job in _auto_jobs(("done",)):
        stats = json.loads(job["stats_json"] or "{}")
        if "gallery_job" in stats:
            continue
        gallery_job = performer_job = 0
        if job["applied"]:
            try:
                gallery_job = gallerytags.create_job("apply", "job", {"job": job["id"]}, {}, None)
                performer_job = gallerytags.create_job("apply", "job", {"job": job["id"]},
                                                       {"tags": False, "performers": True}, None)
                db.conn().execute("UPDATE jobs SET origin = 'auto' WHERE id IN (?, ?)", (gallery_job, performer_job))
            except ValueError as e:
                log.warning("Keeping images tagged: no gallery job for job #%s: %s", job["id"], e)
        stats["gallery_job"], stats["gallery_performer_job"] = gallery_job, performer_job
        db.conn().execute("UPDATE jobs SET stats_json = ? WHERE id = ?", (json.dumps(stats), job["id"]))


def _start_job(s: Settings, after: int, upto: int) -> int:
    return batch.create_job("auto_review", "unmarked" if s.marker_tag else "all", "", s.model,
                            asdict(batch.Rules.defaults(s)), None, after=after, upto=upto, origin="auto")


# ---- one check ----------------------------------------------------------------------------------
def tick(now: float | None = None, client_factory=StashClient) -> None:
    s = get_settings()
    if not s.keep_tagged:
        return
    now = time.time() if now is None else now
    inside = in_window(s, now)
    _follow_up()
    _window(inside)
    if _get(PAUSED) or now < (_get(NEXT) or 0):
        return
    every, quiet = max(1, s.keep_tagged_every) * 60, max(0, s.keep_tagged_quiet) * 60
    client = client_factory(s)
    try:
        mark = _get(MARK)
        if mark is None:  # turned on: from now on
            _, newest = client.newest_images_above(0)
            _set(MARK, newest or 0)
            _set(CHECKED, now)
            _set(NEXT, now + every)
            return
        count, newest = client.newest_images_above(mark)
    except Exception as e:  # noqa: BLE001 - Stash down or the like: try again next time
        _set(ERROR, f"{type(e).__name__}: {e}")
        _set(NEXT, now + every)
        return
    finally:
        client.close()
    _set(ERROR, None)
    _set(CHECKED, now)
    _set(WAITING, count)
    if not count:
        _set(NEWEST, None)
        _set(NEXT, now + every)
        return
    if newest != _get(NEWEST):  # still arriving: look again after the quiet time
        _set(NEWEST, newest)
        _set(CHANGED, now)
        _set(NEXT, now + min(quiet, every) if quiet else now)
        if quiet:
            return
    if now - (_get(CHANGED) or 0) < quiet:
        _set(NEXT, (_get(CHANGED) or 0) + quiet)
        return
    if not inside or _auto_jobs(UNFINISHED):
        _set(NEXT, now + every)
        return
    try:
        _start_job(s, mark, newest)
    except Exception as e:  # noqa: BLE001
        _set(ERROR, f"Couldn't start a job: {e}")
        _set(NEXT, now + every)
        return
    _set(MARK, newest)
    _set(NEWEST, None)
    _set(WAITING, 0)
    _set(NEXT, now + every)


def status() -> dict:
    s = get_settings()
    now = time.time()
    open_job = (_auto_jobs(UNFINISHED) or [None])[0]
    week = db.conn().execute(
        "SELECT COALESCE(SUM(applied), 0), COALESCE(SUM(queued), 0), COUNT(*) FROM jobs "
        "WHERE origin = 'auto' AND kind = 'images' AND mode != 'dry_run' AND status != 'undone' AND created > ?",
        (now - 7 * 86400,)).fetchone()
    return {"enabled": s.keep_tagged, "paused": bool(_get(PAUSED)), "in_window": in_window(s, now),
            "window": [s.keep_tagged_from, s.keep_tagged_until] if s.keep_tagged_from and s.keep_tagged_until else None,
            "checked": _get(CHECKED), "next": _get(NEXT), "error": _get(ERROR), "waiting": _get(WAITING, 0),
            "job": {"id": open_job["id"], "status": open_job["status"]} if open_job else None,
            "week": {"tagged": week[0], "queued": week[1], "jobs": week[2]}}


# ---- the thread ---------------------------------------------------------------------------------
class Checker:
    def __init__(self):
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="keep-tagged", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while True:
            try:
                tick()
            except Exception:  # noqa: BLE001 - never let the checker die
                log.exception("Keeping images tagged: check failed")
            self._wake.wait(TICK_SECONDS)
            self._wake.clear()


checker = Checker()
