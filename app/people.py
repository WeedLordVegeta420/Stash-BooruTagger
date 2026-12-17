"""The library's studios and performers: browsing them, and each one's page.

Everything comes from Stash, apart from reading: how many of each one's galleries you've read,
finished or are partway through, worked out from the reading kept in the app's database (see
app/library.py) and which studio and performers each read gallery has."""
from __future__ import annotations

import threading
import time
from collections import Counter

from . import db, library
from .config import get_settings
from .stash import StashClient, StashError

KINDS = ("studio", "performer")
PER_PAGE = (30, 60, 100)
SORTS = {"name": "name", "galleries": "galleries_count", "images": "images_count", "rating": "rating",
         "added": "created_at", "random": "random"}
READING = ("read", "reading", "finished", "unread")
CHARACTERS = 12          # the most frequent performers shown on a studio's page
OWNERS_SECONDS = 600     # which studio and performers a read gallery has: reused this long
STAND_IN_SECONDS = 3600  # a stand-in picture (its first gallery's cover): reused this long
CHARACTERS_SECONDS = 600
TOP_TAGS = 20            # the most used tags shown on a studio's or performer's page
TAG_SAMPLE = 5000        # tagged images counted for them (a random sample when there are more)
TAGS_SECONDS = 600

FIELDS = {
    "studio": "id name aliases image_path gallery_count image_count rating100 favorite",
    "performer": "id name disambiguation alias_list image_path gallery_count image_count rating100 favorite",
}
DETAIL_FIELDS = {
    "studio": FIELDS["studio"] + " o_counter details urls tags { id name } parent_studio { id name } child_studios { id name gallery_count }",
    "performer": FIELDS["performer"] + " o_counter details urls tags { id name }",
}
_GQL = {"studio": ("findStudios", "studios", "StudioFilterType", "studio_filter"),
        "performer": ("findPerformers", "performers", "PerformerFilterType", "performer_filter")}

_lock = threading.Lock()
_owners: dict[str, tuple[float, str | None, list[str]]] = {}  # gallery id -> (at, studio id, performer ids)
_stand_ins: dict[tuple[str, str], tuple[float, str | None]] = {}  # (kind, id) -> (at, cover image id)
_characters: dict[str, tuple[float, list[tuple[str, int]]]] = {}  # studio id -> (at, [(performer id, galleries)])
_top_tags: dict[tuple[str, str], tuple[float, dict]] = {}  # (kind, id) -> (at, top_tags() result)


def _galleries_of(kind: str, entity_id: str) -> dict:
    """A GalleryFilterType for one studio's or performer's galleries (not a parent studio's children's)."""
    if kind == "studio":
        return {"studios": {"value": [entity_id], "modifier": "INCLUDES", "depth": 0}}
    return {"performers": {"value": [entity_id], "modifier": "INCLUDES"}}


# ---- reading, per studio or performer ---------------------------------------------------------
def _owners_of(client: StashClient, gallery_ids: list[str]) -> dict[str, tuple[str | None, list[str]]]:
    now = time.time()
    with _lock:
        known = {g: (v[1], v[2]) for g in gallery_ids if (v := _owners.get(g)) and now - v[0] < OWNERS_SECONDS}
    missing = [g for g in gallery_ids if g not in known]
    if missing:
        data = client.gql("query($i: [ID!]) { findGalleries(ids: $i, filter: {per_page: -1}) "
                          "{ galleries { id studio { id } performers { id } } } }", {"i": missing})
        with _lock:
            for g in data["findGalleries"]["galleries"]:
                owner = ((g.get("studio") or {}).get("id"), [p["id"] for p in g.get("performers") or []])
                _owners[g["id"]] = (now, *owner)
                known[g["id"]] = owner
    return known


