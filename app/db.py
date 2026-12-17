"""SQLite storage: saved predictions, batch jobs and their per-image results."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from .config import ROOT

log = logging.getLogger("boorutagger")
DB_PATH = Path(os.environ.get("BOORUTAGGER_DB", ROOT / "data" / "boorutagger.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    model       TEXT NOT NULL,
    image_id    TEXT NOT NULL,
    fingerprint TEXT NOT NULL,   -- file md5 (or path|size|mtime): a changed file is re-tagged
    data        BLOB NOT NULL,   -- zlib-compressed JSON: [[name, category, score], ...]
    created     REAL NOT NULL,
    PRIMARY KEY (model, image_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS jobs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    kind           TEXT NOT NULL DEFAULT 'images',  -- images (tagging) | galleries (copying tags to galleries;
                                                    -- its job_items' image_id is then a gallery id)
    origin         TEXT,                   -- NULL: started by you | auto: by keeping new images tagged
    created        REAL NOT NULL,
    updated        REAL NOT NULL,
    status         TEXT NOT NULL,          -- pending|running|paused|done|cancelled|failed
    mode           TEXT NOT NULL,          -- dry_run|auto_review|auto_only
    model          TEXT NOT NULL,
    filter_json    TEXT NOT NULL,          -- image list filter (mode, q)
    rules_json     TEXT NOT NULL,          -- thresholds etc., frozen when the job is created
    max_images     INTEGER,                -- NULL = no limit
    cursor_last_id INTEGER NOT NULL DEFAULT 0,
    total_estimate INTEGER,
    error          TEXT,
    processed      INTEGER NOT NULL DEFAULT 0,
    applied        INTEGER NOT NULL DEFAULT 0,   -- dry run: would be applied
    queued         INTEGER NOT NULL DEFAULT 0,
    skipped        INTEGER NOT NULL DEFAULT 0,
    failed         INTEGER NOT NULL DEFAULT 0,
    run_seconds    REAL NOT NULL DEFAULT 0,      -- time spent running (excludes pauses)
    stats_json     TEXT,                         -- top tags, created tags/performers, undo info…
    retry_failed   INTEGER NOT NULL DEFAULT 0,   -- next run re-processes the failed images
    recheck_json   TEXT                          -- re-check of the review queue in progress (see batch.py)
);

CREATE TABLE IF NOT EXISTS job_items (
    job_id              INTEGER NOT NULL REFERENCES jobs(id),
    image_id            TEXT NOT NULL,
    status              TEXT NOT NULL,     -- applied|queued|skipped|failed|reviewed|undone
    reasons             TEXT,              -- JSON list of why it was queued
    added_tag_ids       TEXT,              -- JSON list: tags this job added (for undo)
    added_performer_ids TEXT,              -- JSON list: performers this job added (for undo)
    error               TEXT,
    plan                TEXT,              -- JSON: what the rules decided (also for dry runs)
    processed_at        REAL NOT NULL,
    reviewed            REAL,              -- when a queued image was saved in the tagger
    PRIMARY KEY (job_id, image_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS job_items_status ON job_items(job_id, status);

-- Which galleries an image is in, looked up in Stash for the review queue's images (app/pending.py).
CREATE TABLE IF NOT EXISTS image_galleries (
    image_id    TEXT PRIMARY KEY,
    gallery_ids TEXT NOT NULL,          -- JSON list
    at          REAL NOT NULL
) WITHOUT ROWID;

-- How many tags and performers the gallery tag rule would still add to a gallery, as of its last
-- check by a gallery job or its page (app/gallerytags.py, app/pending.py).
CREATE TABLE IF NOT EXISTS gallery_pending (
    gallery_id TEXT PRIMARY KEY,
    pending    INTEGER NOT NULL,
    checked    REAL NOT NULL
) WITHOUT ROWID;

-- Reading galleries in the library (app/library.py). Kept here, not in Stash, so it can be queried.
CREATE TABLE IF NOT EXISTS studio_dismissed (  -- Gallery studios: suggestions turned down ("Not this")
    gallery_id TEXT NOT NULL,
    studio_key TEXT NOT NULL,                   -- id:<studio id> | new:<name key>
    at         REAL NOT NULL,
    PRIMARY KEY (gallery_id, studio_key)
);

CREATE TABLE IF NOT EXISTS studio_log (      -- Gallery studios: each assignment or copying run, for Undo
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    kind        TEXT NOT NULL,                  -- assign | copy
    studio_id   TEXT,
    created     INTEGER NOT NULL DEFAULT 0,     -- the studio was made for this assignment
    gallery_ids TEXT,
    image_ids   TEXT,
    undone      REAL
);

CREATE TABLE IF NOT EXISTS studio_copied (   -- Gallery studios: images a copying run gave a studio
    run_id   INTEGER NOT NULL,
    image_id TEXT NOT NULL,
    studio_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS studio_copied_run ON studio_copied (run_id);

CREATE TABLE IF NOT EXISTS o_events (        -- O counts added (or taken off) over time: Stash only dates scenes' O
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         REAL NOT NULL,
    image_id   TEXT NOT NULL,
    gallery_id TEXT,                         -- the gallery it was read in (or the image's first gallery)
    delta      INTEGER NOT NULL,             -- +1 for a 💦; a change found in Stash can be more, or negative
    source     TEXT NOT NULL                 -- reader (pressed in the app) | stash (found by the periodic check)
);
CREATE INDEX IF NOT EXISTS o_events_at ON o_events(at);

CREATE TABLE IF NOT EXISTS o_seen (          -- each image's O count when last checked (only those with any)
    image_id   TEXT PRIMARY KEY,
    count      INTEGER NOT NULL,
    gallery_id TEXT
);

CREATE TABLE IF NOT EXISTS app_state (  -- small values the app keeps between runs (keeping images tagged)
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reading_progress (
    gallery_id TEXT PRIMARY KEY,         -- Stash's gallery id
    path       TEXT,                     -- its zip or folder, and the zip's md5: to find it again if
    checksum   TEXT,                     -- Stash ever gives it a new id
    page       INTEGER NOT NULL DEFAULT 0,  -- first page shown (0-based)
    pages      INTEGER NOT NULL DEFAULT 0,
    finished   INTEGER NOT NULL DEFAULT 0,  -- the last page was reached at some point
    reads      INTEGER NOT NULL DEFAULT 0,  -- times finished (reaching the end, or Mark as read)
    in_progress INTEGER NOT NULL DEFAULT 0, -- a read under way (a reread, once finished): not yet at the end
    first_read REAL,
    last_read  REAL,                     -- NULL: unread (a row may hold only reader choices)
    prefs      TEXT,                     -- JSON: this gallery's own reader choices, else the Settings ones
    shelf_hidden_at REAL                 -- taken off Continue reading (× on the Dashboard) until read again
);
CREATE INDEX IF NOT EXISTS reading_progress_read ON reading_progress(last_read);

CREATE TABLE IF NOT EXISTS reading_sessions (  -- one sitting with one gallery
    id         TEXT PRIMARY KEY,         -- made by the reader page when it opens
    gallery_id TEXT NOT NULL,
    started    REAL NOT NULL,
    ended      REAL NOT NULL,            -- the last save
    first_page INTEGER NOT NULL,
    last_page  INTEGER NOT NULL,
    turns      INTEGER NOT NULL DEFAULT 0,  -- page turns
    pages_read INTEGER NOT NULL DEFAULT 0,  -- pages shown by those turns (two per spread)
    seconds    REAL NOT NULL DEFAULT 0      -- time reading, leaving out long pauses
);
CREATE INDEX IF NOT EXISTS reading_sessions_gallery ON reading_sessions(gallery_id);
CREATE INDEX IF NOT EXISTS reading_sessions_started ON reading_sessions(started);

CREATE TABLE IF NOT EXISTS feedback (
    model    TEXT NOT NULL,
    kind     TEXT NOT NULL,          -- tag | performer | series
    tag      TEXT NOT NULL,          -- the model's tag (Danbooru name)
    image_id TEXT NOT NULL,
    score    REAL,                   -- the model's confidence for this image (NULL: not suggested)
    decision TEXT NOT NULL,          -- accepted | added_low | rejected | removed | missed
    at       REAL NOT NULL,
    PRIMARY KEY (model, kind, tag, image_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS feedback_dismissed (
    model TEXT NOT NULL,
    key   TEXT NOT NULL,             -- "<kind>:<tag>"
    rec   TEXT NOT NULL,             -- the recommendation dismissed (never | threshold | lower | no_auto)
    at    REAL NOT NULL,
    PRIMARY KEY (model, key, rec)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS danbooru_series (
    character TEXT PRIMARY KEY,    -- Danbooru character tag, e.g. rem_(re:zero)
    series    TEXT NOT NULL,       -- JSON: [{"name": ..., "frequency": ...}], [] = none found
    fetched   REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS danbooru_wiki (
    tag     TEXT PRIMARY KEY,      -- Danbooru tag name
    text    TEXT,                  -- plain-text summary; NULL = no wiki page
    url     TEXT,
    fetched REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS danbooru_links (  -- saved Danbooru answers, one per tag name
    kind    TEXT NOT NULL,                  -- implications: JSON list of parent tags; renames: new name or NULL
    tag     TEXT NOT NULL,
    value   TEXT,
    fetched REAL NOT NULL,
    PRIMARY KEY (kind, tag)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS hierarchy_skips (    -- Tag hierarchy: parent groups the user skipped
    parent  TEXT PRIMARY KEY,               -- the parent's Danbooru name
    created REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS hierarchy_unticked ( -- Tag hierarchy: children the user didn't want under a parent
    parent   TEXT NOT NULL,
    child_id TEXT NOT NULL,
    PRIMARY KEY (parent, child_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS duplicate_dismissed ( -- Duplicates: groups the user said aren't duplicates
    kind    TEXT NOT NULL,                  -- tag / performer
    ids     TEXT NOT NULL,                  -- the group's ids, sorted, comma-separated
    created REAL NOT NULL,
    PRIMARY KEY (kind, ids)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS merge_log (      -- Duplicates: every merge, with each entry as it was before
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    kind    TEXT NOT NULL,
    keep_id TEXT NOT NULL,
    name    TEXT NOT NULL,                  -- the kept entry's name after the merge
    data    TEXT NOT NULL,                  -- JSON: {"before": [entries], "plan": ...}
    created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS detail_skips (   -- Tag details: entries the user chose to leave as they are
    kind     TEXT NOT NULL,                 -- tag / performer
    entry_id TEXT NOT NULL,
    created  REAL NOT NULL,
    PRIMARY KEY (kind, entry_id)
) WITHOUT ROWID;
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialised = False

CATEGORY_CODES = {"general": 0, "character": 4, "rating": 9}
CATEGORY_NAMES = {v: k for k, v in CATEGORY_CODES.items()}


# Bumped whenever job results or the review queue change, so caches built from them
# (the Missing tags list) know to rebuild.
# "major" changes (a job deleted or undone) remove whole queues and should show at once;
# routine ones (pages written, images reviewed) arrive every few seconds during a job.
_queue_version = 0
_queue_major = 0
_queue_lock = threading.Lock()


def queue_changed(major: bool = False) -> None:
    global _queue_version, _queue_major
    with _queue_lock:
        _queue_version += 1
        if major:
            _queue_major += 1


def queue_version() -> tuple[int, int]:
    """(all changes, major changes)."""
    return _queue_version, _queue_major


def conn() -> sqlite3.Connection:
    """One connection per thread (sqlite3 connections aren't shareable)."""
    global _initialised
    c = getattr(_local, "conn", None)
    if c is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)  # autocommit; use explicit BEGIN
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        _local.conn = c
        with _init_lock:
            if not _initialised:
                c.executescript(SCHEMA)
                _migrate(c)
                _initialised = True
    return c


