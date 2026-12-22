"""Saved filters: a Library list's filters (its URL query) kept under a name, shown as a shelf on the
Library Dashboard (its first dozen, and See all) and in the list's ★ Saved menu. Galleries (also from
a studio's, performer's or tag's page, with that one as a filter), Images, Studios, Performers, Series
and Collections.
The query is the page's own, so a shelf shows what the page would."""
import time
from urllib.parse import parse_qsl, urlencode

from . import db

KINDS = {"galleries": "/library", "images": "/library/images", "studios": "/library/studios",
         "performers": "/library/performers", "series": "/library/series", "collections": "/library/collections"}
DROP = ("page", "similar", "by", "seed")  # (no page number; "like this one" lists can't be saved; Random reshuffles)
NAME_MAX = 80


def _clean(query: str) -> str:
    pairs = [(k, v) for k, v in parse_qsl((query or "").lstrip("?"), keep_blank_values=False) if k not in DROP]
    return urlencode(pairs)


def _row(r) -> dict:
    d = dict(r)
    d["shown"] = bool(d["shown"])
    d["href"] = f"{KINDS[d['kind']]}?{d['query']}"
    return d


def _check(kind: str, name: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}")
    name = (name or "").strip()
    if not name:
        raise ValueError("Give it a name")
    return name[:NAME_MAX]


def all_of(kind: str | None = None) -> list[dict]:
    rows = db.conn().execute(
        "SELECT * FROM saved_filters" + (" WHERE kind = ?" if kind else "") + " ORDER BY position, id",
        (kind,) if kind else ()).fetchall()
    return [_row(r) for r in rows]


def get(filter_id: int) -> dict | None:
    r = db.conn().execute("SELECT * FROM saved_filters WHERE id = ?", (filter_id,)).fetchone()
    return _row(r) if r else None


def create(kind: str, name: str, query: str, shown: bool = True, position: int | None = None) -> dict:
    name = _check(kind, name)
    c, now = db.conn(), time.time()
    if position is None:
        position = c.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM saved_filters").fetchone()[0]
    else:  # (Undo of a delete: back where it was)
        c.execute("UPDATE saved_filters SET position = position + 1 WHERE position >= ?", (position,))
    new = c.execute("INSERT INTO saved_filters (kind, name, query, position, shown, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (kind, name, _clean(query), position, int(shown), now, now)).lastrowid
    return get(new)


def update(filter_id: int, name: str | None = None, query: str | None = None, shown: bool | None = None) -> dict:
    found = get(filter_id)
    if found is None:
        raise LookupError("No such saved filter")
    changes = {}
    if name is not None:
        changes["name"] = _check(found["kind"], name)
    if query is not None:
        changes["query"] = _clean(query)
    if shown is not None:
        changes["shown"] = int(shown)
    if changes:
        sets = ", ".join(f"{k} = ?" for k in changes)
        db.conn().execute(f"UPDATE saved_filters SET {sets}, updated = ? WHERE id = ?", (*changes.values(), time.time(), filter_id))
    return get(filter_id)


def move(filter_id: int, delta: int) -> list[dict]:
    """Up (-1) or down (+1) among the shelves shown on the Dashboard."""
    shelves = [f for f in all_of() if f["shown"]]
    at = next((i for i, f in enumerate(shelves) if f["id"] == filter_id), None)
    if at is None:
        raise LookupError("No such shelf on the Dashboard")
    to = at + (1 if delta > 0 else -1)
    if 0 <= to < len(shelves):
        a, b = shelves[at], shelves[to]
        c = db.conn()
        c.execute("UPDATE saved_filters SET position = ? WHERE id = ?", (b["position"], a["id"]))
        c.execute("UPDATE saved_filters SET position = ? WHERE id = ?", (a["position"], b["id"]))
        if a["position"] == b["position"]:  # (ties: spread them out first)
            for i, f in enumerate(all_of()):
                c.execute("UPDATE saved_filters SET position = ? WHERE id = ?", (i, f["id"]))
            return move(filter_id, delta)
    return all_of()


def delete(filter_id: int) -> dict:
    found = get(filter_id)
    if found is None:
        raise LookupError("No such saved filter")
    db.conn().execute("DELETE FROM saved_filters WHERE id = ?", (filter_id,))
    return found
