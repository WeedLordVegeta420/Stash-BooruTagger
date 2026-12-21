"""The app's own lists of galleries: series (an ordered run of parts, which you set: names only
suggest), and later collections and Want to Read. Stash can't hold them (its Groups take only
scenes), so they live in the app's database, which the app's Backup covers.

A gallery is in at most one series (so "Next in series" is never in doubt), in any number of
collections, and in Want to Read or not. Galleries deleted in Stash drop out when a list is read."""
from __future__ import annotations

import time

from . import db, library
from .stash import StashClient

KINDS = ("series", "collection", "want")
MAX_NAME = 200
MAX_DESCRIPTION = 5000


class ListError(ValueError):
    pass


def _row(r) -> dict:
    return {"id": r["id"], "kind": r["kind"], "name": r["name"], "description": r["description"],
            "cover_id": r["cover_id"], "ordered": bool(r["ordered"]), "rating100": r["rating100"],
            "favorite": bool(r["favorite"]), "created": r["created"], "updated": r["updated"]}


def _check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ListError(f"kind must be one of {', '.join(KINDS)}")
    return kind


def _clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise ListError("Give it a name")
    if len(name) > MAX_NAME:
        raise ListError(f"Names are at most {MAX_NAME} characters")
    return name


def get(list_id: int) -> dict | None:
    r = db.conn().execute("SELECT * FROM lists WHERE id = ?", (list_id,)).fetchone()
    return _row(r) if r else None


def _named(kind: str, name: str, but: int | None = None) -> dict | None:
    for r in db.conn().execute("SELECT * FROM lists WHERE kind = ?", (kind,)):
        if r["name"].casefold() == name.casefold() and r["id"] != but:
            return _row(r)
    return None


def create(kind: str, name: str, description: str = "", ordered: bool = True) -> dict:
    kind, name = _check_kind(kind), _clean_name(name)
    if _named(kind, name):
        raise ListError(f"There's already a {kind} called {name}")
    now = time.time()
    with db.conn() as c:
        cur = c.execute("INSERT INTO lists (kind, name, description, ordered, created, updated) VALUES (?, ?, ?, ?, ?, ?)",
                        (kind, name, str(description or "")[:MAX_DESCRIPTION], 1 if (ordered or kind == "series") else 0,
                         now, now))
    return get(cur.lastrowid)


def rate(list_id: int, rating100: int | None = None, clear_rating: bool = False, favorite: bool | None = None) -> dict:
    """A series' rating (0-100) and favorite. Not a change to the series itself: its "recently
    changed" place stays."""
    cur = get(list_id)
    if cur is None:
        raise LookupError("No such list")
    if cur["kind"] != "series":
        raise ListError("Only a series has a rating and a favorite")
    sets: dict = {}
    if clear_rating:
        sets["rating100"] = None
    elif rating100 is not None:
        sets["rating100"] = max(1, min(100, int(rating100)))
    if favorite is not None:
        sets["favorite"] = 1 if favorite else 0
    if sets:
        with db.conn() as c:
            c.execute(f"UPDATE lists SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?", (*sets.values(), list_id))
    return get(list_id)


def update(list_id: int, name: str | None = None, description: str | None = None, cover_id: str | None = None,
           clear_cover: bool = False, ordered: bool | None = None) -> dict:
    cur = get(list_id)
    if cur is None:
        raise LookupError("No such list")
    sets: dict = {}
    if name is not None:
        name = _clean_name(name)
        if _named(cur["kind"], name, but=list_id):
            raise ListError(f"There's already a {cur['kind']} called {name}")
        sets["name"] = name
    if description is not None:
        sets["description"] = str(description)[:MAX_DESCRIPTION]
    if clear_cover:
        sets["cover_id"] = None
    elif cover_id is not None:
        if cover_id not in item_ids(list_id):
            raise ListError("The cover must be one of its galleries")
        sets["cover_id"] = cover_id
    if ordered is not None and cur["kind"] != "series":
        sets["ordered"] = 1 if ordered else 0
    if sets:
        sets["updated"] = time.time()
        with db.conn() as c:
            c.execute(f"UPDATE lists SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?", (*sets.values(), list_id))
    return get(list_id)


def delete(list_id: int) -> None:
    """The list goes; its galleries stay in Stash."""
    with db.conn() as c:
        c.execute("DELETE FROM list_items WHERE list_id = ?", (list_id,))
        c.execute("DELETE FROM lists WHERE id = ?", (list_id,))
        c.execute("DELETE FROM auto_ratings WHERE kind = 'series' AND entity_id = ?", (str(list_id),))  # (its id may come back)


