"""The Library's tags: browsing them, and each one's page.

Stash can't list "tags on galleries or images" in one query at this size, so the list is every tag
with its counts (two quick queries, kept a minute), filtered, ordered and paged here. That also gives
the parent filter (a parent's children), searching names and aliases, and the orders Stash hasn't got:
your reading of a tag's galleries (app/people.py works it out per gallery tag) and 💦, the O counts of
the images with the tag added up (as Stash does for studios and performers)."""
from __future__ import annotations

import random
import threading
import time

from . import library, people
from .config import get_settings
from .stash import StashClient, StashError

KIND = "tag"
PER_PAGE = people.PER_PAGE
SHOW = ("any", "galleries", "images", "all")  # in use anywhere (the default), on galleries, on images, every tag
SORTS = ("name", "galleries", "images", "added", "read", "time", "o", "random")
READING = people.READING
LIST_SECONDS = 60
O_SECONDS = 300
IMAGES_STAND_IN = "images"  # (a stand-in from its images, for a tag on no gallery)

FIELDS = "id name aliases favorite created_at image_path parent_count child_count gallery_count parents { id }"
DETAIL_FIELDS = ("id name aliases description favorite image_path gallery_count image_count "
                 "parents { id name } children { id name gallery_count image_count }")

_lock = threading.Lock()
_tags: tuple[float, list[dict]] | None = None   # (at, every tag)
_o: tuple[float, dict[str, int]] | None = None  # (at, {tag id: O total})


def forget() -> None:
    """After a change (a favorite): the next list reads Stash again."""
    global _tags
    with _lock:
        _tags = None


def all_tags(client: StashClient) -> list[dict]:
    """Every tag: {id, name, aliases, favorite, added, picture?, parents, children, galleries, images}."""
    global _tags
    with _lock:
        hit = _tags
    if hit and time.time() - hit[0] < LIST_SECONDS:
        return hit[1]
    found = client.gql("{ findTags(filter: {per_page: -1}) { tags { %s } } }" % FIELDS)["findTags"]["tags"]
    images = {t["id"]: t["image_count"] for t in
              client.gql("{ findTags(filter: {per_page: -1}) { tags { id image_count } } }")["findTags"]["tags"]}
    tags = [{"id": t["id"], "name": t["name"], "aliases": t.get("aliases") or [], "favorite": bool(t.get("favorite")),
             "added": t.get("created_at") or "", "image_path": t.get("image_path"),
             "parents": [p["id"] for p in t.get("parents") or []], "children": t.get("child_count") or 0,
             "galleries": t.get("gallery_count") or 0, "images": images.get(t["id"], 0)} for t in found]
    with _lock:
        _tags = (time.time(), tags)
    return tags


def o_totals(client: StashClient) -> dict[str, int]:
    """{tag id: the O counts of its images added up}, for tags with any (one query over the images
    with an O). Empty when the O counter is off."""
    global _o
    if not get_settings().o_counter:
        return {}
    with _lock:
        hit = _o
    if hit and time.time() - hit[0] < O_SECONDS:
        return hit[1]
    data = client.gql("""{ findImages(filter: {per_page: -1}, image_filter: {o_counter: {value: 0, modifier: GREATER_THAN}})
                         { images { o_counter tags { id } } } }""")
    totals: dict[str, int] = {}
    for img in data["findImages"]["images"]:
        for t in img.get("tags") or []:
            totals[t["id"]] = totals.get(t["id"], 0) + (img.get("o_counter") or 0)
    with _lock:
        _o = (time.time(), totals)
    return totals


def forget_o() -> None:
    global _o
    with _lock:
        _o = None


# ---- pictures ---------------------------------------------------------------------------------
def stand_ins(client: StashClient, tags: list[dict]) -> dict[str, str | None]:
    """A picture for each tag without its own: its first gallery's cover, or for a tag on no gallery
    its first image (both the oldest in Stash, so the same each time)."""
    on_galleries = [t["id"] for t in tags if t["galleries"]]
    out = people.stand_ins(client, KIND, on_galleries) if on_galleries else {}
    rest = [t["id"] for t in tags if not t["galleries"] and t["images"]]
    now = time.time()
    with people._lock:
        for i in rest:
            v = people._stand_ins.get((IMAGES_STAND_IN, i))
            if v and now - v[0] < people.STAND_IN_SECONDS:
                out[i] = v[1]
    missing = [i for i in rest if i not in out]
    if missing:
        parts = [f"""e{n}: findImages(filter: {{per_page: 1, sort: "created_at", direction: ASC}},
                     image_filter: $i{n}) {{ images {{ id }} }}""" for n in range(len(missing))]
        decl = ", ".join(f"$i{n}: ImageFilterType" for n in range(len(missing)))
        data = client.gql(f"query({decl}) {{ {' '.join(parts)} }}",
                          {f"i{n}": {"tags": {"value": [i], "modifier": "INCLUDES", "depth": 0}} for n, i in enumerate(missing)})
        with people._lock:
            for n, i in enumerate(missing):
                found = data[f"e{n}"]["images"]
                out[i] = found[0]["id"] if found else None
                people._stand_ins[(IMAGES_STAND_IN, i)] = (now, out[i])
    return out


