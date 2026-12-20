"""The library: browsing Stash's galleries and reading them in the app.

Galleries, their pages and details are read live from Stash. Reading (where you are in each gallery,
your reader choices for it, and each sitting) is kept in the app's database only, so it can be
queried for statistics later; nothing about reading is written to Stash."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict

from . import db, pending
from .config import get_settings
from .stash import StashClient

PER_PAGE = (30, 60, 100)
SORTS = {"added": "created_at", "name": "title", "pages": "images_count", "rating": "rating", "date": "date",
         "random": "random"}
STATUSES = ("unread", "reading", "finished")
IDS_SECONDS = 300      # a full id list (for reading-status filters) is reused this long
PAGES_SECONDS = 600    # a gallery's page list is reused this long
IDLE_SECONDS = 300     # a gap longer than this in a sitting isn't counted as reading time
FAVORITE_TAG = "Favorite"  # a favorite gallery has this tag in Stash (made the first time it's needed)
FAVORITE_SECONDS = 300

READER_DIRECTIONS = ("ltr", "rtl")
READER_MODES = ("single", "double", "webtoon")  # webtoon: every page in one vertical strip
READER_FITS = ("height", "width", "original")

GALLERY_FIELDS = """id title date details urls image_count rating100 organized
    studio { id name } performers { id name } tags { id name }
    files { path fingerprints { type value } } folder { path } cover { id }"""

_ids_cache: OrderedDict = OrderedDict()   # query key -> (at, [ids])
_pages_cache: OrderedDict = OrderedDict()  # gallery id -> (at, pages)
_lock = threading.Lock()
_favorite: list = [0.0, None]  # [at, the Favorite tag's id]


# ---- names --------------------------------------------------------------------------------------
def path_of(g: dict) -> str:
    return (g.get("files") or [{}])[0].get("path") or (g.get("folder") or {}).get("path") or ""


def checksum_of(g: dict) -> str | None:
    for f in g.get("files") or []:
        for fp in f.get("fingerprints") or []:
            if fp["type"] == "md5":
                return fp["value"]
    return None


_LEADING = re.compile(r"^\s*(\([^)]*\)|\[[^\]]*\])\s*")
_TRAILING = re.compile(r"\s*(\([^)]*\)|\[[^\]]*\]|\{[^}]*\})\s*$")


def display_name(g: dict) -> dict:
    """A readable name: the title, or else the file or folder name with the usual doujinshi
    decorations moved out: "(C84) [Circle (Artist)] Title (Series) [English]" gives the title
    "Title", with the circle and the series as labels."""
    if g.get("title"):
        return {"name": g["title"], "full": g["title"], "circle": None, "series": None}
    base = re.split(r"[\\/]", path_of(g).rstrip("\\/"))[-1]
    base = re.sub(r"\.(zip|cbz|rar|cbr|7z)$", "", base, flags=re.I)
    name, circle, series = base, None, None
    while m := _LEADING.match(name):
        group = m.group(1)
        if group.startswith("[") and circle is None:
            circle = group[1:-1].strip()
        name = name[m.end():]
    while m := _TRAILING.search(name):
        group = m.group(1)
        if group.startswith("(") and series is None:
            series = group[1:-1].strip()
        name = name[:m.start()]
    name = name.strip(" -_") or base
    return {"name": name, "full": base, "circle": circle, "series": series}


# ---- reading progress -------------------------------------------------------------------------
def read_seconds(gallery_ids: list[str] | None = None) -> dict[str, float]:
    """Time spent reading each gallery (all its sittings), for those read at all."""
    c = db.conn()
    if gallery_ids is None:
        rows = c.execute("SELECT gallery_id, SUM(seconds) FROM reading_sessions GROUP BY gallery_id")
    else:
        if not gallery_ids:
            return {}
        rows = c.execute(f"""SELECT gallery_id, SUM(seconds) FROM reading_sessions
                             WHERE gallery_id IN ({",".join("?" * len(gallery_ids))}) GROUP BY gallery_id""", gallery_ids)
    return {r[0]: r[1] for r in rows if r[1]}


def progress(gallery_ids: list[str]) -> dict[str, dict]:
    if not gallery_ids:
        return {}
    marks = ",".join("?" * len(gallery_ids))
    rows = db.conn().execute(
        f"""SELECT gallery_id, page, pages, finished, reads, in_progress, last_read FROM reading_progress
            WHERE gallery_id IN ({marks})""", gallery_ids).fetchall()
    seconds = read_seconds(gallery_ids)
    # rereading: finished before and partway through it again (it stays finished meanwhile).
    return {r["gallery_id"]: {"page": r["page"], "pages": r["pages"], "finished": bool(r["finished"]),
                              "rereading": bool(r["finished"] and r["in_progress"]), "reads": r["reads"],
                              "last_read": r["last_read"], "seconds": seconds.get(r["gallery_id"], 0)}
            for r in rows if r["last_read"] is not None or r["finished"]}


def _read_ids(status: str) -> list[str]:
    """Galleries read at all, in progress, or finished; most recently read first."""
    where = {"read": "last_read IS NOT NULL OR finished = 1", "reading": "last_read IS NOT NULL AND finished = 0",
             "finished": "finished = 1"}[status]
    return [r[0] for r in db.conn().execute(
        f"SELECT gallery_id FROM reading_progress WHERE {where} ORDER BY last_read DESC")]


# ---- favorites (the Favorite tag) -------------------------------------------------------------
def favorite_tag_id(client: StashClient, create: bool = False) -> str | None:
    """The Favorite tag's id (by name, whatever its case), making it when asked and it's missing."""
    with _lock:
        if _favorite[1] and time.time() - _favorite[0] < FAVORITE_SECONDS:
            return _favorite[1]
    found = client.gql("query($n: String!) { findTags(tag_filter: {name: {value: $n, modifier: EQUALS}}) { tags { id } } }",
                       {"n": FAVORITE_TAG})["findTags"]["tags"]
    tag_id = found[0]["id"] if found else client.create_tag(FAVORITE_TAG)["id"] if create else None
    with _lock:
        _favorite[:] = [time.time(), tag_id]
    return tag_id


def is_favorite(g: dict) -> bool:
    return any(t["name"].casefold() == FAVORITE_TAG.casefold() for t in g.get("tags") or [])


def set_favorite(client: StashClient, gallery_id: str, on: bool) -> None:
    """Adds or removes the Favorite tag (only that one: its other tags are left as they are)."""
    tag_id = favorite_tag_id(client, create=on)
    if tag_id is None:
        return  # no Favorite tag: nothing to remove
    client.gql("mutation($i: BulkGalleryUpdateInput!) { bulkGalleryUpdate(input: $i) { id } }",
               {"i": {"ids": [gallery_id], "tag_ids": {"ids": [tag_id], "mode": "ADD" if on else "REMOVE"}}})


def set_image_favorite(client: StashClient, image_id: str, on: bool) -> None:
    """An image's favorite is the same Favorite tag (added or removed; its other tags stay)."""
    tag_id = favorite_tag_id(client, create=on)
    if tag_id is None:
        return
    client.gql("mutation($i: BulkImageUpdateInput!) { bulkImageUpdate(input: $i) { id } }",
               {"i": {"ids": [image_id], "tag_ids": {"ids": [tag_id], "mode": "ADD" if on else "REMOVE"}}})