def _migrate(c: sqlite3.Connection) -> None:
    """Add columns introduced after a database was created."""
    wanted = {
        "jobs": {"processed": "INTEGER NOT NULL DEFAULT 0", "applied": "INTEGER NOT NULL DEFAULT 0",
                 "queued": "INTEGER NOT NULL DEFAULT 0", "skipped": "INTEGER NOT NULL DEFAULT 0",
                 "failed": "INTEGER NOT NULL DEFAULT 0", "run_seconds": "REAL NOT NULL DEFAULT 0",
                 "stats_json": "TEXT", "retry_failed": "INTEGER NOT NULL DEFAULT 0", "recheck_json": "TEXT",
                 "kind": "TEXT NOT NULL DEFAULT 'images'", "origin": "TEXT"},
        "job_items": {"plan": "TEXT", "reviewed": "REAL"},
        "reading_progress": {"reads": "INTEGER NOT NULL DEFAULT 0", "in_progress": "INTEGER NOT NULL DEFAULT 0",
                             "shelf_hidden_at": "REAL"},
    }
    added = set()
    for table, cols in wanted.items():
        have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols.items():
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added.add(f"{table}.{name}")
    if "reading_progress.reads" in added:  # galleries finished before reads were counted: once
        c.execute("UPDATE reading_progress SET reads = 1 WHERE finished = 1")
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'reading_finishes'").fetchone():
        # Galleries finished before finishes were logged count once, when last read.
        c.execute(READING_FINISHES_SCHEMA)
        c.execute("CREATE INDEX reading_finishes_at ON reading_finishes(at)")
        c.execute("""INSERT INTO reading_finishes (gallery_id, at, how)
                     SELECT gallery_id, COALESCE(last_read, first_read, 0), 'earlier' FROM reading_progress
                     WHERE finished = 1""")
    # Created after the columns exist (the review queue looks items up by image).
    c.execute("CREATE INDEX IF NOT EXISTS job_items_image ON job_items(image_id)")
    # Finds the review queue (status 'queued', reviewed NULL) without reading any item's plan, which
    # would mean reading the whole table: on a big library that's gigabytes.
    c.execute("CREATE INDEX IF NOT EXISTS job_items_queue ON job_items(status, reviewed, job_id, image_id)")
    _migrate_queue_missing(c)


