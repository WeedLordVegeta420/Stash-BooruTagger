"""Editing many galleries at once (the Library's ☑ Select → ✎ Edit…): add or take off tags and
performers, set or clear the studio and the rating, mark them favorite or organized.

What the selected galleries have now (summary) lets the dialog offer the tags and performers to take
off. Before writing, each gallery's fields are noted, so Undo can put back what changed (only the
fields this edit touched, so another edit made since in other fields stays). Adding and taking off use
Stash's bulkGalleryUpdate; clearing a studio or a rating, and Undo, go gallery by gallery.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import Counter

from . import autorate, library
from .stash import StashClient

CHUNK = 500              # galleries a request
UNDO_SECONDS = 3600      # how long an edit can be undone (kept in memory: a restart forgets it)
FIELDS = "id tags { id name } performers { id name disambiguation } studio { id name } rating100 organized"

_undo: dict[str, tuple[float, dict, dict, dict]] = {}   # token -> (at, gallery id -> fields before, what changed,
                                                         # gallery id -> the app's own rating record before)
_undo_lock = threading.Lock()


def _read(client: StashClient, ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), CHUNK):
        out += client.gql(f"query($ids: [ID!]) {{ findGalleries(ids: $ids, filter: {{per_page: -1}}) {{ galleries {{ {FIELDS} }} }} }}",
                          {"ids": ids[i:i + CHUNK]})["findGalleries"]["galleries"]
    return out


def summary(client: StashClient, ids: list[str]) -> dict:
    """What the selected galleries have: each tag, performer and studio with how many have it, and
    how many are rated, favorites and organized."""
    got = _read(client, list(dict.fromkeys(ids)))
    fav = library.favorite_tag_id(client)
    tags, perfs, studios, names = Counter(), Counter(), Counter(), {}
    for g in got:
        for t in g.get("tags") or []:
            if t["id"] != fav:
                tags[t["id"]] += 1
                names[("t", t["id"])] = t["name"]
        for p in g.get("performers") or []:
            perfs[p["id"]] += 1
            names[("p", p["id"])] = p["name"] + (f" ({p['disambiguation']})" if p.get("disambiguation") else "")
        if g.get("studio"):
            studios[g["studio"]["id"]] += 1
            names[("s", g["studio"]["id"])] = g["studio"]["name"]
    listed = lambda counter, k: [{"id": i, "name": names[(k, i)], "count": n}  # noqa: E731
                                 for i, n in sorted(counter.items(), key=lambda kv: (-kv[1], names[(k, kv[0])].casefold()))]
    return {"count": len(got), "tags": listed(tags, "t"), "performers": listed(perfs, "p"), "studios": listed(studios, "s"),
            "no_studio": sum(1 for g in got if not g.get("studio")),
            "rated": sum(1 for g in got if g.get("rating100")),
            "favorites": sum(1 for g in got if fav and any(t["id"] == fav for t in g.get("tags") or [])),
            "organized": sum(1 for g in got if g.get("organized"))}


def _before(g: dict) -> dict:
    return {"tag_ids": [t["id"] for t in g.get("tags") or []], "performer_ids": [p["id"] for p in g.get("performers") or []],
            "studio_id": (g.get("studio") or {}).get("id"), "rating100": g.get("rating100"), "organized": bool(g.get("organized"))}


def apply(client: StashClient, ids: list[str], changes: dict) -> dict:
    """changes: add_tags / add_performers (entries: {id} or {name} to find or make), remove_tags /
    remove_performers (ids), studio (an entry, or None to clear; absent: left alone), rating100 (0-100,
    or None to clear; absent: left alone), favorite and organized (True/False; absent: left alone).
    Returns {galleries, made, undo}."""
    ids = list(dict.fromkeys(str(i) for i in ids))
    if not ids:
        raise ValueError("No galleries selected")
    made: dict = {}
    add = {k: list(dict.fromkeys(library._entry_id(client, k, e, made) for e in changes.get(f"add_{k}s") or []))
           for k in ("tag", "performer")}
    drop = {k: [str(x) for x in changes.get(f"remove_{k}s") or [] if str(x) not in add[k]] for k in ("tag", "performer")}
    if changes.get("favorite") is not None:
        fav = library.favorite_tag_id(client, create=bool(changes["favorite"]))
        if fav:
            (add if changes["favorite"] else drop)["tag"].append(fav)
    studio_set = "studio" in changes
    studio_id = library._entry_id(client, "studio", changes["studio"], made) if studio_set and changes["studio"] else None
    rating_set = "rating100" in changes
    rating = max(1, min(100, int(changes["rating100"]))) if rating_set and changes["rating100"] is not None else None
    organized = changes.get("organized")
    touched = {"tag_ids": bool(add["tag"] or drop["tag"]), "performer_ids": bool(add["performer"] or drop["performer"]),
               "studio_id": studio_set, "rating100": rating_set, "organized": organized is not None}
    if not any(touched.values()):
        raise ValueError("Nothing to change")

    before = {g["id"]: _before(g) for g in _read(client, ids)}
    ids = [i for i in ids if i in before]  # (any deleted in Stash meanwhile are left out)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        first: dict = {"ids": part}
        if add["tag"]:
            first["tag_ids"] = {"ids": add["tag"], "mode": "ADD"}
        if add["performer"]:
            first["performer_ids"] = {"ids": add["performer"], "mode": "ADD"}
        if studio_id:
            first["studio_id"] = studio_id
        if rating is not None:
            first["rating100"] = rating
        if organized is not None:
            first["organized"] = bool(organized)
        if len(first) > 1:
            client.gql("mutation($i: BulkGalleryUpdateInput!) { bulkGalleryUpdate(input: $i) { id } }", {"i": first})
        second: dict = {"ids": part}
        if drop["tag"]:
            second["tag_ids"] = {"ids": drop["tag"], "mode": "REMOVE"}
        if drop["performer"]:
            second["performer_ids"] = {"ids": drop["performer"], "mode": "REMOVE"}
        if len(second) > 1:
            client.gql("mutation($i: BulkGalleryUpdateInput!) { bulkGalleryUpdate(input: $i) { id } }", {"i": second})
    # Clearing goes one by one (a bulk update leaves out a field set to nothing).
    if studio_set and not studio_id:
        for gid in ids:
            if before[gid]["studio_id"]:
                client.gql("mutation($i: GalleryUpdateInput!) { galleryUpdate(input: $i) { id } }", {"i": {"id": gid, "studio_id": None}})
    if rating_set and rating is None:
        for gid in ids:
            if before[gid]["rating100"] is not None:
                client.gql("mutation($i: GalleryUpdateInput!) { galleryUpdate(input: $i) { id } }", {"i": {"id": gid, "rating100": None}})
    auto_before = {}
    if rating_set:
        for gid in ids:
            a = autorate.about("gallery", gid)
            if a:
                auto_before[gid] = a
            autorate.forget("galleries", gid)  # rated by hand: yours from now on
    elif changes.get("favorite") is not None:
        autorate.keeper.touch()  # (a favorite gets a boost)
    with library._lock:
        library._ids_cache.clear()  # (tags, studios, ratings can move them in the lists)
    token = secrets.token_urlsafe(12)
    with _undo_lock:
        now = time.time()
        for k in [k for k, v in _undo.items() if now - v[0] > UNDO_SECONDS]:
            del _undo[k]
        _undo[token] = (now, before, touched, auto_before)
    return {"galleries": len(ids), "made": made, "undo": token}


def undo(client: StashClient, token: str) -> dict:
    """Put back the fields the edit changed, gallery by gallery, as they were before it."""
    with _undo_lock:
        got = _undo.pop(token, None)
    if not got or time.time() - got[0] > UNDO_SECONDS:
        raise LookupError("That edit can no longer be undone")
    _, before, touched, auto_before = got
    fields = [f for f, on in touched.items() if on]
    for gid, was in before.items():
        client.gql("mutation($i: GalleryUpdateInput!) { galleryUpdate(input: $i) { id } }",
                   {"i": {"id": gid, **{f: was[f] for f in fields}}})
    for gid, a in auto_before.items():  # (a rating the app had set is the app's again)
        autorate._own("galleries", gid, a["rating100"], a["detail"])
    with library._lock:
        library._ids_cache.clear()
    return {"galleries": len(before)}