def favorite_images(client: StashClient, gallery_id: str) -> list[str]:
    """The ids of a gallery's images that have the Favorite tag."""
    tag_id = favorite_tag_id(client)
    if tag_id is None:
        return []
    data = client.gql("""query($g: [ID!], $t: [ID!]) { findImages(filter: {per_page: -1}, image_filter: {
        galleries: {value: $g, modifier: INCLUDES}, tags: {value: $t, modifier: INCLUDES}}) { images { id } } }""",
                      {"g": [gallery_id], "t": [tag_id]})
    return [i["id"] for i in data["findImages"]["images"]]


def page_ratings(client: StashClient, gallery_id: str) -> dict[str, int]:
    """A gallery's rated images: id -> rating100 (asked fresh: ratings change while it's open)."""
    data = client.gql("""query($g: [ID!]) { findImages(filter: {per_page: -1}, image_filter: {
        galleries: {value: $g, modifier: INCLUDES}, rating100: {value: 0, modifier: NOT_NULL}}) { images { id rating100 } } }""",
                      {"g": [gallery_id]})
    return {i["id"]: i["rating100"] for i in data["findImages"]["images"] if i.get("rating100") is not None}


# ---- listing ----------------------------------------------------------------------------------
def _gallery_filter(q: dict) -> dict:
    f: dict = {}
    if q.get("studio"):
        f["studios"] = {"value": [q["studio"]], "modifier": "INCLUDES", "depth": 0}
    if q.get("performer"):
        f["performers"] = {"value": [q["performer"]], "modifier": "INCLUDES"}
    tags = [t for t in (q.get("tag"), q.get("favorite_tag")) if t]
    if tags:
        f["tags"] = {"value": tags, "modifier": "INCLUDES_ALL", "depth": 0}
    if q.get("rating"):  # at least this rating (0-100)
        f["rating100"] = {"value": int(q["rating"]) - 1, "modifier": "GREATER_THAN"}
    return f