def _migrate_queue_missing(c: sqlite3.Connection) -> None:
    """queue_missing holds each queued image's missing tags and performers, copied out of its plan
    when the job saves it (see save_queue_missing). Filled once from the plans of older jobs."""
    if c.execute("SELECT 1 FROM sqlite_master WHERE name = 'queue_missing'").fetchone():
        return
    log.warning("Indexing the missing tags of the review queue (once; may take a minute)…")
    c.execute("BEGIN")
    try:
        c.execute(QUEUE_MISSING_SCHEMA)
        c.execute("""INSERT INTO queue_missing (job_id, image_id, kind, name, booru)
                     SELECT i.job_id, i.image_id, json_extract(m.value, '$.kind'), json_extract(m.value, '$.name'),
                            json_extract(m.value, '$.booru')
                     FROM job_items i, json_each(i.plan, '$.missing') m
                     WHERE i.status = 'queued' AND i.plan IS NOT NULL""")
        c.execute("CREATE INDEX queue_missing_item ON queue_missing(job_id, image_id)")
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


# The review queue's items (status 'queued', reviewed NULL), as a FROM clause: found through
# job_items_queue, which holds those columns. Named, as SQLite may otherwise pick an index without
# them and read every item, plans and all, to check.
QUEUE_ITEMS = "job_items i INDEXED BY job_items_queue"