def reading(client: StashClient, kind: str) -> dict[str, dict]:
    """For each studio (or performer) with a gallery you've read: how many read at all, finished and
    in progress (a first read or a reread under way), when last read, and the gallery to continue."""
    rows = db.conn().execute(
        """SELECT gallery_id, finished, in_progress, last_read FROM reading_progress
           WHERE last_read IS NOT NULL OR finished = 1""").fetchall()
    owners = _owners_of(client, [r["gallery_id"] for r in rows])
    out: dict[str, dict] = {}
    for r in rows:
        studio, performers = owners.get(r["gallery_id"], (None, []))
        for eid in ([studio] if studio else []) if kind == "studio" else performers:
            s = out.setdefault(eid, {"read": 0, "finished": 0, "reading": 0, "last_read": 0.0, "continue": None,
                                     "_continue_at": -1.0})
            s["read"] += 1
            s["finished"] += bool(r["finished"])
            under_way = r["last_read"] is not None and (not r["finished"] or r["in_progress"])
            s["reading"] += under_way
            s["last_read"] = max(s["last_read"], r["last_read"] or 0.0)
            if under_way and r["last_read"] > s["_continue_at"]:
                s["continue"], s["_continue_at"] = r["gallery_id"], r["last_read"]
    for s in out.values():
        del s["_continue_at"]
    return out


# ---- pictures ---------------------------------------------------------------------------------
def has_picture(e: dict) -> bool:
    """Stash hands out a generated placeholder (marked default=true) when there's no picture."""
    path = e.get("image_path") or ""
    return bool(path) and "default=true" not in path


def stand_ins(client: StashClient, kind: str, ids: list[str]) -> dict[str, str | None]:
    """The cover of each one's first gallery (the oldest in Stash: the same picture every time),
    for those with no picture of their own. One request for the lot."""
    now = time.time()
    with _lock:
        out = {i: v[1] for i in ids if (v := _stand_ins.get((kind, i))) and now - v[0] < STAND_IN_SECONDS}
    missing = [i for i in ids if i not in out]
    if missing:
        parts = [f"""e{n}: findGalleries(filter: {{per_page: 1, sort: "created_at", direction: ASC}},
                     gallery_filter: $g{n}) {{ galleries {{ cover {{ id }} }} }}""" for n in range(len(missing))]
        decl = ", ".join(f"$g{n}: GalleryFilterType" for n in range(len(missing)))
        data = client.gql(f"query({decl}) {{ {' '.join(parts)} }}",
                          {f"g{n}": _galleries_of(kind, i) for n, i in enumerate(missing)})
        with _lock:
            for n, i in enumerate(missing):
                found = data[f"e{n}"]["galleries"]
                out[i] = ((found[0].get("cover") or {}).get("id")) if found else None
                _stand_ins[(kind, i)] = (now, out[i])
    return out


def picture_url(client: StashClient, kind: str, entity_id: str) -> str | None:
    q, key, _, _ = _GQL[kind]
    data = client.gql(f"query($i: [ID!]) {{ {q}(ids: $i) {{ {key} {{ image_path }} }} }}", {"i": [entity_id]})[q][key]
    return data[0]["image_path"] if data and has_picture(data[0]) else None


def card(e: dict, kind: str, stats: dict | None, stand_in: str | None) -> dict:
    own = has_picture(e)
    version = (e.get("image_path") or "").partition("?t=")[2].partition("&")[0]
    return {"id": e["id"], "kind": kind, "name": e["name"], "disambiguation": e.get("disambiguation") or None,
            "aliases": e.get("aliases") or e.get("alias_list") or [],
            "picture": f"/api/library/picture/{kind}/{e['id']}?t={version}" if own else None,
            "stand_in": None if own else stand_in,
            "galleries": e.get("gallery_count") or 0, "images": e.get("image_count") or 0,
            "rating100": e.get("rating100"), "favorite": bool(e.get("favorite")),
            "reading": {k: v for k, v in (stats or {}).items() if k != "continue"} or None}


# ---- listing ----------------------------------------------------------------------------------
def _filter(kind: str, q: dict) -> dict:
    f: dict = {}
    if not q.get("empty"):  # those with no galleries are left out unless asked for
        f["gallery_count"] = {"value": 0, "modifier": "GREATER_THAN"}
    if q.get("favorites"):
        f["favorite" if kind == "studio" else "filter_favorites"] = True
    if q.get("rating"):
        f["rating100"] = {"value": int(q["rating"]) - 1, "modifier": "GREATER_THAN"}
    return f


