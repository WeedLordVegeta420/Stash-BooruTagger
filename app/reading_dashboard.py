"""The Library's Dashboard tab: Continue reading, Recently finished and reading statistics.

(The app's own Dashboard, for tagging, is app/dashboard.py.) Everything here comes from the app's
reading records (reading_progress, reading_sessions and reading_finishes in app/db.py); Stash is
only asked for the galleries' names and covers, and the studios' and performers' names and
pictures. Incognito reading is never recorded, so never counted.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

from . import db, library, people
from .config import get_settings
from .stash import StashClient

SHELF = 12        # galleries in a row (Continue reading, Recently finished)
TOP = 8           # studios, performers and reread galleries listed
RANGES = {"7d": 7, "30d": 30, "12m": 365, "all": None}
DAY = 86400


# ---- the shelves ------------------------------------------------------------------------------
def _cards(client: StashClient, rows: list, extra) -> list[dict]:
    """Gallery cards for these reading rows, in their order (galleries gone from Stash left out)."""
    ids = [r["gallery_id"] for r in rows]
    found = {g["id"]: g for g in library._by_ids(client, ids)}
    marks = library.progress(ids)
    return library.with_o(client, [{**library.summary(found[r["gallery_id"]], marks.get(r["gallery_id"])), **extra(r)}
                                   for r in rows if r["gallery_id"] in found])


def _continue_where(now: float) -> tuple[str, dict]:
    """Partway through (a first read, or a reread) and on the shelf: not taken off with × since it
    was last read, and read within the Settings' number of days (if any)."""
    days = get_settings().continue_days
    return ("""last_read IS NOT NULL AND (finished = 0 OR in_progress = 1)
               AND (shelf_hidden_at IS NULL OR shelf_hidden_at < last_read)
               AND (:cut = 0 OR last_read >= :cut)""",
            {"cut": now - days * DAY if days > 0 else 0})


def continue_reading(client: StashClient, now: float | None = None) -> dict:
    where, args = _continue_where(now or time.time())
    c = db.conn()
    rows = c.execute(f"SELECT gallery_id, last_read FROM reading_progress WHERE {where} "
                     f"ORDER BY last_read DESC LIMIT {SHELF}", args).fetchall()
    count = c.execute(f"SELECT COUNT(*) FROM reading_progress WHERE {where}", args).fetchone()[0]
    return {"count": count, "days": get_settings().continue_days,
            "items": _cards(client, rows, lambda r: {"at": r["last_read"]})}


def recently_finished(client: StashClient) -> dict:
    """The galleries finished last (each once, at its latest finish); not those being read again,
    which are on Continue reading."""
    rows = db.conn().execute(
        f"""SELECT f.gallery_id, MAX(f.at) AS at FROM reading_finishes f
            JOIN reading_progress p ON p.gallery_id = f.gallery_id
            WHERE p.finished = 1 AND p.in_progress = 0
            GROUP BY f.gallery_id ORDER BY at DESC LIMIT {SHELF}""").fetchall()
    return {"items": _cards(client, rows, lambda r: {"at": r["at"]})}


def hide(gallery_id: str, now: float | None = None) -> None:
    """Off Continue reading until it's read again (nothing else about it changes)."""
    db.conn().execute("UPDATE reading_progress SET shelf_hidden_at = ? WHERE gallery_id = ?",
                      (now or time.time(), gallery_id))


def unhide(gallery_id: str) -> None:
    db.conn().execute("UPDATE reading_progress SET shelf_hidden_at = NULL WHERE gallery_id = ?", (gallery_id,))


# ---- statistics -------------------------------------------------------------------------------
def _day(ts: float, offset: int) -> date:
    """The local date of a moment, offset seconds east of UTC (the browser's time zone)."""
    return datetime.fromtimestamp(ts + offset, timezone.utc).date()


def _midnight(d: date, offset: int) -> float:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() - offset


def _totals(c, start: float, end: float, offset: int, all_time: bool = False) -> dict:
    s = c.execute("""SELECT COALESCE(SUM(seconds), 0), COALESCE(SUM(pages_read), 0) FROM reading_sessions
                     WHERE started >= ? AND started < ?""", (start, end)).fetchone()
    days = {_day(r[0], offset) for r in c.execute(
        "SELECT started FROM reading_sessions WHERE started >= ? AND started < ? AND (seconds > 0 OR pages_read > 0)",
        (start, end))}
    # Finishes from before the log only have a rough date: counted in All time alone.
    finished = c.execute("SELECT COUNT(*) FROM reading_finishes WHERE at >= ? AND at < ?"
                         + ("" if all_time else " AND how != 'earlier'"),
                         (0 if all_time else start, end)).fetchone()[0]
    return {"seconds": s[0], "pages": s[1], "finished": finished, "days": len(days)}