# Each time a gallery was finished (the reader reaching its end, or Mark as read), for the
# Dashboard's statistics and Recently finished.
READING_FINISHES_SCHEMA = """CREATE TABLE reading_finishes (
    gallery_id TEXT NOT NULL,
    at         REAL NOT NULL,
    how        TEXT NOT NULL             -- read (the reader) | marked (Mark as read) | earlier (before the log)
)"""

QUEUE_MISSING_SCHEMA = """CREATE TABLE queue_missing (
    job_id   INTEGER NOT NULL,
    image_id TEXT NOT NULL,
    kind     TEXT NOT NULL,   -- tag | series | performer
    name     TEXT NOT NULL,
    booru    TEXT             -- the Danbooru tag (older jobs only recorded the name)
)"""


def save_queue_missing(c: sqlite3.Connection, job_id: int, results: list[dict]) -> None:
    """Inside the transaction that saves job items: their missing entries, replacing earlier ones
    (a re-check or retry). Only queued images count; queries join job_items for whether an image
    is still waiting, so reviews and undos need nothing here."""
    c.executemany("DELETE FROM queue_missing WHERE job_id = ? AND image_id = ?",
                  [(job_id, r["image_id"]) for r in results])
    c.executemany("INSERT INTO queue_missing (job_id, image_id, kind, name, booru) VALUES (?, ?, ?, ?, ?)",
                  [(job_id, r["image_id"], m["kind"], m["name"], m.get("booru"))
                   for r in results if r["status"] == "queued"
                   for m in (r.get("plan") or {}).get("missing", [])])