def _find_filter(q: dict, page: int, per_page: int) -> dict:
    sort = SORTS.get(q.get("sort") or "added", "created_at")
    if sort == "random":
        sort = f"random_{int(q.get('seed') or 1)}"
    f = {"page": page, "per_page": per_page, "sort": sort, "direction": "ASC" if q.get("direction") == "asc" else "DESC"}
    if q.get("q"):
        f["q"] = q["q"]
    return f


def _all_ids(client: StashClient, q: dict) -> list[str]:
    """Every matching gallery's id in the chosen order (seconds on a big library: kept a while)."""
    key = tuple(sorted((k, str(v)) for k, v in q.items() if k not in ("status", "pending", "page", "per_page", "series_cards", "want", "collection")))
    with _lock:
        hit = _ids_cache.get(key)
        if hit and time.time() - hit[0] < IDS_SECONDS:
            return hit[1]
    data = client.gql("query($f: FindFilterType, $g: GalleryFilterType) { findGalleries(filter: $f, gallery_filter: $g) "
                      "{ galleries { id } } }", {"f": _find_filter(q, 1, -1), "g": _gallery_filter(q)})
    ids = [g["id"] for g in data["findGalleries"]["galleries"]]
    with _lock:
        _ids_cache[key] = (time.time(), ids)
        while len(_ids_cache) > 20:
            _ids_cache.popitem(last=False)
    return ids


_o_totals: tuple[float, dict[str, int]] | None = None  # (at, every gallery's O total), for the O order
O_SECONDS = 60


def o_totals(client: StashClient) -> dict[str, int]:
    """Every gallery's O total (only those with any), kept a minute or until an O changes."""
    global _o_totals
    with _lock:
        hit = _o_totals
    if hit and time.time() - hit[0] < O_SECONDS:
        return hit[1]
    totals = client.all_galleries_o_totals()
    with _lock:
        _o_totals = (time.time(), totals)
    return totals


def forget_o_totals() -> None:
    global _o_totals
    with _lock:
        _o_totals = None


