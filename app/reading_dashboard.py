"""The Library's Dashboard tab: Continue reading, Recently finished and reading statistics.

(The app's own Dashboard, for tagging, is app/dashboard.py.) Everything here comes from the app's
reading records (reading_progress, reading_sessions and reading_finishes in app/db.py); Stash is
only asked for the galleries' names and covers, and the studios' and performers' names and
pictures. Incognito reading is never recorded, so never counted.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

from statistics import median

from . import db, library, ostats, people
from .config import get_settings
from .stash import StashClient

SHELF = 12        # galleries in a row (Continue reading, Recently finished)
TOP = 8           # studios, performers and reread galleries listed
DENSE_PAGES = 10  # 💦 per page: only galleries with at least this many pages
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
        studio, performers, _ = owners.get(gid, (None, [], []))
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


# ---- 💦 (O counts), completion and tags --------------------------------------------------
def _top_o_people(client: StashClient, kind: str) -> list[dict]:
    """The studios (or performers) with the most O counts on their images (Stash's own counts)."""
    q, key, _, _ = people._GQL[kind]
    found = [e for e in client.gql(f"""{{ {q}(filter: {{per_page: {TOP}, sort: "o_counter", direction: DESC}}) {{
        {key} {{ {people.FIELDS[kind]} o_counter }} }} }}""")[q][key] if e.get("o_counter")]
    covers = people.stand_ins(client, kind, [e["id"] for e in found if not people.has_picture(e)])
    return [{**people.card(e, kind, None, covers.get(e["id"])), "o": e["o_counter"]} for e in found]


def _o(client: StashClient, start: float, end: float, before_start: float | None, seconds: float) -> dict:
    """💦: in all (as last checked), added in the range and the one before it (logged since the app
    started watching), per hour read, and the most (and most per page) galleries, studios and
    performers."""
    since = ostats.started()
    added = ostats.added(start, end)
    if since and since > start:  # 💦 only counted since then: per hour of what was read since then too
        seconds = db.conn().execute("SELECT COALESCE(SUM(seconds), 0) FROM reading_sessions WHERE started >= ? AND started < ?",
                                    (since, end)).fetchone()[0]
    by_gallery = library.o_totals(client)
    ranked = sorted(by_gallery, key=lambda g: -by_gallery[g])
    top = _cards(client, [{"gallery_id": g} for g in ranked[:TOP]], lambda r: {})
    pages = {g["id"]: g["image_count"] or 0 for g in library._by_ids(client, ranked)}
    dense = sorted((g for g in ranked if pages.get(g, 0) >= DENSE_PAGES),
                   key=lambda g: -by_gallery[g] / pages[g])[:TOP]
    dense_cards = _cards(client, [{"gallery_id": g} for g in dense],
                         lambda r: {"per_page": by_gallery[r["gallery_id"]] / pages[r["gallery_id"]]})
    return {**ostats.totals(), "galleries": len(by_gallery), "since": since, "added": added,
            "before": None if before_start is None else ostats.added(before_start, start),
            "per_hour": added / (seconds / 3600) if seconds >= 60 else None, "per_hour_seconds": seconds,
            "top": top, "dense": dense_cards,
            "studios": _top_o_people(client, "studio"), "performers": _top_o_people(client, "performer")}


def _completion(start: float, end: float) -> dict:
    """Galleries started and finished for the first time in the range; of those read to the end in
    the reader, how many in one sitting and how long they took."""
    c = db.conn()
    # Started: first opened in the reader (Mark as read alone doesn't count).
    opened = {r[0]: r[1] for r in c.execute("SELECT gallery_id, MIN(started) FROM reading_sessions GROUP BY gallery_id")}
    started = sum(start <= at < end for at in opened.values())
    firsts = {}
    for r in c.execute("SELECT gallery_id, at, how FROM reading_finishes WHERE how != 'earlier' ORDER BY at"):
        firsts.setdefault(r["gallery_id"], (r["at"], r["how"]))
    finished = {g: at for g, (at, how) in firsts.items() if start <= at < end}
    read = [g for g in finished if firsts[g][1] == "read"]
    one_sitting, took = 0, []
    for g in read:
        at = finished[g]
        sittings = c.execute("SELECT COUNT(*) FROM reading_sessions WHERE gallery_id = ? AND started <= ?",
                             (g, at)).fetchone()[0]
        one_sitting += sittings <= 1
        if g in opened and at >= opened[g]:
            took.append(at - opened[g])
    return {"started": started, "finished": len(finished), "read_through": len(read), "one_sitting": one_sitting,
            "median_seconds": median(took) if took else None}


def _tags(client: StashClient, per_gallery: dict[str, float]) -> list[dict]:
    """The gallery tags of what was read longest in the range, each with its picture in Stash or,
    without one, the cover of the gallery with it read longest (as studios and performers have)."""
    skip = {library.FAVORITE_TAG.casefold(), (get_settings().marker_tag or "").casefold()}
    tags: dict[str, dict] = {}
    for g in library._by_ids(client, list(per_gallery)):
        secs = per_gallery[g["id"]]
        cover = (g.get("cover") or {}).get("id")
        for t in g.get("tags") or []:
            if t["name"].casefold() not in skip:
                e = tags.setdefault(t["id"], {"id": t["id"], "name": t["name"], "seconds": 0, "read_galleries": 0,
                                              "picture": None, "stand_in": None, "best": -1})
                e["seconds"] += secs
                e["read_galleries"] += 1
                if cover and secs > e["best"]:
                    e["stand_in"], e["best"] = cover, secs
    top = sorted(tags.values(), key=lambda e: (-e["seconds"], -e["read_galleries"], e["name"].casefold()))[:TOP]
    if top:
        found = client.gql("query($i: [ID!]) { findTags(ids: $i) { tags { id image_path } } }",
                           {"i": [e["id"] for e in top]})["findTags"]["tags"]
        pictures = {t["id"]: t["image_path"] for t in found if people.has_picture(t)}
        for e in top:
            if e["id"] in pictures:
                version = pictures[e["id"]].partition("?t=")[2].partition("&")[0]
                e["picture"], e["stand_in"] = f"/api/info/image?kind=tag&id={e['id']}&t={version}", None
    for e in top:
        del e["best"]
    return top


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
        buckets.append({"date": d.isoformat(), "seconds": 0.0, "pages": 0, "galleries": set(), "o": 0})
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
    o_on = get_settings().o_counter
    if o_on:
        ostats.check_if_stale(client)  # (first, so changes made in Stash since are counted)
        for r in ostats.events_since(_midnight(first_bucket, offset)):
            i = (_day(r["at"], offset) - first_bucket).days // step
            if 0 <= i < len(buckets):
                buckets[i]["o"] += r["delta"]

    reread = c.execute(f"""SELECT gallery_id, reads FROM reading_progress WHERE reads >= 2
                           ORDER BY reads DESC, last_read DESC LIMIT {TOP}""").fetchall()
    return {"range": range_key, "from": start_day.isoformat(), "to": today.isoformat(),
            "per": "week" if weekly else "day", "totals": totals, "before": before,
            "streak": _streak(c, today, offset), "buckets": buckets,
            "studios": _top(client, "studio", per_gallery), "performers": _top(client, "performer", per_gallery),
            "reread": _cards(client, reread, lambda r: {}),
            "tags": _tags(client, per_gallery), "completion": _completion(start, now + 1),
            **({"o": _o(client, start, now + 1, None if days is None else start - span * DAY, totals["seconds"])} if o_on else {})}
