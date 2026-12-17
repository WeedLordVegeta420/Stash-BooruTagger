"""The Library's Images view and an image's own page: images from every gallery (and those in none),
filtered by tags (must have / must not have), studio, performer, favorites, 💦 and rating."""
from __future__ import annotations

from . import library, similar
from .config import get_settings
from .matching import gallery_name, image_summary
from .stash import StashClient

PER_PAGE = (60, 120, 240)
SORTS = {"random": "random", "added": "created_at", "rating": "rating", "o": "o_counter", "path": "path",
         "date": "date"}

CARD_FIELDS = """id title rating100 o_counter paths { thumbnail } tags { id name }
  visual_files { __typename ... on ImageFile { path width height } ... on VideoFile { path width height } }"""
DETAIL_FIELDS = """id title date created_at organized rating100 o_counter paths { thumbnail image }
  studio { id name } tags { id name } performers { id name disambiguation }
  galleries { id title files { path } folder { path } }
  visual_files { __typename
    ... on ImageFile { path width height size mod_time fingerprints { type value } }
    ... on VideoFile { path width height size mod_time fingerprints { type value } } }"""


def _ids(value) -> list[str]:
    """Tag ids from the query: "12:Long hair" (the name rides along for the page), any number of them."""
    vals = value if isinstance(value, list) else [value] if value else []
    return [v.split(":", 1)[0] for v in vals if v and v.split(":", 1)[0]]


def _any_with_favorites(q: dict) -> bool:
    """♥ Favorites with "any of" tags: Stash can't AND those (it ignores nested filters on images), so
    the app lists the favorites (few) and keeps those with any of the tags itself."""
    return bool(q.get("favorites") and q.get("any") and _ids(q.get("tag")))


def image_filter(client: StashClient, q: dict) -> dict:
    f: dict = {}
    include, exclude = _ids(q.get("tag")), _ids(q.get("not"))
    any_of = bool(q.get("any")) and len(include) > 1
    if q.get("favorites"):
        fav = library.favorite_tag_id(client) or "-1"  # (no Favorite tag yet: nothing matches)
        if any_of:  # (the "any of" tags are then checked by the app: see _any_with_favorites)
            include, any_of = [fav], False
        else:
            include = [fav, *include]
    if include:
        f["tags"] = {"value": include, "modifier": "INCLUDES" if any_of else "INCLUDES_ALL", "depth": 0}
    if exclude:
        f.setdefault("tags", {"value": [], "modifier": "INCLUDES_ALL", "depth": 0})["excludes"] = exclude
    if q.get("studio"):
        f["studios"] = {"value": [q["studio"]], "modifier": "INCLUDES", "depth": 0}
    if q.get("performer"):
        f["performers"] = {"value": [q["performer"]], "modifier": "INCLUDES"}
    if q.get("rating"):  # at least this rating (0-100)
        f["rating100"] = {"value": int(q["rating"]) - 1, "modifier": "GREATER_THAN"}
    if q.get("o") and get_settings().o_counter:
        f["o_counter"] = {"value": 0, "modifier": "GREATER_THAN"}
    return f


def find_filter(q: dict, page: int, per_page: int) -> dict:
    key = q.get("sort") or "random"
    if key == "o" and not get_settings().o_counter:
        key = "random"
    sort = SORTS.get(key, "random")
    if sort == "random":
        sort = f"random_{int(q.get('seed') or 1)}"
    f = {"page": page, "per_page": per_page, "sort": sort, "direction": "ASC" if q.get("direction") == "asc" else "DESC"}
    if q.get("q"):
        f["q"] = q["q"]
    return f


def card(img: dict) -> dict:
    f = (img.get("visual_files") or [{}])[0]
    out = {"id": img["id"], "title": img.get("title") or (f.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1],
           "rating100": img.get("rating100"), "favorite": library.is_favorite(img),
           "clip": f.get("__typename") == "VideoFile", "w": f.get("width") or 0, "h": f.get("height") or 0}
    if get_settings().o_counter:
        out["o_counter"] = img.get("o_counter") or 0
    return out