def _find(q: dict, page: int, per_page: int) -> dict:
    sort = SORTS.get(q.get("sort") or "name", "name")
    if sort == "random":
        sort = f"random_{int(q.get('seed') or 1)}"
    f = {"page": page, "per_page": per_page, "sort": sort,
         "direction": "DESC" if q.get("direction") == "desc" else "ASC"}
    if q.get("q"):
        f["q"] = q["q"]
    return f


def _by_ids(client: StashClient, kind: str, ids: list[str], fields: str) -> list[dict]:
    if not ids:
        return []
    q, key, _, _ = _GQL[kind]
    found = client.gql(f"query($i: [ID!]) {{ {q}(ids: $i, filter: {{per_page: -1}}) {{ {key} {{ {fields} }} }} }}",
                       {"i": ids})[q][key]
    by_id = {e["id"]: e for e in found}
    return [by_id[i] for i in ids if i in by_id]


def entities(client: StashClient, kind: str, q: dict) -> dict:
    """One page of studios or performers. A reading filter or the "recently read" order lists every
    match's id first (a few thousand at most) and pages here; otherwise Stash pages."""
    per_page = int(q.get("per_page") or 60)
    per_page = per_page if per_page in PER_PAGE else 60
    page = max(1, int(q.get("page") or 1))
    status = q.get("reading") if q.get("reading") in READING else ""
    gql, key, ftype, fname = _GQL[kind]
    stats = reading(client, kind)
    if status or q.get("sort") == "read":
        data = client.gql(f"query($f: FindFilterType, $e: {ftype}) {{ {gql}(filter: $f, {fname}: $e) {{ {key} {{ id }} }} }}",
                          {"f": _find({**q, "sort": "name" if q.get("sort") == "read" else q.get("sort")}, 1, -1),
                           "e": _filter(kind, q)})
        ids = [e["id"] for e in data[gql][key]]
        keep = {"read": lambda s: s, "reading": lambda s: s and s["reading"], "finished": lambda s: s and s["finished"],
                "unread": lambda s: not s, "": lambda s: True}[status]
        ids = [i for i in ids if keep(stats.get(i))]
        if q.get("sort") == "read":  # those read most recently first; the rest (unread) aren't listed
            ids = sorted((i for i in ids if i in stats), key=lambda i: stats[i]["last_read"],
                         reverse=q.get("direction") != "asc")
        count = len(ids)
        pages = max(1, -(-count // per_page))
        page = min(page, pages)
        items = _by_ids(client, kind, ids[(page - 1) * per_page: page * per_page], FIELDS[kind])
    else:
        data = client.gql(f"query($f: FindFilterType, $e: {ftype}) {{ {gql}(filter: $f, {fname}: $e) "
                          f"{{ count {key} {{ {FIELDS[kind]} }} }} }}",
                          {"f": _find(q, page, per_page), "e": _filter(kind, q)})[gql]
        count, items = data["count"], data[key]
        pages = max(1, -(-count // per_page))
        if page > pages and count:
            return entities(client, kind, {**q, "page": pages})
    covers = stand_ins(client, kind, [e["id"] for e in items if not has_picture(e) and e.get("gallery_count")])
    return {"count": count, "page": page, "pages": pages, "per_page": per_page,
            "items": [card(e, kind, stats.get(e["id"]), covers.get(e["id"])) for e in items]}


# ---- one studio or performer ------------------------------------------------------------------
def characters(client: StashClient, studio_id: str) -> list[dict]:
    """The performers in most of a studio's galleries, with how many of its galleries each is in."""
    now = time.time()
    with _lock:
        hit = _characters.get(studio_id)
    if hit and now - hit[0] < CHARACTERS_SECONDS:
        top = hit[1]
    else:
        data = client.gql("query($g: GalleryFilterType) { findGalleries(filter: {per_page: -1}, gallery_filter: $g) "
                          "{ galleries { performers { id } } } }", {"g": _galleries_of("studio", studio_id)})
        counts = Counter(p["id"] for g in data["findGalleries"]["galleries"] for p in g.get("performers") or [])
        top = counts.most_common(CHARACTERS)
        with _lock:
            _characters[studio_id] = (now, top)
    found = _by_ids(client, "performer", [i for i, _ in top], FIELDS["performer"])
    covers = stand_ins(client, "performer", [e["id"] for e in found if not has_picture(e) and e.get("gallery_count")])
    n = dict(top)
    return [{**card(e, "performer", None, covers.get(e["id"])), "here": n[e["id"]]} for e in found]


def top_tags(client: StashClient, kind: str, entity_id: str) -> dict:
    """The tags on most of its tagged images (the tags the tagger adds), each with the share of
    those images it's on. Counted over all of them, or a random sample of TAG_SAMPLE when there are
    more. The marker tag (on every image the app tagged) is left out."""
    now = time.time()
    with _lock:
        hit = _top_tags.get((kind, entity_id))
    if hit and now - hit[0] < TAGS_SECONDS:
        return hit[1]
    owner = {"studios": {"value": [entity_id], "modifier": "INCLUDES", "depth": 0}} if kind == "studio" \
        else {"performers": {"value": [entity_id], "modifier": "INCLUDES"}}
    data = client.gql(
        """query($i: ImageFilterType, $t: ImageFilterType, $n: Int) {
             all: findImages(filter: {per_page: 0}, image_filter: $i) { count }
             tagged: findImages(filter: {per_page: $n, sort: "random_1"}, image_filter: $t) { count images { tags { id name } } } }""",
        {"i": owner, "t": {**owner, "tag_count": {"value": 0, "modifier": "GREATER_THAN"}}, "n": TAG_SAMPLE})
    marker = (get_settings().marker_tag or "").strip().casefold()
    images = data["tagged"]["images"]
    counts: Counter = Counter()
    names: dict[str, str] = {}
    for img in images:
        for t in img.get("tags") or []:
            if t["name"].casefold() != marker:
                counts[t["id"]] += 1
                names[t["id"]] = t["name"]
    out = {"images": data["all"]["count"], "tagged": data["tagged"]["count"], "counted": len(images),
           "tags": [{"id": i, "name": names[i], "count": n, "share": n / len(images)}
                    for i, n in counts.most_common(TOP_TAGS)]}
    with _lock:
        _top_tags[(kind, entity_id)] = (now, out)
    return out


def entity(client: StashClient, kind: str, entity_id: str) -> dict | None:
    try:
        found = _by_ids(client, kind, [entity_id], DETAIL_FIELDS[kind])
    except StashError as e:
        if "not found" in str(e):  # Stash's answer for an id it hasn't got
            return None
        raise
    if not found:
        return None
    e = found[0]
    stats = reading(client, kind).get(entity_id)
    stand_in = None if has_picture(e) else stand_ins(client, kind, [entity_id]).get(entity_id)
    out = {**card(e, kind, stats, stand_in), "details": e.get("details") or None, "urls": e.get("urls") or [],
           "tags": e.get("tags") or [], "parent": e.get("parent_studio"),
           "children": sorted(e.get("child_studios") or [], key=lambda c: c["name"].casefold()), "continue": None}
    if get_settings().o_counter:  # Stash's own total (images with this studio or performer)
        out["o"] = e.get("o_counter") or 0
    if stats and stats.get("continue"):
        g = library.gallery_summary(client, stats["continue"])
        if g:
            out["continue"] = library.with_o(client, [g])[0]
    if kind == "studio":
        out["characters"] = characters(client, entity_id)
    return out


def update(client: StashClient, kind: str, entity_id: str, rating100: int | None = None, clear_rating: bool = False,
           favorite: bool | None = None) -> None:
    inp: dict = {"id": entity_id}
    if clear_rating:
        inp["rating100"] = None
    elif rating100 is not None:
        inp["rating100"] = max(1, min(100, rating100))
    if favorite is not None:
        inp["favorite"] = favorite
    if len(inp) > 1:
        name = "studioUpdate" if kind == "studio" else "performerUpdate"
        itype = "StudioUpdateInput" if kind == "studio" else "PerformerUpdateInput"
        client.gql(f"mutation($i: {itype}!) {{ {name}(input: $i) {{ id }} }}", {"i": inp})