def _streak(c, today: date, offset: int) -> int:
    """Days in a row with some reading, up to today (or yesterday, when today has none yet)."""
    days = {_day(r[0], offset) for r in c.execute(
        "SELECT started FROM reading_sessions WHERE seconds > 0 OR pages_read > 0")}
    d = today if today in days else today - timedelta(days=1)
    n = 0
    while d in days:
        n += 1
        d -= timedelta(days=1)
    return n


def _top(client: StashClient, kind: str, per_gallery: dict[str, float]) -> list[dict]:
    """The studios (or performers) whose galleries were read longest in the range."""
    if not per_gallery:
        return []
    owners = people._owners_of(client, list(per_gallery))
    seconds: dict[str, float] = {}
    galleries: dict[str, int] = {}
    for gid, secs in per_gallery.items():
        studio, performers = owners.get(gid, (None, []))
        for eid in ([studio] if studio else []) if kind == "studio" else performers:
            seconds[eid] = seconds.get(eid, 0) + secs
            galleries[eid] = galleries.get(eid, 0) + 1
    ids = sorted(seconds, key=lambda e: (-seconds[e], -galleries[e]))[:TOP]
    if not ids:
        return []
    found = people._by_ids(client, kind, ids, people.FIELDS[kind])
    covers = people.stand_ins(client, kind, [e["id"] for e in found if not people.has_picture(e)])
    return [{**people.card(e, kind, None, covers.get(e["id"])), "seconds": seconds[e["id"]],
             "read_galleries": galleries[e["id"]]} for e in found]


def stats(client: StashClient, range_key: str, tz_minutes: int = 0, now: float | None = None) -> dict:
    """Totals for the range (and the same length of time before it), time read per day (per week
    over long ranges), the most read studios and performers, and the most reread galleries.
    tz_minutes: the browser's offset east of UTC, so days are the reader's own."""
    now = now or time.time()
    if range_key not in RANGES:
        range_key = "30d"
    offset = max(-14 * 60, min(14 * 60, int(tz_minutes))) * 60
    c = db.conn()
    today = _day(now, offset)
    days = RANGES[range_key]
    if days is None:  # all time: from the first sitting or finish
        first = c.execute("""SELECT MIN(t) FROM (SELECT MIN(started) AS t FROM reading_sessions
                             UNION ALL SELECT MIN(at) FROM reading_finishes WHERE how != 'earlier')""").fetchone()[0]
        start_day = _day(first, offset) if first else today
    else:
        start_day = today - timedelta(days=days - 1)
    span = (today - start_day).days + 1
    start = _midnight(start_day, offset)
    totals = _totals(c, start, now + 1, offset, all_time=days is None)
    before = None if days is None else _totals(c, start - span * DAY, start, offset)

    # Time read per day, or per week (from Monday) when the range is longer than two months.
    weekly = span > 62
    first_bucket = start_day - timedelta(days=start_day.weekday()) if weekly else start_day
    step = 7 if weekly else 1
    buckets = []
    d = first_bucket
    while d <= today:
        buckets.append({"date": d.isoformat(), "seconds": 0.0, "pages": 0, "galleries": set()})
        d += timedelta(days=step)
    per_gallery: dict[str, float] = {}
    for r in c.execute("SELECT gallery_id, started, seconds, pages_read FROM reading_sessions WHERE started >= ?",
                       (_midnight(first_bucket, offset),)):
        i = (_day(r["started"], offset) - first_bucket).days // step
        if 0 <= i < len(buckets):
            b = buckets[i]
            b["seconds"] += r["seconds"]
            b["pages"] += r["pages_read"]
            b["galleries"].add(r["gallery_id"])
        if r["started"] >= start:
            per_gallery[r["gallery_id"]] = per_gallery.get(r["gallery_id"], 0) + r["seconds"]
    for b in buckets:
        b["galleries"] = len(b["galleries"])

    reread = c.execute(f"""SELECT gallery_id, reads FROM reading_progress WHERE reads >= 2
                           ORDER BY reads DESC, last_read DESC LIMIT {TOP}""").fetchall()
    return {"range": range_key, "from": start_day.isoformat(), "to": today.isoformat(),
            "per": "week" if weekly else "day", "totals": totals, "before": before,
            "streak": _streak(c, today, offset), "buckets": buckets,
            "studios": _top(client, "studio", per_gallery), "performers": _top(client, "performer", per_gallery),
            "reread": _cards(client, reread, lambda r: {})}