def _by_ids(client: StashClient, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    # (Stash refuses an id given twice, as when two collections share a cover: ask for each once.)
    data = client.gql(f"query($i: [ID!]) {{ findGalleries(ids: $i, filter: {{per_page: -1}}) {{ galleries {{ {GALLERY_FIELDS} }} }} }}",
                      {"i": list(dict.fromkeys(ids))})
    by_id = {g["id"]: g for g in data["findGalleries"]["galleries"]}
    return [by_id[i] for i in ids if i in by_id]


def galleries(client: StashClient, q: dict) -> dict:
    """One page of galleries. Plain browsing pages through Stash; a reading-status filter or the
    "recently read", read time or O count order lists every match's id first (kept a few minutes) and pages here."""
    per_page = int(q.get("per_page") or 60)
    per_page = per_page if per_page in PER_PAGE else 60
    page = max(1, int(q.get("page") or 1))
    status = q.get("status") or ""
    if status not in STATUSES:
        status = ""
    if q.get("favorites"):
        q = {**q, "favorite_tag": favorite_tag_id(client)}
        if not q["favorite_tag"]:  # no Favorite tag yet: no favorites
            return {"count": 0, "page": 1, "pages": 1, "per_page": per_page, "items": []}
    waiting = q.get("pending") if q.get("pending") in pending.KINDS else ""
    if q.get("sort") == "o" and not get_settings().o_counter:
        q = {**q, "sort": "added"}
    # One card per series: a series shows once, at its first part's place in this order.
    in_series = None
    if q.get("series_cards"):
        from . import lists
        in_series = lists.series_ids() or None
    want_only = None  # only those in Want to Read, and/or in a collection
    if q.get("want") or q.get("collection"):
        from . import lists
        if q.get("want"):
            want_only = set(lists.want_ids())
        if q.get("collection"):
            inside = set(lists.item_ids(int(q["collection"])))
            want_only = inside if want_only is None else want_only & inside
        if not want_only:
            return {"count": 0, "page": 1, "pages": 1, "per_page": per_page, "items": []}
    if status or waiting or in_series or want_only or q.get("sort") in ("read", "time", "o"):
        # Only galleries with images waiting for review, or gallery tags to add (both kept in the app).
        keep = pending.gallery_ids(client, waiting) if waiting else None
        if q.get("sort") == "read":
            read = _read_ids("finished" if status == "finished" else "reading" if status == "reading" else "read")
            if status == "unread":
                read = []
            matching = set(_all_ids(client, {**q, "sort": "added"}))
            ids = [i for i in read if i in matching]
        elif q.get("sort") == "time":
            # By time spent reading (only those read, as Recently read lists them: one marked unread
            # isn't; ties most recently read first).
            secs = read_seconds()
            order = {i: n for n, i in enumerate(_read_ids("read"))}
            sign = 1 if q.get("direction") == "asc" else -1
            ids = sorted((i for i in secs if i in order), key=lambda i: (sign * secs[i], order[i]))
            matching = set(_all_ids(client, {**q, "sort": "added"}))
            wanted = set(_read_ids(status)) if status and status != "unread" else None
            ids = [i for i in ids if i in matching and (wanted is None or i in wanted)] if status != "unread" else []
        else:
            if q.get("sort") == "o":
                # By O total (the app adds them up: Stash has none for galleries); ties, and those
                # with none, newest first.
                all_ids = _all_ids(client, {**q, "sort": "added", "direction": "desc"})
                totals = o_totals(client)
                sign = 1 if q.get("direction") == "asc" else -1
                all_ids = sorted(all_ids, key=lambda i: sign * totals.get(i, 0))
            else:
                all_ids = _all_ids(client, q)
            if status == "unread":
                read = set(_read_ids("read"))
                ids = [i for i in all_ids if i not in read]
            elif status:
                wanted = set(_read_ids(status))
                ids = [i for i in all_ids if i in wanted]
            else:
                ids = all_ids
        if keep is not None:
            ids = [i for i in ids if i in keep]
        if want_only is not None:
            ids = [i for i in ids if i in want_only]
        if in_series:
            seen: set[int] = set()
            ids = [i for i in ids if i not in in_series or (in_series[i][0] not in seen and not seen.add(in_series[i][0]))]
        count = len(ids)
        pages = max(1, -(-count // per_page))
        page = min(page, pages)
        items = _by_ids(client, ids[(page - 1) * per_page: page * per_page])
    else:
        data = client.gql(f"query($f: FindFilterType, $g: GalleryFilterType) {{ findGalleries(filter: $f, gallery_filter: $g) "
                          f"{{ count galleries {{ {GALLERY_FIELDS} }} }} }}",
                          {"f": _find_filter(q, page, per_page), "g": _gallery_filter(q)})["findGalleries"]
        count, items = data["count"], data["galleries"]
        pages = max(1, -(-count // per_page))
        if page > pages and count:
            return galleries(client, {**q, "page": pages})
    marks = progress([g["id"] for g in items])
    cards = with_want(with_o(client, [summary(g, marks.get(g["id"])) for g in items]))
    if in_series:
        _series_cards(client, cards, in_series)
    return {"count": count, "page": page, "pages": pages, "per_page": per_page, "items": cards}


def _series_cards(client: StashClient, cards: list[dict], in_series: dict) -> None:
    """Turn the cards of galleries in a series into the series' card: {id, name, parts, read,
    finished, cover_image} under "series_card" (the gallery's own card stays for its cover)."""
    from . import lists
    wanted = {in_series[c["id"]][0] for c in cards if c["id"] in in_series}
    if not wanted:
        return
    members: dict[int, list[str]] = {}
    for gid, (sid, _) in in_series.items():
        if sid in wanted:
            members.setdefault(sid, []).append(gid)
    marks = progress([g for ids in members.values() for g in ids])
    covers = {}
    for sid in wanted:
        s = lists.get(sid)
        covers[sid] = (s, s["cover_id"] if s and s["cover_id"] in members[sid] else None)
    extra = [cov for _, cov in covers.values() if cov]
    cover_imgs = {c["id"]: c.get("cover_id") for c in cards}
    if extra:
        for g in _by_ids(client, [e for e in extra if e not in cover_imgs]):
            cover_imgs[g["id"]] = (g.get("cover") or {}).get("id")
    for c in cards:
        if c["id"] not in in_series:
            continue
        sid = in_series[c["id"]][0]
        s, cov = covers[sid]
        if not s:
            continue
        ids = members[sid]
        c["series_card"] = {"id": s["id"], "name": s["name"], "parts": len(ids),
                            "read": sum(1 for g in ids if g in marks),
                            "finished": sum(1 for g in ids if (marks.get(g) or {}).get("finished")),
                            "cover_image": cover_imgs.get(cov) if cov else c.get("cover_id")}


def cards_of(client: StashClient, ids: list[str], scores: list[float] | None = None) -> list[dict]:
    """Gallery cards for these galleries, in this order (with each one's likeness, when given)."""
    items = _by_ids(client, ids)
    marks = progress([g["id"] for g in items])
    score = dict(zip(ids, scores or []))
    return with_want(with_o(client, [{**summary(g, marks.get(g["id"])), **({"score": score[g["id"]]} if g["id"] in score else {})}
                                     for g in items]))


def with_want(cards: list[dict]) -> list[dict]:
    """Mark the gallery cards in Want to Read (their 🔖)."""
    from . import lists
    queued = set(lists.want_ids()) if cards else set()
    for c in cards:
        c["want"] = c["id"] in queued
    return cards


def with_o(client: StashClient, cards: list[dict]) -> list[dict]:
    """Each gallery card's O total (its images' O counts added up), when the O counter is on."""
    if cards and get_settings().o_counter:
        totals = client.galleries_o_totals([c["id"] for c in cards])
        for c in cards:
            c["o"] = totals.get(c["id"], 0)
    return cards


def summary(g: dict, mark: dict | None = None) -> dict:
    return {"id": g["id"], **display_name(g), "path": path_of(g), "pages": g["image_count"],
            "cover_id": (g.get("cover") or {}).get("id"), "rating100": g.get("rating100"), "organized": g.get("organized"),
            "studio": g.get("studio"), "date": g.get("date"), "favorite": is_favorite(g), "progress": mark}


# ---- one gallery ------------------------------------------------------------------------------
def _natural(path: str) -> list:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", path.lower())]


def _own_file(files: list[dict], gallery_path: str) -> dict:
    """The image's file inside this gallery: an image whose file is the same in several galleries
    (a scanlator's credit page, say) is one image with a file in each, listed in any order."""
    if gallery_path:
        inside = gallery_path.lower().rstrip("\\/")
        for f in files:
            p = (f.get("path") or "").lower()
            if p.startswith(inside) and p[len(inside):len(inside) + 1] in ("\\", "/"):
                return f
    return (files or [{}])[0]


def pages_of(client: StashClient, gallery_id: str) -> list[dict]:
    """The gallery's images in reading order: file names in natural order (2.jpg before 10.jpg)."""
    with _lock:
        hit = _pages_cache.get(gallery_id)
        if hit and time.time() - hit[0] < PAGES_SECONDS:
            return hit[1]
    data = client.gql(
        """query($g: [ID!], $id: ID!) { findGallery(id: $id) { files { path } folder { path } }
             findImages(filter: {per_page: -1, sort: "path", direction: ASC},
             image_filter: {galleries: {value: $g, modifier: INCLUDES}}) {
             images { id visual_files { __typename ... on ImageFile { path width height } ... on VideoFile { path width height } } } } }""",
        {"g": [gallery_id], "id": gallery_id})
    own = path_of(data.get("findGallery") or {})
    pages = []
    for img in data["findImages"]["images"]:
        f = _own_file(img.get("visual_files") or [], own)
        pages.append({"id": img["id"], "w": f.get("width") or 0, "h": f.get("height") or 0,
                      "clip": f.get("__typename") == "VideoFile", "_path": f.get("path") or ""})
    pages.sort(key=lambda p: _natural(p["_path"]))
    for p in pages:
        del p["_path"]
    with _lock:
        _pages_cache[gallery_id] = (time.time(), pages)
        while len(_pages_cache) > 50:
            _pages_cache.popitem(last=False)
    return pages


def get_gallery(client: StashClient, gallery_id: str) -> dict | None:
    return client.gql(f"query($id: ID!) {{ findGallery(id: $id) {{ {GALLERY_FIELDS} }} }}", {"id": gallery_id})["findGallery"]


def gallery(client: StashClient, gallery_id: str) -> dict | None:
    g = get_gallery(client, gallery_id)
    if g is None:
        return None
    row = db.conn().execute("SELECT * FROM reading_progress WHERE gallery_id = ?", (gallery_id,)).fetchone()
    return {**summary(g, progress([gallery_id]).get(gallery_id)), "details": g.get("details"),
            "title": g.get("title") or "", "urls": g.get("urls") or [],
            "performers": g.get("performers") or [], "tags": g.get("tags") or [],
            "page_list": pages_of(client, gallery_id), "prefs": _prefs(row), "defaults": reader_defaults(),
            "position": row["page"] if row else 0, "want": _queued(gallery_id)}


def _queued(gallery_id: str) -> bool:
    from . import lists
    return gallery_id in lists.want_ids()


def gallery_summary(client: StashClient, gallery_id: str) -> dict | None:
    """A gallery's card, with where reading goes on from (for Continue elsewhere)."""
    found = _by_ids(client, [gallery_id])
    if not found:
        return None
    row = db.conn().execute("SELECT page FROM reading_progress WHERE gallery_id = ?", (gallery_id,)).fetchone()
    return {**summary(found[0], progress([gallery_id]).get(gallery_id)), "position": row["page"] if row else 0}


def update_gallery(client: StashClient, gallery_id: str, rating100: int | None = None, clear_rating: bool = False,
                   organized: bool | None = None, favorite: bool | None = None) -> None:
    if favorite is not None:
        set_favorite(client, gallery_id, favorite)
    inp: dict = {"id": gallery_id}
    if rating100 is not None or clear_rating:
        inp["rating100"] = None if clear_rating else max(0, min(100, int(rating100)))
    if organized is not None:
        inp["organized"] = organized
    if len(inp) > 1:
        client.gql("mutation($i: GalleryUpdateInput!) { galleryUpdate(input: $i) { id } }", {"i": inp})


# ---- editing a gallery (its page's Edit form) ---------------------------------------------------
DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def _entry_id(client: StashClient, kind: str, entry: dict, made: dict) -> str:
    """An entry's id: {"id": …}, or {"name": …} for one to find by name or make (recorded in made)."""
    if entry.get("id"):
        return str(entry["id"])
    name = " ".join(str(entry.get("name") or "").split())
    if not name:
        raise ValueError(f"A new {kind} needs a name")
    if kind == "tag":
        found = client.lookup_tag(name)
        if found:
            return found["id"]
        new = client.create_tag(name)
    elif kind == "performer":
        found = client.lookup_performer(name)
        if found:
            return found["id"]
        new = client.create_performer(name)
    else:
        from .studios import _studio_for  # (finds one by name or alias, else makes it)
        sid, created = _studio_for(client, None, name)
        if not created:
            return sid
        new = {"id": sid, "name": name}
    made.setdefault(kind + "s", []).append({"id": new["id"], "name": new.get("name") or name})
    return new["id"]


def edit_gallery(client: StashClient, gallery_id: str, changes: dict) -> dict:
    """Save the Edit form: only the fields given change. title, date ("" clears), details, urls,
    studio (an entry or None), performers and tags (lists of entries), cover (an image id, or
    "" for Stash's own). New tags, performers and studios are made first; returns what was made."""
    if get_gallery(client, gallery_id) is None:
        raise LookupError("No such gallery")
    inp: dict = {"id": gallery_id}
    if "title" in changes:
        inp["title"] = (changes["title"] or "").strip()
    if "date" in changes:
        date = (changes["date"] or "").strip()
        if date and not DATE_RE.match(date):
            raise ValueError("Give the date as YYYY-MM-DD")
        inp["date"] = date or None
    if "details" in changes:
        inp["details"] = (changes["details"] or "").strip() or None
    if "urls" in changes:
        inp["urls"] = list(dict.fromkeys(u.strip() for u in changes["urls"] or [] if u and u.strip()))
    made: dict = {}
    if "studio" in changes:
        inp["studio_id"] = _entry_id(client, "studio", changes["studio"], made) if changes["studio"] else None
    for kind in ("performer", "tag"):
        if kind + "s" in changes:
            inp[kind + "_ids"] = list(dict.fromkeys(_entry_id(client, kind, e, made) for e in changes[kind + "s"] or []))
    if len(inp) > 1:
        client.gql("mutation($i: GalleryUpdateInput!) { galleryUpdate(input: $i) { id } }", {"i": inp})
    if "cover" in changes:
        if changes["cover"]:
            client.gql("mutation($i: GallerySetCoverInput!) { setGalleryCover(input: $i) }",
                       {"i": {"gallery_id": gallery_id, "cover_image_id": str(changes["cover"])}})
        else:
            client.gql("mutation($i: GalleryResetCoverInput!) { resetGalleryCover(input: $i) }",
                       {"i": {"gallery_id": gallery_id}})
    with _lock:
        _ids_cache.clear()  # (a new title or date can move it in the lists)
    return made


# ---- reader choices ---------------------------------------------------------------------------
def reader_defaults() -> dict:
    s = get_settings()
    return {"direction": s.reader_direction, "mode": s.reader_mode, "fit": s.reader_fit, "cover_alone": s.reader_cover_alone}


def _prefs(row) -> dict:
    return json.loads(row["prefs"]) if row and row["prefs"] else {}


def _ensure_row(client: StashClient, gallery_id: str, pages: int, g: dict | None = None) -> None:
    c = db.conn()
    if c.execute("SELECT 1 FROM reading_progress WHERE gallery_id = ?", (gallery_id,)).fetchone():
        return
    g = g if g is not None else get_gallery(client, gallery_id) or {}
    c.execute("INSERT OR IGNORE INTO reading_progress (gallery_id, path, checksum, page, pages) VALUES (?, ?, ?, 0, ?)",
              (gallery_id, path_of(g), checksum_of(g), pages))


def set_prefs(client: StashClient, gallery_id: str, prefs: dict | None) -> dict:
    """This gallery's own reader choices (None: back to the Settings defaults)."""
    clean = None
    if prefs:
        clean = {}
        for key, allowed in (("direction", READER_DIRECTIONS), ("mode", READER_MODES), ("fit", READER_FITS)):
            if prefs.get(key) in allowed:
                clean[key] = prefs[key]
        if isinstance(prefs.get("cover_alone"), bool):
            clean["cover_alone"] = prefs["cover_alone"]
    _ensure_row(client, gallery_id, 0)
    db.conn().execute("UPDATE reading_progress SET prefs = ? WHERE gallery_id = ?",
                      (json.dumps(clean) if clean else None, gallery_id))
    return clean or {}


def save_position(client: StashClient, gallery_id: str, session: str, page: int, pages: int, shown: int,
                  finished: bool, now: float | None = None) -> None:
    """Where the reader is, and the sitting it belongs to: time between saves counts as reading
    unless it's a long gap (away from the screen); pages count when the page changes.
    Reaching the end counts a read once per read (a first read, or a reread under way); a gallery
    stays finished while it's read again."""
    now = now or time.time()
    page = max(0, min(page, max(pages - 1, 0)))
    c = db.conn()
    _ensure_row(client, gallery_id, pages)
    before = c.execute("SELECT finished, in_progress FROM reading_progress WHERE gallery_id = ?", (gallery_id,)).fetchone()
    if finished and (not before["finished"] or before["in_progress"]):  # a read counted: logged when
        c.execute("INSERT INTO reading_finishes (gallery_id, at, how) VALUES (?, ?, 'read')", (gallery_id, now))
    # (Every SET expression sees the row as it was before this update.)
    c.execute("""UPDATE reading_progress SET page = :page, pages = :pages, last_read = :now,
                 first_read = COALESCE(first_read, :now),
                 reads = reads + (:fin AND (finished = 0 OR in_progress = 1)),
                 finished = MAX(finished, :fin), in_progress = 1 - :fin
                 WHERE gallery_id = :id""",
              {"page": page, "pages": pages, "now": now, "fin": int(finished), "id": gallery_id})
    if finished:
        from . import lists
        lists.on_finished([gallery_id])
    s = c.execute("SELECT * FROM reading_sessions WHERE id = ?", (session,)).fetchone()
    if s is None:
        c.execute("""INSERT INTO reading_sessions (id, gallery_id, started, ended, first_page, last_page, turns,
                     pages_read, seconds) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0)""",
                  (session, gallery_id, now, now, page, page, shown))
        return
    if s["gallery_id"] != gallery_id:
        return
    gap = now - s["ended"]
    moved = page != s["last_page"]
    c.execute("""UPDATE reading_sessions SET ended = ?, last_page = ?, turns = turns + ?, pages_read = pages_read + ?,
                 seconds = seconds + ? WHERE id = ?""",
              (now, page, int(moved), shown if moved else 0, gap if 0 <= gap <= IDLE_SECONDS else 0, session))


def mark_read(client: StashClient, gallery_id: str, now: float | None = None, g: dict | None = None) -> None:
    """Finished without reading it here (no sitting is recorded); its place is kept. Counts a read
    unless it was finished already (and not being read again). g: the gallery, if already looked up."""
    now = now or time.time()
    g = g if g is not None else get_gallery(client, gallery_id) or {}
    _ensure_row(client, gallery_id, g.get("image_count") or 0, g)
    c = db.conn()
    before = c.execute("SELECT finished, in_progress FROM reading_progress WHERE gallery_id = ?", (gallery_id,)).fetchone()
    if not before["finished"] or before["in_progress"]:
        c.execute("INSERT INTO reading_finishes (gallery_id, at, how) VALUES (?, ?, 'marked')", (gallery_id, now))
    c.execute("""UPDATE reading_progress SET finished = 1, in_progress = 0,
                         reads = reads + (finished = 0 OR in_progress = 1),
                         last_read = ?, first_read = COALESCE(first_read, ?),
                         pages = CASE WHEN pages = 0 THEN ? ELSE pages END WHERE gallery_id = ?""",
                      (now, now, g.get("image_count") or 0, gallery_id))
    from . import lists
    lists.on_finished([gallery_id])


BULK_MAX = 1000  # galleries marked in one go


def mark_many(client: StashClient, gallery_ids: list[str], read: bool, now: float | None = None) -> int:
    """Mark several galleries read (looked up in Stash in one request) or unread. Returns how many."""
    ids = list(dict.fromkeys(str(i) for i in gallery_ids))[:BULK_MAX]
    if not read:
        for gid in ids:
            mark_unread(gid)
        return len(ids)
    now = now or time.time()
    found = {g["id"]: g for g in _by_ids(client, ids)}
    for gid in ids:
        if gid in found:
            mark_read(client, gid, now, found[gid])
    return sum(gid in found for gid in ids)


def mark_unread(gallery_id: str) -> None:
    """Forget where you are and that it was read, and when (the sittings and this gallery's reader
    choices stay)."""
    db.conn().execute("DELETE FROM reading_finishes WHERE gallery_id = ?", (gallery_id,))
    db.conn().execute("""UPDATE reading_progress SET page = 0, finished = 0, reads = 0, in_progress = 0,
                         first_read = NULL, last_read = NULL
                         WHERE gallery_id = ?""", (gallery_id,))