def card(t: dict, stats: dict | None, stand_in: str | None, o: int | None = None) -> dict:
    own = people.has_picture(t)
    version = (t.get("image_path") or "").partition("?t=")[2].partition("&")[0]
    out = {"id": t["id"], "kind": KIND, "name": t["name"], "disambiguation": None, "aliases": t["aliases"],
           "picture": f"/api/library/picture/tag/{t['id']}?t={version}" if own else None,
           "stand_in": None if own else stand_in, "galleries": t["galleries"], "images": t["images"],
           "rating100": None, "favorite": t["favorite"], "children": t["children"],
           "reading": {k: v for k, v in (stats or {}).items() if k != "continue"} or None}
    if o is not None:
        out["o"] = o
    return out


# ---- listing ----------------------------------------------------------------------------------
def entities(client: StashClient, q: dict) -> dict:
    """One page of tags."""
    per_page = int(q.get("per_page") or 60)
    per_page = per_page if per_page in PER_PAGE else 60
    page = max(1, int(q.get("page") or 1))
    show = q.get("show") if q.get("show") in SHOW else "any"
    status = q.get("reading") if q.get("reading") in READING else ""
    sort = q.get("sort") if q.get("sort") in SORTS else "name"
    desc = q.get("direction") == "desc"
    tags = all_tags(client)
    stats = people.reading(client, KIND)
    o = o_totals(client)

    in_use = {"any": lambda t: t["galleries"] or t["images"], "galleries": lambda t: t["galleries"],
              "images": lambda t: t["images"], "all": lambda t: True}[show]
    keep = {"read": lambda s: s, "reading": lambda s: s and s["reading"], "finished": lambda s: s and s["finished"],
            "unread": lambda s: not s, "": lambda s: True}[status]
    text = (q.get("q") or "").strip().casefold()
    parent = q.get("parent") or ""
    items = [t for t in tags if in_use(t) and keep(stats.get(t["id"]))
             and (not parent or parent in t["parents"])
             and (not q.get("favorites") or t["favorite"])
             and (not text or text in t["name"].casefold() or any(text in a.casefold() for a in t["aliases"]))]

    items.sort(key=lambda t: t["name"].casefold())  # (ties go by name)
    if sort == "random":
        random.Random(int(q.get("seed") or 1)).shuffle(items)
    elif sort == "read":  # those read most recently first; the rest (unread) aren't listed
        items = sorted((t for t in items if t["id"] in stats), key=lambda t: stats[t["id"]]["last_read"], reverse=desc)
    elif sort == "time":  # by time spent reading their galleries; only those read from
        sign = -1 if desc else 1
        items = sorted((t for t in items if t["id"] in stats and stats[t["id"]]["seconds"]),
                       key=lambda t: (sign * stats[t["id"]]["seconds"], -stats[t["id"]]["last_read"]))
    elif sort == "o":  # only those with a 💦
        items = sorted((t for t in items if o.get(t["id"])), key=lambda t: o[t["id"]], reverse=desc)
    else:
        field = {"name": None, "galleries": "galleries", "images": "images", "added": "added"}[sort]
        if field:
            items.sort(key=lambda t: t[field], reverse=desc)
        elif desc:
            items.reverse()

    count = len(items)
    pages = max(1, -(-count // per_page))
    page = min(page, pages)
    shown = items[(page - 1) * per_page: page * per_page]
    covers = stand_ins(client, [t for t in shown if not people.has_picture(t)])
    return {"count": count, "page": page, "pages": pages, "per_page": per_page,
            "items": [card(t, stats.get(t["id"]), covers.get(t["id"]), o.get(t["id"], 0) if o else None) for t in shown]}


# ---- one tag ----------------------------------------------------------------------------------
def entity(client: StashClient, tag_id: str) -> dict | None:
    try:
        found = client.gql("query($i: [ID!]) { findTags(ids: $i) { tags { %s } } }" % DETAIL_FIELDS,
                           {"i": [tag_id]})["findTags"]["tags"]
    except StashError as e:
        if "not found" in str(e):  # Stash's answer for an id it hasn't got
            return None
        raise
    if not found:
        return None
    t = found[0]
    base = {"id": t["id"], "name": t["name"], "aliases": t.get("aliases") or [], "favorite": bool(t.get("favorite")),
            "image_path": t.get("image_path"), "galleries": t.get("gallery_count") or 0,
            "images": t.get("image_count") or 0, "children": len(t.get("children") or [])}
    stats = people.reading(client, KIND).get(tag_id)
    stand_in = None if people.has_picture(base) else stand_ins(client, [base]).get(tag_id)
    o = o_totals(client)
    out = {**card(base, stats, stand_in, o.get(tag_id, 0) if get_settings().o_counter else None),
           "description": t.get("description") or None,
           "parents": sorted(t.get("parents") or [], key=lambda p: p["name"].casefold()),
           "child_tags": sorted(({"id": c["id"], "name": c["name"], "galleries": c.get("gallery_count") or 0,
                                  "images": c.get("image_count") or 0} for c in t.get("children") or []),
                                key=lambda c: c["name"].casefold()),
           "continue": None}
    if stats and stats.get("continue"):
        g = library.gallery_summary(client, stats["continue"])
        if g:
            out["continue"] = library.with_o(client, [g])[0]
    return out


def update(client: StashClient, tag_id: str, favorite: bool | None = None) -> None:
    if favorite is None:
        return
    client.gql("mutation($i: TagUpdateInput!) { tagUpdate(input: $i) { id } }", {"i": {"id": tag_id, "favorite": favorite}})
    forget()