# ---- predictions ---------------------------------------------------------------
def _pack(preds: list[dict]) -> bytes:
    rows = [[p["name"], CATEGORY_CODES.get(p["category"], 0), p["score"]] for p in preds]
    return zlib.compress(json.dumps(rows, separators=(",", ":")).encode(), 6)


def _unpack(blob: bytes) -> list[dict]:
    return [{"name": n, "category": CATEGORY_NAMES.get(c, "general"), "score": s}
            for n, c, s in json.loads(zlib.decompress(blob))]


def get_prediction(model: str, image_id: str, fingerprint: str) -> list[dict] | None:
    row = conn().execute(
        "SELECT fingerprint, data FROM predictions WHERE model = ? AND image_id = ?", (model, image_id)
    ).fetchone()
    if row is None or row["fingerprint"] != fingerprint:
        return None
    return _unpack(row["data"])


def get_predictions(model: str, fingerprints: dict[str, str]) -> dict[str, list[dict]]:
    """Saved predictions for many images at once: {image_id: predictions} (matching fingerprints only)."""
    out: dict[str, list[dict]] = {}
    ids = list(fingerprints)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"SELECT image_id, fingerprint, data FROM predictions WHERE model = ? AND image_id IN ({','.join('?' * len(chunk))})"
        for row in conn().execute(q, (model, *chunk)):
            if row["fingerprint"] == fingerprints[row["image_id"]]:
                out[row["image_id"]] = _unpack(row["data"])
    return out


def put_predictions(model: str, items: list[tuple[str, str, list[dict]]]) -> None:
    """items: [(image_id, fingerprint, predictions)]"""
    now = time.time()
    c = conn()
    c.execute("BEGIN")
    try:
        c.executemany(
            "INSERT OR REPLACE INTO predictions (model, image_id, fingerprint, data, created) VALUES (?, ?, ?, ?, ?)",
            [(model, image_id, fp, _pack(preds), now) for image_id, fp, preds in items],
        )
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


# ---- Danbooru caches -------------------------------------------------------------
def get_series(character: str) -> tuple[list[dict], float] | None:
    row = conn().execute("SELECT series, fetched FROM danbooru_series WHERE character = ?", (character,)).fetchone()
    return (json.loads(row["series"]), row["fetched"]) if row else None