def _favorites_any(client: StashClient, q: dict) -> list[dict]:
    """Every favorite matching the other filters, in order, keeping those with any of the tags."""
    want = set(_ids(q.get("tag")))
    data = client.gql(f"""query($f: FindFilterType, $i: ImageFilterType) {{
        findImages(filter: $f, image_filter: $i) {{ images {{ {CARD_FIELDS} }} }} }}""",
                      {"f": find_filter(q, 1, -1), "i": image_filter(client, q)})["findImages"]["images"]
    return [i for i in data if want & {t["id"] for t in i.get("tags") or []}]


def cards_of(client: StashClient, ids: list[str], scores: list[float] | None = None) -> list[dict]:
    """Cards for these images, in this order (with each one's likeness, when given)."""
    found = {i["id"]: i for i in client.get_images(ids, fields=CARD_FIELDS)} if ids else {}
    out = []
    for n, i in enumerate(ids):
        if i in found:
            out.append({**card(found[i]), **({"score": scores[n]} if scores else {})})
    return out


def listing(client: StashClient, q: dict) -> dict:
    """One page of images (the count comes separately: on 6M images it's the slow part)."""
    per_page = int(q.get("per_page") or 60)
    per_page = per_page if per_page in PER_PAGE else 60
    page = max(1, int(q.get("page") or 1))
    if q.get("similar"):  # images like this one (no other filters then)
        r = similar.similar_images(client, q["similar"], q.get("by") or "content", (page - 1) * per_page, per_page)
        return {"page": page, "per_page": per_page, "state": r["state"], "items": cards_of(client, r["ids"], r["scores"])}
    if _any_with_favorites(q):
        found = _favorites_any(client, q)[(page - 1) * per_page: page * per_page]
    else:
        found = client.gql(f"""query($f: FindFilterType, $i: ImageFilterType) {{
            findImages(filter: $f, image_filter: $i) {{ images {{ {CARD_FIELDS} }} }} }}""",
                           {"f": find_filter(q, page, per_page), "i": image_filter(client, q)})["findImages"]["images"]
    return {"page": page, "per_page": per_page, "items": [card(i) for i in found]}


def count(client: StashClient, q: dict) -> int:
    if q.get("similar"):
        return similar.similar_images(client, q["similar"], q.get("by") or "content", 0, 0)["count"]
    if _any_with_favorites(q):
        return len(_favorites_any(client, q))
    f = {"per_page": 0, **({"q": q["q"]} if q.get("q") else {})}
    return client.gql("query($f: FindFilterType, $i: ImageFilterType) { findImages(filter: $f, image_filter: $i) { count } }",
                      {"f": f, "i": image_filter(client, q)})["findImages"]["count"]


def places(client: StashClient, galleries: list[dict], image_id: str) -> list[dict]:
    """Each gallery the image is in, with the page it is there (1-based; None if not found)."""
    out = []
    for g in galleries:
        ids = [p["id"] for p in library.pages_of(client, g["id"])]
        out.append({"id": g["id"], "name": gallery_name(g), "pages": len(ids),
                    "page": ids.index(image_id) + 1 if image_id in ids else None})
    return out


def detail(client: StashClient, image_id: str) -> dict | None:
    img = client.gql(f"query($id: ID!) {{ findImage(id: $id) {{ {DETAIL_FIELDS} }} }}", {"id": image_id})["findImage"]
    if img is None:
        return None
    f = (img.get("visual_files") or [{}])[0]
    out = {**image_summary(img), **card(img), "date": img.get("date"), "created_at": img.get("created_at"),
           "studio": img.get("studio"), "size": f.get("size"), "places": places(client, img.get("galleries") or [], image_id)}
    out.pop("galleries", None)
    return out