def item_ids(list_id: int) -> list[str]:
    return [r[0] for r in db.conn().execute(
        "SELECT gallery_id FROM list_items WHERE list_id = ? ORDER BY position, added", (list_id,))]


def _touch(c, list_id: int) -> None:
    c.execute("UPDATE lists SET updated = ? WHERE id = ?", (time.time(), list_id))


def _renumber(c, list_id: int, ids: list[str]) -> None:
    for n, gid in enumerate(ids):
        c.execute("UPDATE list_items SET position = ? WHERE list_id = ? AND gallery_id = ?", (float(n), list_id, gid))


def add(list_id: int, gallery_ids: list[str], at: int | None = None) -> list[str]:
    """Put these galleries in the list, at this place (0 first; None: at the end), in this order. One
    already there moves. In a series, a gallery leaves any other series first."""
    cur = get(list_id)
    if cur is None:
        raise LookupError("No such list")
    new = [str(g) for g in dict.fromkeys(gallery_ids) if str(g).strip()]
    if not new:
        return item_ids(list_id)
    now = time.time()
    with db.conn() as c:
        if cur["kind"] == "series":
            others = [r[0] for r in c.execute(
                f"SELECT DISTINCT i.list_id FROM list_items i JOIN lists l ON l.id = i.list_id "
                f"WHERE l.kind = 'series' AND i.list_id != ? AND i.gallery_id IN ({','.join('?' * len(new))})",
                (list_id, *new))]
            for other in others:
                c.execute(f"DELETE FROM list_items WHERE list_id = ? AND gallery_id IN ({','.join('?' * len(new))})",
                          (other, *new))
                _renumber(c, other, [r[0] for r in c.execute(
                    "SELECT gallery_id FROM list_items WHERE list_id = ? ORDER BY position, added", (other,))])
                _touch(c, other)
        ids = [r[0] for r in c.execute(
            "SELECT gallery_id FROM list_items WHERE list_id = ? ORDER BY position, added", (list_id,))]
        rest = [g for g in ids if g not in new]
        at = len(rest) if at is None else max(0, min(int(at), len(rest)))
        order = rest[:at] + new + rest[at:]
        for gid in new:
            c.execute("INSERT OR IGNORE INTO list_items (list_id, gallery_id, position, added) VALUES (?, ?, 0, ?)",
                      (list_id, gid, now))
        _renumber(c, list_id, order)
        _touch(c, list_id)
    return order


def remove(list_id: int, gallery_ids: list[str]) -> list[str]:
    drop = [str(g) for g in gallery_ids]
    with db.conn() as c:
        if drop:
            c.execute(f"DELETE FROM list_items WHERE list_id = ? AND gallery_id IN ({','.join('?' * len(drop))})",
                      (list_id, *drop))
            c.execute("UPDATE lists SET cover_id = NULL WHERE id = ? AND cover_id IN "
                      f"({','.join('?' * len(drop))})", (list_id, *drop))
        ids = [r[0] for r in c.execute(
            "SELECT gallery_id FROM list_items WHERE list_id = ? ORDER BY position, added", (list_id,))]
        _renumber(c, list_id, ids)
        _touch(c, list_id)
    return ids


def reorder(list_id: int, gallery_ids: list[str]) -> list[str]:
    """Set the order: these first, as given; any left out keep their order after them."""
    have = item_ids(list_id)
    given = [g for g in dict.fromkeys(str(g) for g in gallery_ids) if g in have]
    order = given + [g for g in have if g not in given]
    with db.conn() as c:
        _renumber(c, list_id, order)
        _touch(c, list_id)
    return order


def lists_of(gallery_id: str, kind: str | None = None) -> list[dict]:
    q = "SELECT l.* FROM lists l JOIN list_items i ON i.list_id = l.id WHERE i.gallery_id = ?"
    args: list = [gallery_id]
    if kind:
        q += " AND l.kind = ?"
        args.append(kind)
    return [_row(r) for r in db.conn().execute(q + " ORDER BY l.name COLLATE NOCASE", args)]


def series_of(gallery_id: str) -> dict | None:
    """The series a gallery is in, its place, and its neighbours: {id, name, part, parts, prev, next}
    (prev/next are gallery ids or None)."""
    got = lists_of(gallery_id, "series")
    if not got:
        return None
    s = got[0]
    ids = item_ids(s["id"])
    n = ids.index(gallery_id)
    return {"id": s["id"], "name": s["name"], "part": n + 1, "parts": len(ids),
            "prev": ids[n - 1] if n > 0 else None, "next": ids[n + 1] if n + 1 < len(ids) else None,
            "ids": ids}