def put_series(entries: dict[str, list[dict]], fetched: float | None = None) -> None:
    now = fetched or time.time()
    conn().executemany("INSERT OR REPLACE INTO danbooru_series (character, series, fetched) VALUES (?, ?, ?)",
                       [(k, json.dumps(v), now) for k, v in entries.items()])


def get_wiki(tag: str) -> tuple[dict | None, float] | None:
    """((text, url) or None for "no page", fetched) — or None if never looked up."""
    row = conn().execute("SELECT text, url, fetched FROM danbooru_wiki WHERE tag = ?", (tag,)).fetchone()
    if row is None:
        return None
    page = {"text": row["text"], "url": row["url"]} if row["text"] is not None else None
    return page, row["fetched"]


def put_wiki(tag: str, page: dict | None) -> None:
    conn().execute("INSERT OR REPLACE INTO danbooru_wiki (tag, text, url, fetched) VALUES (?, ?, ?, ?)",
                   (tag, page["text"] if page else None, page["url"] if page else None, time.time()))


# ---- saved Danbooru links (implications, renames) ------------------------------------------
def get_links(kind: str, tags: list[str]) -> dict[str, tuple[object, float]]:
    """{tag: (value, fetched)} for the tags looked up before."""
    out: dict[str, tuple[object, float]] = {}
    for i in range(0, len(tags), 500):
        chunk = tags[i:i + 500]
        q = f"SELECT tag, value, fetched FROM danbooru_links WHERE kind = ? AND tag IN ({','.join('?' * len(chunk))})"
        for row in conn().execute(q, (kind, *chunk)):
            out[row["tag"]] = (json.loads(row["value"]) if row["value"] is not None else None, row["fetched"])
    return out


def put_links(kind: str, values: dict[str, object]) -> None:
    now = time.time()
    c = conn()
    c.execute("BEGIN")
    try:
        c.executemany("INSERT OR REPLACE INTO danbooru_links (kind, tag, value, fetched) VALUES (?, ?, ?, ?)",
                      [(kind, tag, json.dumps(v) if v is not None else None, now) for tag, v in values.items()])
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def age_links(kind: str | None = None) -> None:
    """Make every saved answer (of one kind, or all) due for a refresh, keeping it until the new one arrives."""
    if kind:
        conn().execute("UPDATE danbooru_links SET fetched = 0 WHERE kind = ?", (kind,))
    else:
        conn().execute("UPDATE danbooru_links SET fetched = 0 WHERE kind IN ('implications', 'renames')")


# ---- Tag hierarchy: the user's choices -------------------------------------------------------
def hierarchy_skips() -> set[str]:
    return {r[0] for r in conn().execute("SELECT parent FROM hierarchy_skips")}


def set_hierarchy_skip(parent: str, skipped: bool) -> None:
    if skipped:
        conn().execute("INSERT OR REPLACE INTO hierarchy_skips (parent, created) VALUES (?, ?)", (parent, time.time()))
    else:
        conn().execute("DELETE FROM hierarchy_skips WHERE parent = ?", (parent,))


def hierarchy_unticked() -> set[tuple[str, str]]:
    return {(r[0], r[1]) for r in conn().execute("SELECT parent, child_id FROM hierarchy_unticked")}


def set_hierarchy_unticked(parent: str, ticked: list[str], unticked: list[str]) -> None:
    c = conn()
    c.executemany("DELETE FROM hierarchy_unticked WHERE parent = ? AND child_id = ?", [(parent, x) for x in ticked])
    c.executemany("INSERT OR IGNORE INTO hierarchy_unticked (parent, child_id) VALUES (?, ?)", [(parent, x) for x in unticked])


# ---- Duplicates -------------------------------------------------------------------------------
def duplicate_dismissed(kind: str) -> set[str]:
    return {r[0] for r in conn().execute("SELECT ids FROM duplicate_dismissed WHERE kind = ?", (kind,))}


def set_duplicate_dismissed(kind: str, ids: str, dismissed: bool) -> None:
    if dismissed:
        conn().execute("INSERT OR REPLACE INTO duplicate_dismissed (kind, ids, created) VALUES (?, ?, ?)",
                       (kind, ids, time.time()))
    else:
        conn().execute("DELETE FROM duplicate_dismissed WHERE kind = ? AND ids = ?", (kind, ids))


def add_merge_log(kind: str, keep_id: str, name: str, data: dict) -> int:
    cur = conn().execute("INSERT INTO merge_log (kind, keep_id, name, data, created) VALUES (?, ?, ?, ?, ?)",
                         (kind, keep_id, name, json.dumps(data), time.time()))
    return cur.lastrowid


def merge_log(limit: int) -> list[dict]:
    return [dict(r) for r in conn().execute(
        "SELECT id, kind, keep_id, name, data, created FROM merge_log ORDER BY id DESC LIMIT ?", (limit,))]


def remap_merged(kind: str, keep_id: str, merged_ids: list[str]) -> None:
    """After a merge, the app's own records about the merged-away entries. Choices carry over to the
    kept entry (unticked under a parent). Batch jobs forget them: undoing a job then won't remove,
    or delete, the kept entry, which may well have been there before the job."""
    gone = set(merged_ids)
    c = conn()
    c.execute("BEGIN")
    try:
        if kind == "tag":
            for mid in gone:
                c.execute("INSERT OR IGNORE INTO hierarchy_unticked (parent, child_id) "
                          "SELECT parent, ? FROM hierarchy_unticked WHERE child_id = ?", (keep_id, mid))
                c.execute("DELETE FROM hierarchy_unticked WHERE child_id = ?", (mid,))
        c.executemany("DELETE FROM detail_skips WHERE kind = ? AND entry_id = ?", [(kind, m) for m in gone])
        col = "added_tag_ids" if kind == "tag" else "added_performer_ids"
        like = " OR ".join(f"{col} LIKE ?" for _ in gone)
        rows = c.execute(f"SELECT job_id, image_id, {col} FROM job_items WHERE {like}",
                         [f'%"{m}"%' for m in gone]).fetchall()
        c.executemany(f"UPDATE job_items SET {col} = ? WHERE job_id = ? AND image_id = ?",
                      [(json.dumps([x for x in json.loads(r[2]) if x not in gone]), r[0], r[1]) for r in rows])
        part = "tags" if kind == "tag" else "performers"
        for job_id, stats in c.execute("SELECT id, stats_json FROM jobs WHERE stats_json IS NOT NULL").fetchall():
            data = json.loads(stats)
            created = (data.get("created") or {}).get(part) or {}
            if gone & set(created):
                data["created"][part] = {k: v for k, v in created.items() if k not in gone}
                c.execute("UPDATE jobs SET stats_json = ? WHERE id = ?", (json.dumps(data), job_id))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise

def detail_skips(kind: str) -> set[str]:
    return {r[0] for r in conn().execute("SELECT entry_id FROM detail_skips WHERE kind = ?", (kind,))}


def set_detail_skip(kind: str, entry_id: str, skipped: bool) -> None:
    if skipped:
        conn().execute("INSERT OR REPLACE INTO detail_skips (kind, entry_id, created) VALUES (?, ?, ?)",
                       (kind, entry_id, time.time()))
    else:
        conn().execute("DELETE FROM detail_skips WHERE kind = ? AND entry_id = ?", (kind, entry_id))


def stats() -> dict:
    c = conn()
    count = c.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
    size = sum(p.stat().st_size for p in DB_PATH.parent.glob(DB_PATH.name + "*") if p.is_file())
    return {"predictions": count, "bytes": size, "path": str(DB_PATH)}