def series_ids() -> dict[str, tuple[int, int]]:
    """Every gallery in a series: gallery id -> (series id, part number from 1)."""
    out: dict[str, tuple[int, int]] = {}
    parts: dict[int, int] = {}
    for sid, gid in db.conn().execute("SELECT i.list_id, i.gallery_id FROM list_items i JOIN lists l ON l.id = i.list_id "
                                      "WHERE l.kind = 'series' ORDER BY i.list_id, i.position, i.added"):
        parts[sid] = parts.get(sid, 0) + 1
        out[gid] = (sid, parts[sid])
    return out


def prune(list_id: int, existing: set[str]) -> list[str]:
    """Drop the list's galleries that are no longer in Stash; returns the ids left."""
    gone = [g for g in item_ids(list_id) if g not in existing]
    return remove(list_id, gone) if gone else item_ids(list_id)


# ---- what the pages show ---------------------------------------------------------------------
def _progress_line(cards: list[dict]) -> dict:
    read = sum(1 for c in cards if c.get("progress"))
    finished = sum(1 for c in cards if (c.get("progress") or {}).get("finished"))
    return {"read": read, "finished": finished}


def _next_up(cards: list[dict]) -> dict | None:
    """Where to carry on: the first part partway through, else the first not finished."""
    for c in cards:
        p = c.get("progress")
        if p and not p.get("finished"):
            return c
    for c in cards:
        if not (c.get("progress") or {}).get("finished"):
            return c
    return None


def page(client: StashClient, list_id: int, items: bool = True) -> dict | None:
    """A list with its galleries as cards (in order), pruning any deleted in Stash. items=False:
    only its size, reading progress and cover (an unordered collection pages through its galleries
    with the Library's sorts instead)."""
    s = get(list_id)
    if s is None:
        return None
    ids = item_ids(list_id)
    if not items:
        marks = library.progress(ids)
        cover_id = s["cover_id"] if s["cover_id"] in ids else (ids[0] if ids else None)
        cover = (library.cards_of(client, [cover_id]) or [None])[0] if cover_id else None
        return {**s, "items": None, "count": len(ids), "read": sum(1 for g in ids if g in marks),
                "finished": sum(1 for g in ids if (marks.get(g) or {}).get("finished")),
                "cover_gallery": cover["id"] if cover else None, "cover_image": cover.get("cover_id") if cover else None,
                "continue": None}
    cards = library.cards_of(client, ids)
    if len(cards) < len(ids):
        prune(list_id, {c["id"] for c in cards})
        s = get(list_id)
    for n, c in enumerate(cards):
        c["part"] = n + 1
    cover = next((c for c in cards if c["id"] == s["cover_id"]), cards[0] if cards else None)
    nxt = _next_up(cards)
    return {**s, "items": cards, "count": len(cards), **_progress_line(cards),
            "cover_gallery": cover["id"] if cover else None, "cover_image": cover.get("cover_id") if cover else None,
            "continue": {"id": nxt["id"], "part": nxt["part"], "name": nxt["name"],
                         "started": bool(nxt.get("progress"))} if nxt else None}


def all_of(client: StashClient, kind: str, q: str = "") -> list[dict]:
    """Every list of a kind, newest change first, with its size, reading progress (and when any of it
    was last read) and cover."""
    _check_kind(kind)
    rows = [_row(r) for r in db.conn().execute("SELECT * FROM lists WHERE kind = ? ORDER BY updated DESC", (kind,))]
    q = q.strip().casefold()
    if q:
        rows = [r for r in rows if q in r["name"].casefold()]
    members: dict[int, list[str]] = {r["id"]: [] for r in rows}
    if rows:
        for r in db.conn().execute(
                f"SELECT list_id, gallery_id FROM list_items WHERE list_id IN ({','.join('?' * len(rows))}) "
                "ORDER BY list_id, position, added", [r["id"] for r in rows]):
            members[r[0]].append(r[1])
    covers = {r["id"]: (r["cover_id"] if r["cover_id"] in members[r["id"]] else (members[r["id"]] or [None])[0])
              for r in rows}
    cards = {c["id"]: c for c in library.cards_of(client, [g for g in covers.values() if g])}
    marks = library.progress([g for ids in members.values() for g in ids])
    out = []
    for r in rows:
        ids = members[r["id"]]
        cover = cards.get(covers[r["id"]] or "")
        out.append({**r, "count": len(ids),
                    "read": sum(1 for g in ids if g in marks),
                    "finished": sum(1 for g in ids if (marks.get(g) or {}).get("finished")),
                    "last_read": max((marks[g].get("last_read") or 0 for g in ids if g in marks), default=None) or None,
                    "cover_image": cover.get("cover_id") if cover else None})
    return out


def search(kind: str, q: str, limit: int = 12) -> list[dict]:
    """Lists of a kind whose name has this in it, for pickers: {id, name}."""
    _check_kind(kind)
    q = q.strip().casefold()
    found = [(r["name"], r["id"]) for r in db.conn().execute("SELECT id, name FROM lists WHERE kind = ?", (kind,))
             if q in r["name"].casefold()]
    found.sort(key=lambda x: (not x[0].casefold().startswith(q), len(x[0])))
    return [{"id": str(i), "name": n} for n, i in found[:limit]]


# ---- Want to Read: one ordered queue of galleries to read next --------------------------------
WANT_NAME = "Want to Read"
SHELF = 12


def want_id(create: bool = False) -> int | None:
    r = db.conn().execute("SELECT id FROM lists WHERE kind = 'want' ORDER BY id LIMIT 1").fetchone()
    if r:
        return r[0]
    return create_raw_want() if create else None


def create_raw_want() -> int:
    now = time.time()
    with db.conn() as c:
        cur = c.execute("INSERT INTO lists (kind, name, description, ordered, created, updated) VALUES ('want', ?, '', 1, ?, ?)",
                        (WANT_NAME, now, now))
    return cur.lastrowid


def want_ids() -> list[str]:
    wid = want_id()
    return item_ids(wid) if wid else []


def on_finished(gallery_ids: list[str]) -> None:
    """Finished galleries leave Want to Read (Settings → Library: want_remove_finished)."""
    from .config import get_settings
    wid = want_id()
    if wid and gallery_ids and get_settings().want_remove_finished:
        have = set(item_ids(wid))
        gone = [g for g in gallery_ids if str(g) in have]
        if gone:
            remove(wid, gone)


def want_page(client: StashClient) -> dict:
    wid = want_id()
    if wid is None:
        return {"id": None, "kind": "want", "name": WANT_NAME, "items": [], "count": 0, "read": 0, "finished": 0}
    got = page(client, wid)
    return got


def want_shelf(client: StashClient) -> dict:
    ids = want_ids()
    return {"items": library.cards_of(client, ids[:SHELF]), "count": len(ids)}


def on_deck(client: StashClient) -> dict:
    """The Dashboard's On Deck shelf: for each series you've started, its next part: the first one
    after the furthest you've finished that isn't finished either. Not when that part is partway read
    (Continue reading has it), nor before any part is finished, nor once they all are. The series
    read most recently come first."""
    members: dict[int, list[str]] = {}
    for sid, gid in db.conn().execute("SELECT i.list_id, i.gallery_id FROM list_items i JOIN lists l ON l.id = i.list_id "
                                      "WHERE l.kind = 'series' ORDER BY i.list_id, i.position, i.added"):
        members.setdefault(sid, []).append(gid)
    marks = library.progress([g for ids in members.values() for g in ids])
    deck = []  # (last read in the series, gallery id, series id, part, parts)
    for sid, ids in members.items():
        done = [n for n, g in enumerate(ids) if (marks.get(g) or {}).get("finished")]
        if not done:
            continue
        nxt = next((n for n in range(done[-1] + 1, len(ids)) if not (marks.get(ids[n]) or {}).get("finished")), None)
        if nxt is None or ids[nxt] in marks:  # (all read, or the next one's partway: Continue reading)
            continue
        last = max((marks[g].get("last_read") or 0) for g in ids if g in marks)
        deck.append((last, ids[nxt], sid, nxt + 1, len(ids)))
    deck.sort(key=lambda d: -d[0])
    cards = {c["id"]: c for c in library.cards_of(client, [d[1] for d in deck[:SHELF]])}
    items = []
    for _last, gid, sid, part, parts in deck[:SHELF]:
        c = cards.get(gid)
        if c:
            s = get(sid)
            items.append({**c, "deck": {"series": {"id": sid, "name": s["name"] if s else ""}, "part": part, "parts": parts}})
    return {"items": items, "count": len(deck)}


def series_to_want(series_id: int) -> list[str]:
    """A series' parts not finished yet, in order, added to the end of Want to Read (those already
    there keep their place)."""
    s = get(series_id)
    if s is None or s["kind"] != "series":
        raise LookupError("No such series")
    parts = item_ids(series_id)
    marks = library.progress(parts)
    have = set(want_ids())
    todo = [g for g in parts if not (marks.get(g) or {}).get("finished") and g not in have]
    if todo:
        add(want_id(create=True), todo)
    return todo
