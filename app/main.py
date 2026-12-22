"""FastAPI app: serves the UI and bridges Stash <-> the tagger models."""
from __future__ import annotations

import html
import io
import threading
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from PIL import Image
from pydantic import BaseModel

from . import __version__, autorate, backup, batch, bulkedit, entityedit, images, tagview, config, danbooru, dashboard, db, details, gallerytags, keeptagged, library, lists, seriesfind, ostats, ownertags, pending, duplicates, feedback, hierarchy, media, missing, people, reading_dashboard, savedfilters, similar, storage, studios, taggers, taggroups
from .config import ROOT, get_settings, save_settings
from .matching import find_tag, fingerprint, image_summary, is_clip, match_predictions, perf_label
from .stash import IMAGE_FIELDS_UI, StashClient, StashError

@asynccontextmanager
async def lifespan(_: FastAPI):
    def start():
        db.conn()  # (the database first: an upgrade after an update runs here)
        keeptagged.note_interrupted()  # (before the runner pauses what a server stop interrupted)
        batch.runner.start()
        keeptagged.checker.start()
        ostats.watcher.start()
        backup.scheduler.start()
        similar_builder.start()
        autorate.keeper.start()
        storage.trimmer.start()

    if db.needs_upgrade():
        # A database from before 0.8 is rebuilt in a smaller format, once: minutes on a big one. The
        # pages answer meanwhile with its progress (upgrading_page), and the rest starts after it.
        db._upgrade.update(running=True, step="Starting")
        threading.Thread(target=start, name="db-upgrade", daemon=True).start()
    else:
        start()
    yield


app = FastAPI(title="Stash BooruTagger", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


UPGRADING_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="3">
<title>Upgrading the database · Stash BooruTagger</title><link rel="stylesheet" href="/static/style.css"></head>
<body><main style="max-width:560px;margin:15vh auto;padding:0 20px"><div class="card">
<h1 style="margin-top:0">Upgrading the database</h1>
<p>This version keeps its database in a smaller format. It's being converted now, once: on a big
database that takes a few minutes. Nothing is lost, and this page carries on by itself when it's done.</p>
<p class="muted"><span class="spinner"></span> {step}{progress}</p></div></main></body></html>"""


@app.middleware("http")
async def upgrading_page(request: Request, call_next):
    """While the database is being upgraded (db.upgrade_storage), every page shows its progress."""
    u = db.upgrade_status()
    if not u["running"] or request.url.path.startswith("/static/"):
        return await call_next(request)
    progress = f": {u['done'] * 100 // u['total']}%" if u["total"] else "…"
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Upgrading the database" + progress}, status_code=503, headers={"Retry-After": "5"})
    return HTMLResponse(UPGRADING_PAGE.format(step=html.escape(u["step"] or "Starting"), progress=progress),
                        status_code=503, headers={"Retry-After": "5", "Cache-Control": "no-store"})


@app.middleware("http")
async def revalidate_pages(request: Request, call_next):
    """Pages, scripts and styles: browsers must check for a newer copy each time (cheap: an unchanged
    file is answered "304 Not Modified"). Without this they may reuse an old script after an update
    with a new page, which breaks it. Responses that set their own caching (thumbnails) keep it."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response

_client_lock = threading.Lock()
_client: StashClient | None = None


def stash() -> StashClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = StashClient(get_settings())
        return _client


def reset_stash():
    global _client
    with _client_lock:
        if _client is not None:
            _client.close()
        _client = None


@app.exception_handler(StashError)
async def stash_error(_: Request, exc: StashError):
    return JSONResponse({"detail": str(exc)}, status_code=502)


# ---- pages / settings ------------------------------------------------------
@app.get("/")
def index(request: Request):
    """Home: the Library (its Dashboard, or Galleries when that's hidden)."""
    # Links from when the tagging page was the homepage: /?mode=review&job=5, /?image=12, /?settings=1
    params = request.query_params
    if "settings" in params:
        return RedirectResponse("/settings")
    if params:
        return RedirectResponse("/tagging?" + str(params))
    return RedirectResponse("/library/dashboard" if get_settings().library_dashboard else "/library")


@app.get("/tools")
def tools_page():
    """The tools' overview (tagging progress, and what's waiting on the other tools)."""
    return FileResponse(ROOT / "static" / "dashboard.html")


@app.get("/tagging")
def tagging_page():
    return FileResponse(ROOT / "static" / "index.html")


# ---- library and reader ----------------------------------------------------------------------
@app.get("/library")
def library_page():
    return FileResponse(ROOT / "static" / "library.html")


@app.get("/library/dashboard")
def library_dashboard_page():
    # Hidden in Settings: the Library opens on its galleries instead.
    if not get_settings().library_dashboard:
        return RedirectResponse("/library")
    return FileResponse(ROOT / "static" / "library-dashboard.html")


@app.get("/library/studios")
@app.get("/library/performers")
def people_page():
    return FileResponse(ROOT / "static" / "people.html")


@app.get("/library/tags")
def tags_page():
    return FileResponse(ROOT / "static" / "tags.html")


@app.get("/library/tag/{tag_id}")
def tag_page(tag_id: str):
    return FileResponse(ROOT / "static" / "tag.html")


@app.get("/library/studio/{entity_id}")
@app.get("/library/performer/{entity_id}")
def person_page(entity_id: str):
    return FileResponse(ROOT / "static" / "person.html")


@app.get("/library/gallery/{gallery_id}")
def gallery_page(gallery_id: str):
    return FileResponse(ROOT / "static" / "gallery.html")


@app.get("/library/series")
@app.get("/library/series/{list_id}")
@app.get("/library/collections")
@app.get("/library/collections/{list_id}")
def series_page(list_id: str = ""):
    return FileResponse(ROOT / "static" / "series.html")


@app.get("/library/want")
def want_page():
    return FileResponse(ROOT / "static" / "want.html")


@app.get("/library/images")
def images_page():
    return FileResponse(ROOT / "static" / "images.html")


@app.get("/library/image/{image_id}")
def image_page(image_id: str):
    return FileResponse(ROOT / "static" / "image.html")


@app.get("/read/{gallery_id}")
def reader_page(gallery_id: str):
    return FileResponse(ROOT / "static" / "reader.html")


@app.get("/api/library/galleries")
def library_galleries(q: str = "", studio: str = "", performer: str = "", tag: str = "", rating: str = "",
                      status: str = "", pending: str = "", favorites: bool = False, sort: str = "added",
                      direction: str = "desc", seed: int = 1, page: int = 1, per_page: int = 60,
                      similar: str = "", by: str = "content", series_cards: bool = False,
                      collection: int | None = None):
    if similar:  # galleries like this one, most alike first (no other filters then)
        return _similar_gallery_page(similar, _similar_kind(by), page, per_page)
    if sort not in (*library.SORTS, "read", "time", "o"):
        raise HTTPException(400, f"Unknown sort {sort}")
    return library.galleries(stash(), {"q": q.strip(), "studio": studio, "performer": performer, "tag": tag,
                                       "rating": rating, "status": status, "pending": pending,
                                       "favorites": favorites, "series_cards": series_cards,
                                       "collection": collection,
                                       "sort": sort, "direction": direction,
                                       "seed": seed, "page": page, "per_page": per_page})


def _similar_gallery_page(gallery_id: str, kind: str, page: int, per_page: int) -> dict:
    """A page of the Galleries view's "like this gallery" list, with that gallery's own card (for
    the bar above the list)."""
    client = stash()
    per_page = per_page if per_page in library.PER_PAGE else 60
    page = max(1, page)
    r = similar.similar_galleries(client, gallery_id, kind, (page - 1) * per_page, per_page)
    pages = max(1, -(-r["count"] // per_page))
    if page > pages:  # (past the end: the last page)
        page = pages
        r = similar.similar_galleries(client, gallery_id, kind, (page - 1) * per_page, per_page)
    of = library.cards_of(client, [gallery_id])
    return {"count": r["count"], "page": page, "pages": pages, "per_page": per_page, "state": r["state"],
            "similar_to": of[0] if of else {"id": gallery_id, "name": f"Gallery {gallery_id}"},
            "items": library.cards_of(client, r["ids"], r["scores"])}


def _gallery_or_404(gallery_id: str) -> dict:
    g = library.gallery(stash(), gallery_id)
    if g is None:
        raise HTTPException(404, "No such gallery")
    return {**g, "waiting_review": pending.review_by_gallery(stash()).get(gallery_id, 0)}


@app.get("/api/library/gallery/{gallery_id}")
def library_gallery(gallery_id: str):
    return _gallery_or_404(gallery_id)


class GalleryEdit(BaseModel):
    rating100: int | None = None
    clear_rating: bool = False
    organized: bool | None = None
    favorite: bool | None = None  # adds or removes the Favorite tag


@app.post("/api/library/gallery/{gallery_id}")
def library_gallery_edit(gallery_id: str, body: GalleryEdit):
    library.update_gallery(stash(), gallery_id, body.rating100, body.clear_rating, body.organized, body.favorite)
    if body.rating100 is not None or body.clear_rating:
        autorate.forget("galleries", gallery_id)  # rated by hand: yours from now on
    elif body.favorite is not None:
        autorate.keeper.touch()  # (a favorite gets a boost)
    return _gallery_or_404(gallery_id)


class GalleryForm(BaseModel):
    """The gallery page's Edit form: only the fields sent change. Studio, performers and tags are
    {"id": …} or {"name": …} (found by name, or made in Stash)."""
    title: str | None = None
    date: str | None = None
    details: str | None = None
    urls: list[str] | None = None
    studio: dict | None = None
    performers: list[dict] | None = None
    tags: list[dict] | None = None
    cover: str | None = None  # an image id; "" for Stash's own cover


@app.post("/api/library/gallery/{gallery_id}/edit")
def library_gallery_form(gallery_id: str, body: GalleryForm):
    changes = {k: getattr(body, k) for k in body.model_fields_set}
    try:
        made = library.edit_gallery(stash(), gallery_id, changes)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**_gallery_or_404(gallery_id), "made": made}


@app.get("/api/library/gallery/{gallery_id}/tag-job")
def library_gallery_tag_job(gallery_id: str):
    """The latest tagging job started for this gallery from its page (null: none)."""
    return {"job": batch.gallery_job(gallery_id)}


@app.get("/api/library/gallery/{gallery_id}/image-tags")
def library_gallery_image_tags(gallery_id: str):
    """The tags (and performers) the gallery's images have in common, by the gallery tag rule."""
    got = gallerytags.preview(stash(), gallery_id)
    if got is None:
        raise HTTPException(404, "No such gallery")
    return got


class GalleryTagsChange(BaseModel):
    tag_ids: list[str] = []
    performer_ids: list[str] = []
    remove: bool = False  # take them off again (Undo)


@app.post("/api/library/gallery/{gallery_id}/image-tags")
def library_gallery_image_tags_add(gallery_id: str, body: GalleryTagsChange):
    gallerytags.change(stash(), gallery_id, body.tag_ids, body.performer_ids, add=not body.remove)
    return _gallery_or_404(gallery_id)


# ---- the Images view and an image's page -------------------------------------------------------
def _image_query(request: Request) -> dict:
    """The Images view's filters: tag and not can repeat (one per chip)."""
    q: dict = {}
    for k, v in request.query_params.multi_items():
        if k in ("tag", "not"):
            q.setdefault(k, []).append(v)
        else:
            q[k] = v
    if q.get("by"):
        _similar_kind(q["by"])
    if q.get("sort") and q["sort"] not in images.SORTS:
        raise HTTPException(400, f"Unknown sort {q['sort']}")
    if q.get("rating") and not str(q["rating"]).isdigit():
        raise HTTPException(400, "rating must be 1 to 100")
    return q


@app.get("/api/library/images")
def library_images(request: Request):
    return images.listing(stash(), _image_query(request))


@app.get("/api/library/images/count")
def library_images_count(request: Request):
    return {"count": images.count(stash(), _image_query(request))}


# ---- similar images and galleries ---------------------------------------------------------------
similar_builder = similar.Builder(lambda: stash())


def _similar_kind(by: str) -> str:
    if by not in similar.KINDS:
        raise HTTPException(400, "by must be characters or content")
    return by


def _similar_info(r: dict) -> dict:
    ix = similar.index()
    return {"state": r["state"], "count": r["count"], "building": similar.status()["state"] == "building",
            "index": {"images": ix.meta["images"], "galleries": ix.meta["galleries"], "built": ix.meta["built"]} if ix else None}


@app.get("/api/similar/image/{image_id}")
def similar_images(image_id: str, by: str = "content", limit: int = 12):
    client = stash()
    r = similar.similar_images(client, image_id, _similar_kind(by), 0, max(1, min(limit, 60)))
    return {**_similar_info(r), "items": images.cards_of(client, r["ids"], r["scores"])}


@app.get("/api/similar/gallery/{gallery_id}")
def similar_galleries(gallery_id: str, by: str = "content", limit: int = 12):
    client = stash()
    r = similar.similar_galleries(client, gallery_id, _similar_kind(by), 0, max(1, min(limit, 60)))
    return {**_similar_info(r), "analysed": r["analysed"], "items": library.cards_of(client, r["ids"], r["scores"])}


@app.get("/api/similar/status")
def similar_status():
    return similar.status()


@app.post("/api/similar/rebuild")
def similar_rebuild():
    return {"started": similar.start_rebuild(stash())}


@app.get("/api/library/image/{image_id}")
def library_image(image_id: str):
    d = images.detail(stash(), image_id)
    if d is None:
        raise HTTPException(404, "No such image")
    return d


# ---- an image's rating and O count (the reader) ------------------------------------------------
def _marks(m: dict) -> dict:
    out = {"id": m["id"], "rating100": m.get("rating100"), "favorite": library.is_favorite(m)}
    if get_settings().o_counter:  # off: the app doesn't show it at all
        out["o_counter"] = m.get("o_counter") or 0
    return out


@app.get("/api/library/image/{image_id}/marks")
def image_marks(image_id: str):
    m = stash().image_marks(image_id)
    if m is None:
        raise HTTPException(404, "No such image")
    return _marks(m)


@app.get("/api/library/gallery/{gallery_id}/o")
def gallery_o(gallery_id: str):
    """The O counts of a gallery's images (only those with any), and their total."""
    if not get_settings().o_counter:
        raise HTTPException(403, "The O counter is turned off in Settings")
    counts = stash().gallery_o_counts(gallery_id)
    return {"total": sum(counts.values()), "images": counts}


class ImageRating(BaseModel):
    rating100: int | None = None  # None clears it


@app.post("/api/library/image/{image_id}/rating")
def image_rating(image_id: str, body: ImageRating):
    if body.rating100 is not None and not 0 <= body.rating100 <= 100:
        raise HTTPException(400, "rating100 must be 0 to 100")
    stash().set_rating([image_id], body.rating100)
    autorate.keeper.touch()
    return image_marks(image_id)


class OChange(BaseModel):
    up: bool = True  # False takes one off (Undo)
    gallery_id: str | None = None  # the gallery being read (for the Dashboard's 💦 statistics)


@app.post("/api/library/image/{image_id}/o")
def image_o(image_id: str, body: OChange):
    if not get_settings().o_counter:
        raise HTTPException(403, "The O counter is turned off in Settings")
    count = stash().change_o(image_id, body.up)
    ostats.pressed(image_id, body.gallery_id, 1 if body.up else -1, count)
    library.forget_o_totals()
    tagview.forget_o()
    autorate.keeper.touch()
    return image_marks(image_id)


class ImageFavorite(BaseModel):
    favorite: bool


@app.post("/api/library/image/{image_id}/favorite")
def image_favorite(image_id: str, body: ImageFavorite):
    """Adds or removes the image's Favorite tag."""
    library.set_image_favorite(stash(), image_id, body.favorite)
    autorate.keeper.touch()
    return image_marks(image_id)


@app.get("/api/library/gallery/{gallery_id}/favorite-images")
def gallery_favorite_images(gallery_id: str):
    return {"images": library.favorite_images(stash(), gallery_id)}


@app.get("/api/library/gallery/{gallery_id}/page-ratings")
def gallery_page_ratings(gallery_id: str):
    return {"ratings": library.page_ratings(stash(), gallery_id)}


# ---- the app's own lists of galleries: series (and later collections, Want to Read) ----------
def _list_or_404(list_id: int, items: bool = True) -> dict:
    got = lists.page(stash(), list_id, items)
    if got is None:
        raise HTTPException(404, "No such list")
    return got


@app.get("/api/lists")
def lists_all(kind: str = "series", q: str = ""):
    try:
        return lists.all_of(stash(), kind, q)
    except lists.ListError as e:
        raise HTTPException(400, str(e))


@app.get("/api/lists/search")
def lists_search(kind: str = "series", q: str = "", limit: int = 12):
    try:
        return lists.search(kind, q, max(1, min(limit, 50)))
    except lists.ListError as e:
        raise HTTPException(400, str(e))


class ListNew(BaseModel):
    kind: str = "series"
    name: str
    description: str = ""
    ordered: bool = True
    gallery_ids: list[str] = []


@app.post("/api/lists")
def lists_create(body: ListNew):
    try:
        made = lists.create(body.kind, body.name, body.description, body.ordered)
    except lists.ListError as e:
        raise HTTPException(400, str(e))
    if body.gallery_ids:
        lists.add(made["id"], body.gallery_ids)
    return _list_or_404(made["id"])


@app.get("/api/lists/{list_id}")
def lists_one(list_id: int, items: bool = True):
    return _list_or_404(list_id, items)


@app.get("/api/library/gallery/{gallery_id}/collections")
def gallery_collections(gallery_id: str):
    return [{"id": c["id"], "name": c["name"], "ordered": c["ordered"]} for c in lists.lists_of(gallery_id, "collection")]


class ListEdit(BaseModel):
    name: str | None = None
    description: str | None = None
    cover_id: str | None = None
    clear_cover: bool = False
    ordered: bool | None = None
    order: list[str] | None = None     # every gallery, in their new order (those left out are removed)


@app.post("/api/lists/{list_id}/edit")
def lists_edit(list_id: int, body: ListEdit):
    if lists.get(list_id) is None:
        raise HTTPException(404, "No such list")
    try:
        if body.order is not None:
            have = lists.item_ids(list_id)
            keep = [g for g in dict.fromkeys(body.order) if g in have]
            lists.remove(list_id, [g for g in have if g not in keep])
            lists.reorder(list_id, keep)
        lists.update(list_id, body.name, body.description, body.cover_id, body.clear_cover, body.ordered)
    except lists.ListError as e:
        raise HTTPException(400, str(e))
    return _list_or_404(list_id)


class ListRate(BaseModel):
    rating100: int | None = None
    clear_rating: bool = False
    favorite: bool | None = None


@app.post("/api/lists/{list_id}/rate")
def lists_rate(list_id: int, body: ListRate):
    """A series' rating and favorite (kept in the app: a series isn't in Stash)."""
    try:
        got = lists.rate(list_id, body.rating100, body.clear_rating, body.favorite)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except lists.ListError as e:
        raise HTTPException(400, str(e))
    if body.rating100 is not None or body.clear_rating:
        autorate.forget("series", str(list_id))  # rated by hand: yours from now on
    elif body.favorite is not None:
        autorate.keeper.touch()  # (a favorite gets a boost)
    return got


@app.delete("/api/lists/{list_id}")
def lists_delete(list_id: int):
    if lists.get(list_id) is None:
        raise HTTPException(404, "No such list")
    lists.delete(list_id)
    return {"ok": True}


class ListAdd(BaseModel):
    gallery_ids: list[str]
    at: int | None = None     # its place, from 0 (None: at the end)
    skip_existing: bool = False  # those already in it keep their place


@app.post("/api/lists/{list_id}/add")
def lists_add(list_id: int, body: ListAdd, items: bool = True):
    try:
        ids = body.gallery_ids
        if body.skip_existing:
            have = set(lists.item_ids(list_id))
            ids = [g for g in ids if str(g) not in have]
        lists.add(list_id, ids, body.at)
    except LookupError:
        raise HTTPException(404, "No such list")
    return _list_or_404(list_id, items)


class ListRemove(BaseModel):
    gallery_ids: list[str]


@app.post("/api/lists/{list_id}/remove")
def lists_remove(list_id: int, body: ListRemove, items: bool = True):
    if lists.get(list_id) is None:
        raise HTTPException(404, "No such list")
    lists.remove(list_id, body.gallery_ids)
    return _list_or_404(list_id, items)


@app.get("/api/library/gallery/{gallery_id}/series")
def gallery_series(gallery_id: str):
    """The series a gallery is in, its part and its neighbours (as small cards), or null."""
    s = lists.series_of(gallery_id)
    if not s:
        return None
    near = {c["id"]: c for c in library.cards_of(stash(), [g for g in (s["prev"], s["next"]) if g])}
    first_unread = None
    marks = library.progress(s["ids"][: s["part"] - 1])
    for n, gid in enumerate(s["ids"][: s["part"] - 1]):
        if not (marks.get(gid) or {}).get("finished"):
            first_unread = {"id": gid, "part": n + 1}
            break
    s.pop("ids")
    return {**s, "prev": near.get(s["prev"]), "next": near.get(s["next"]), "first_unread": first_unread}


# Want to Read: one ordered queue (a list of kind "want", made when first used).
@app.get("/api/want")
def want_list():
    return lists.want_page(stash())


class WantIds(BaseModel):
    gallery_ids: list[str]
    at: int | None = None
    skip_existing: bool = False  # those already queued keep their place


@app.post("/api/want/add")
def want_add(body: WantIds):
    wid = lists.want_id(create=True)
    ids = body.gallery_ids
    if body.skip_existing:
        have = set(lists.item_ids(wid))
        ids = [g for g in ids if str(g) not in have]
    lists.add(wid, ids, body.at)
    return {"ids": lists.want_ids()}


@app.post("/api/want/remove")
def want_remove(body: WantIds):
    wid = lists.want_id()
    if wid:
        lists.remove(wid, body.gallery_ids)
    return {"ids": lists.want_ids()}


@app.post("/api/want/order")
def want_order(body: WantIds):
    """The whole queue in its new order (any left out are taken off)."""
    wid = lists.want_id(create=True)
    have = lists.item_ids(wid)
    keep = [g for g in dict.fromkeys(body.gallery_ids) if g in have]
    lists.remove(wid, [g for g in have if g not in keep])
    lists.reorder(wid, keep)
    return {"ids": lists.want_ids()}


@app.post("/api/want/series/{series_id}")
def want_series(series_id: int):
    """Add a series' unfinished parts, in order."""
    try:
        added = lists.series_to_want(series_id)
    except LookupError as e:
        raise HTTPException(404, str(e))
    return {"added": added, "ids": lists.want_ids()}


@app.get("/api/galleries/search")
def galleries_search(q: str = "", limit: int = 12):
    """Galleries by title or file name, for pickers: {id, name}."""
    q = q.strip()
    if not q:
        return []
    got = library.galleries(stash(), {"q": q, "sort": "name", "direction": "asc", "page": 1,
                                       "per_page": 30})["items"][: max(1, min(limit, 30))]
    return [{"id": g["id"], "name": g["name"], "pages": g["pages"]} for g in got]


class ReadingPosition(BaseModel):
    session: str
    page: int
    pages: int
    shown: int = 1          # pages on screen (2 for a spread)
    finished: bool = False  # the last page is on screen


@app.post("/api/reading/{gallery_id}/position")
def reading_position(gallery_id: str, body: ReadingPosition):
    if not body.session or len(body.session) > 64:
        raise HTTPException(400, "Bad session")
    library.save_position(stash(), gallery_id, body.session, body.page, body.pages, max(1, min(body.shown, 2)),
                          body.finished)
    return {"ok": True}


class ReaderPrefs(BaseModel):
    prefs: dict | None = None  # None: use the Settings defaults again


@app.post("/api/reading/{gallery_id}/prefs")
def reading_prefs(gallery_id: str, body: ReaderPrefs):
    return {"prefs": library.set_prefs(stash(), gallery_id, body.prefs), "defaults": library.reader_defaults()}


@app.get("/api/library/dashboard")
def library_dashboard():
    """The Dashboard's shelves (each only when shown in Settings)."""
    s, client = get_settings(), stash()
    return {"continue": reading_dashboard.continue_reading(client) if s.dashboard_continue else None,
            "finished": reading_dashboard.recently_finished(client) if s.dashboard_finished else None,
            "want": lists.want_shelf(client) if s.dashboard_want else None,
            "deck": lists.on_deck(client) if s.dashboard_on_deck else None,
            "stats": s.dashboard_stats}


@app.get("/api/library/stats")
def library_stats(range: str = "30d", tz: int = 0):
    return reading_dashboard.stats(stash(), range, tz)


class ShelfEdit(BaseModel):
    hidden: bool


@app.post("/api/reading/{gallery_id}/shelf")
def reading_shelf(gallery_id: str, body: ShelfEdit):
    """Take a gallery off Continue reading (until it's read again), or put it back (Undo)."""
    (reading_dashboard.hide if body.hidden else reading_dashboard.unhide)(gallery_id)
    return {"ok": True}


class BulkIds(BaseModel):
    ids: list[str]


# ---- saved filters (Dashboard shelves and the lists' ★ Saved menu) ------------------------------
class SavedFilterNew(BaseModel):
    kind: str
    name: str
    query: str
    shown: bool = True
    position: int | None = None


class SavedFilterChange(BaseModel):
    name: str | None = None
    query: str | None = None
    shown: bool | None = None


@app.get("/api/saved-filters")
def saved_filters(kind: str = ""):
    return savedfilters.all_of(kind or None)


@app.post("/api/saved-filters")
def saved_filter_new(body: SavedFilterNew):
    try:
        return savedfilters.create(body.kind, body.name, body.query, body.shown, body.position)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.patch("/api/saved-filters/{filter_id}")
def saved_filter_change(filter_id: int, body: SavedFilterChange):
    try:
        return savedfilters.update(filter_id, body.name, body.query, body.shown)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.post("/api/saved-filters/{filter_id}/move")
def saved_filter_move(filter_id: int, delta: int):
    try:
        return savedfilters.move(filter_id, delta)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.delete("/api/saved-filters/{filter_id}")
def saved_filter_delete(filter_id: int):
    try:
        return savedfilters.delete(filter_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.post("/api/library/galleries/bulk/summary")
def galleries_bulk_summary(body: BulkIds):
    """What the selected galleries have now (☑ Select → ✎ Edit… offers what to take off)."""
    return bulkedit.summary(stash(), body.ids)


class BulkEdit(BaseModel):
    ids: list[str]
    changes: dict   # app/bulkedit.py apply()


@app.post("/api/library/galleries/bulk/edit")
def galleries_bulk_edit(body: BulkEdit):
    try:
        return bulkedit.apply(stash(), body.ids, body.changes)
    except ValueError as e:
        raise HTTPException(400, str(e))


class BulkUndo(BaseModel):
    undo: str


@app.post("/api/library/galleries/bulk/undo")
def galleries_bulk_undo(body: BulkUndo):
    try:
        return bulkedit.undo(stash(), body.undo)
    except LookupError as e:
        raise HTTPException(410, str(e))


class BulkMark(BaseModel):
    ids: list[str]
    read: bool


@app.post("/api/reading/bulk")
def reading_bulk(body: BulkMark):
    """Mark the selected galleries read or unread (the Galleries tab's selection)."""
    if len(body.ids) > library.BULK_MAX:
        raise HTTPException(400, f"At most {library.BULK_MAX} galleries at a time")
    return {"marked": library.mark_many(stash(), body.ids, body.read)}


@app.post("/api/reading/{gallery_id}/read")
def reading_read(gallery_id: str):
    library.mark_read(stash(), gallery_id)
    return {"ok": True}


@app.post("/api/reading/{gallery_id}/unread")
def reading_unread(gallery_id: str):
    library.mark_unread(gallery_id)
    return {"ok": True}


def _kind(kind: str) -> str:
    if kind not in people.KINDS:
        raise HTTPException(404, "No such list")
    return kind


# ---- tags (before the studios' and performers' routes, which would take /api/library/tags)
@app.get("/api/library/tags")
def library_tags(q: str = "", show: str = "any", parent: str = "", favorites: bool = False, reading: str = "",
                 sort: str = "name", direction: str = "asc", seed: int = 1, page: int = 1, per_page: int = 60):
    if show not in tagview.SHOW:
        raise HTTPException(400, f"Unknown show {show}")
    if sort not in tagview.SORTS:
        raise HTTPException(400, f"Unknown sort {sort}")
    return tagview.entities(stash(), {"q": q.strip(), "show": show, "parent": parent.strip(), "favorites": favorites,
                                      "reading": reading, "sort": sort, "direction": direction, "seed": seed,
                                      "page": page, "per_page": per_page})


def _tag_or_404(tag_id: str) -> dict:
    t = tagview.entity(stash(), tag_id)
    if t is None:
        raise HTTPException(404, "No such tag")
    return t


@app.get("/api/library/tag/{tag_id}")
def library_tag(tag_id: str):
    return _tag_or_404(tag_id)


class TagEdit(BaseModel):
    favorite: bool | None = None


@app.post("/api/library/tag/{tag_id}")
def library_tag_edit(tag_id: str, body: TagEdit):
    tagview.update(stash(), tag_id, body.favorite)
    return _tag_or_404(tag_id)


@app.post("/api/library/{kind}/{entity_id}/edit")
def library_entity_form(kind: str, entity_id: str, body: dict):
    """A studio's, performer's or tag's Edit form: only the fields sent change (entityedit.FIELDS)."""
    if kind not in entityedit.FIELDS:
        raise HTTPException(404, "Unknown kind")
    try:
        made = entityedit.edit(stash(), kind, entity_id, body)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    page = _tag_or_404(entity_id) if kind == "tag" else people.entity(stash(), kind, entity_id)
    return {**page, "made": made}


@app.get("/api/library/{kinds}s")
def library_people(kinds: str, q: str = "", favorites: bool = False, rating: str = "", reading: str = "",
                   empty: bool = False, tag: str = "", sort: str = "name", direction: str = "asc", seed: int = 1,
                   page: int = 1, per_page: int = 60):
    kind = _kind(kinds)
    if sort not in (*people.SORTS, "read", "time"):
        raise HTTPException(400, f"Unknown sort {sort}")
    return people.entities(stash(), kind, {"q": q.strip(), "favorites": favorites, "rating": rating, "reading": reading,
                                           "empty": empty, "tag": tag.strip(), "sort": sort, "direction": direction, "seed": seed,
                                           "page": page, "per_page": per_page})


def _person_or_404(kind: str, entity_id: str) -> dict:
    e = people.entity(stash(), _kind(kind), entity_id)
    if e is None:
        raise HTTPException(404, f"No such {kind}")
    return e


@app.get("/api/library/{kind}/{entity_id}/image-tags")
def library_person_image_tags(kind: str, entity_id: str):
    """The tags its tagged images have in common, by the studio/performer tag rule."""
    got = ownertags.preview(stash(), _kind(kind) + "s", entity_id)
    if got is None:
        raise HTTPException(404, f"No such {kind}")
    return got


class OwnerTagsChange(BaseModel):
    tag_ids: list[str]
    remove: bool = False  # take them off again (Undo)


@app.post("/api/library/{kind}/{entity_id}/image-tags")
def library_person_image_tags_add(kind: str, entity_id: str, body: OwnerTagsChange):
    ownertags.change(stash(), _kind(kind) + "s", entity_id, body.tag_ids, add=not body.remove)
    return _person_or_404(kind, entity_id)


@app.get("/api/library/{kind}/{entity_id}")
def library_person(kind: str, entity_id: str):
    return _person_or_404(kind, entity_id)


class PersonEdit(BaseModel):
    rating100: int | None = None
    clear_rating: bool = False
    favorite: bool | None = None


@app.post("/api/library/{kind}/{entity_id}")
def library_person_edit(kind: str, entity_id: str, body: PersonEdit):
    people.update(stash(), _kind(kind), entity_id, body.rating100, body.clear_rating, body.favorite)
    if body.rating100 is not None or body.clear_rating:
        autorate.forget(_kind(kind), entity_id)  # rated by hand: yours from now on
    elif body.favorite is not None:
        autorate.keeper.touch()  # (a favorite gets a boost)
    return _person_or_404(kind, entity_id)


@app.get("/api/library/picture/{kind}/{entity_id}")
def library_picture(kind: str, entity_id: str):
    """A studio's, performer's or tag's own picture (Stash needs the API key, which the browser hasn't got).
    The URL carries the picture's version, so it can be cached for long."""
    url = people.picture_url(stash(), kind if kind == "tag" else _kind(kind), entity_id)
    if url is None:
        raise HTTPException(404, "No picture")
    data, ctype = stash().fetch_bytes(url)
    return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/studios/search")
def studios_search(q: str = "", limit: int = 20):
    data = stash().gql("query($f: FindFilterType) { findStudios(filter: $f) { studios { id name } } }",
                       {"f": {"q": q.strip(), "per_page": min(limit, 50), "sort": "name"}})
    return data["findStudios"]["studios"]


@app.get("/api/dashboard/progress")
def dashboard_progress(measure: str = "tagged", refresh: bool = False):
    if measure not in dashboard.MEASURES:
        raise HTTPException(400, f"Unknown measure {measure}")
    try:
        return dashboard.progress(stash(), measure, refresh)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/dashboard/todo/{card}")
def dashboard_todo(card: str, refresh: bool = False):
    if card not in dashboard.TODO:
        raise HTTPException(404, "Unknown card")
    return dashboard.todo(stash(), card, refresh)


@app.get("/settings")
def settings_page():
    return FileResponse(ROOT / "static" / "settings.html")


@app.get("/batch")
def batch_page():
    return FileResponse(ROOT / "static" / "batch.html")


@app.get("/api/settings")
def read_settings():
    data = asdict(get_settings())
    data["has_api_key"] = bool(data.pop("stash_api_key"))
    data["env_overrides"] = sorted(config.env_overrides())  # fixed by environment variables
    return data


@app.post("/api/settings")
def write_settings(data: dict):
    data.pop("has_api_key", None)
    data.pop("env_overrides", None)
    if not data.get("stash_api_key"):
        data.pop("stash_api_key", None)  # blank = keep current key
    if data.pop("clear_api_key", False):
        data["stash_api_key"] = ""
    if "model" in data and data["model"] not in taggers.MODELS:
        raise HTTPException(400, f"Unknown model {data['model']}")
    for name, allowed in (("reader_direction", library.READER_DIRECTIONS), ("reader_mode", library.READER_MODES),
                          ("reader_fit", library.READER_FITS), ("rating_system", ("stars5", "stars10", "decimal"))):
        if name in data and data[name] not in allowed:
            raise HTTPException(400, f"{name} must be one of {', '.join(allowed)}")
    if "continue_days" in data:
        try:
            if not 0 <= int(data["continue_days"]) <= 3650:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(400, "continue_days must be a whole number of days, 0 to 3650 (0: never)")
    for name, low, high in (("gallery_tag_pct", 1, 100), ("gallery_tagged_pct", 1, 100), ("gallery_min_tagged", 1, 100000),
                            ("gallery_performer_pct", 1, 100), ("gallery_performer_tagged_pct", 1, 100),
                            ("gallery_performer_min_tagged", 1, 100000),
                            ("owner_tag_pct", 1, 100), ("owner_small_pct", 1, 100), ("owner_min_tagged", 1, 1000000),
                            ("backup_every_hours", 0, 8760), ("backup_keep", 1, 100),
                            ("trim_plans_days", 0, 3650)):
        if name in data:
            try:
                if not low <= int(data[name]) <= high:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a whole number, {low} to {high}")
    for name in ("threshold", "character_threshold", "batch_auto_threshold", "batch_auto_character_threshold",
                 "batch_auto_create_threshold", "batch_gallery_performer_threshold"):
        if name in data and not (name.startswith("batch_") and str(data[name]).strip() == ""):
            try:
                if not 0 <= float(data[name]) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                blank = (" (or blank: the character threshold)" if name == "batch_gallery_performer_threshold"
                         else " (or blank: never)" if name.startswith("batch_auto") else "")
                raise HTTPException(400, f"{name} must be a score from 0 to 1{blank}")
    if "batch_mode" in data and data["batch_mode"] not in batch.MODES:
        raise HTTPException(400, f"batch_mode must be one of {', '.join(batch.MODES)}")
    if "batch_limit" in data:
        try:
            if not 0 <= int(data["batch_limit"]) <= 100_000_000:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(400, "batch_limit must be a whole number of images (0: every matching image)")
    if "batch_review_min_confident" in data:
        try:
            if not 0 <= int(data["batch_review_min_confident"]) <= 1000:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(400, "batch_review_min_confident must be a whole number, 0 to 1000 (0: off)")
    for name, low, high in (("rating_min_pages", 1, 10000), ("rating_min_galleries", 1, 10000), ("rating_check_every", 0, 10080)):
        if name in data:
            try:
                if not low <= int(data[name]) <= high:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a whole number, {low} to {high}")
    for name, low, high in (("rating_gallery_weight", 0, 1000), ("rating_owner_weight", 0, 1000), ("rating_favorite_boost", 0, 5),
                            ("rating_o_boost", 0, 5), ("rating_read_boost", 0, 5), ("rating_self_favorite_boost", 0, 5)):
        if name in data:
            try:
                if not low <= float(data[name]) <= high:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a number, {low} to {high}")
    for name, low, high in (("keep_tagged_every", 1, 1440), ("keep_tagged_quiet", 0, 1440)):
        if name in data:
            try:
                if not low <= int(data[name]) <= high:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a whole number of minutes, {low} to {high}")
    for name in ("keep_tagged_from", "keep_tagged_until"):
        if name in data:
            data[name] = str(data[name] or "").strip()
            if not keeptagged.valid_time(data[name]):
                raise HTTPException(400, f"{name} must be a time such as 01:00 (or blank)")
    if bool(data.get("keep_tagged_from")) != bool(data.get("keep_tagged_until")) and "keep_tagged_from" in data and "keep_tagged_until" in data:
        raise HTTPException(400, "Give the time window both a start and an end (or neither)")
    turned_on = bool(data.get("keep_tagged")) and not get_settings().keep_tagged
    save_settings(data)
    reset_stash()
    if turned_on:
        keeptagged.restart()  # only images added from now on
    else:
        keeptagged.checker.wake()  # (a changed interval or window counts straight away)
    return read_settings()


@app.get("/api/keep-tagged")
def keep_tagged_status():
    return keeptagged.status()


class KeepTaggedChange(BaseModel):
    paused: bool


@app.post("/api/keep-tagged")
def keep_tagged_change(body: KeepTaggedChange):
    keeptagged.set_paused(body.paused)
    return keeptagged.status()


@app.get("/api/models")
def models():
    return [{"key": m.key, "label": m.label, "suggested": m.suggested} for m in taggers.MODELS.values()]


# ---- backup (Settings → Backup) ------------------------------------------------------------------
def _backup_status() -> dict:
    return {"state": backup.state(), "backups": backup.listing(), "folder": str(backup.folder()),
            "next_auto": backup.next_auto()}


@app.get("/api/backup")
def backup_status():
    return _backup_status()


@app.post("/api/backup")
def backup_now():
    if not backup.start_backup("manual"):
        raise HTTPException(409, "A backup or restore is already under way")
    return _backup_status()


@app.get("/api/backup/file/{name}")
def backup_download(name: str):
    path = backup.path_of(name)
    if path is None:
        raise HTTPException(404, "No such backup")
    return FileResponse(path, media_type="application/zip", filename=name)


@app.delete("/api/backup/file/{name}")
def backup_delete(name: str):
    path = backup.path_of(name)
    if path is None:
        raise HTTPException(404, "No such backup")
    if backup.state()["running"]:
        raise HTTPException(409, "Wait for the backup or restore under way")
    path.unlink()
    return _backup_status()


@app.post("/api/backup/restore/{name}")
def backup_restore(name: str):
    """Restore a backup that's in the backup folder."""
    path = backup.path_of(name)
    if path is None:
        raise HTTPException(404, "No such backup")
    try:
        backup.check(path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not backup.start_restore(path):
        raise HTTPException(409, "A backup or restore is already under way")
    return _backup_status()


@app.post("/api/backup/upload")
async def backup_upload(request: Request):
    """Restore from a backup file sent as the request's body (it can be gigabytes: streamed to disk)."""
    if backup.state()["running"]:
        raise HTTPException(409, "A backup or restore is already under way")
    path = backup.upload_path()
    try:
        with open(path, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        backup.check(path)
    except ValueError as e:
        path.unlink(missing_ok=True)
        raise HTTPException(400, str(e)) from None
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if not backup.start_restore(path, delete_after=True):
        path.unlink(missing_ok=True)
        raise HTTPException(409, "A backup or restore is already under way")
    return _backup_status()


@app.post("/api/backup/stash")
def backup_stash():
    """Ask Stash to back up its own database (into Stash's backup folder)."""
    try:
        return {"result": backup.backup_stash(stash())}
    except StashError as e:
        raise HTTPException(502, f"Stash couldn't make its backup: {e}") from None


@app.get("/api/storage")
def storage_info(fresh: bool = False):
    """Settings → Storage: what takes room, and whether a trim or compact is running."""
    return {**storage.breakdown(fresh), "state": storage.state()}


@app.post("/api/storage/trim")
def storage_trim():
    """Trim now: drop the plans of every finished tagging job, whatever its age."""
    try:
        return storage.trim(None)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/storage/compact")
def storage_compact():
    """Compact now: rewrite the database file without its unused room (in the background)."""
    try:
        storage.compact()
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    return {"started": True}


@app.get("/api/app")
def app_info():
    """For the navigation bar on every page: the version, and how many batch jobs are running."""
    running = db.conn().execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running', 'pending')").fetchone()[0]
    return {"version": __version__, "running_jobs": running, "library_dashboard": get_settings().library_dashboard}


@app.get("/api/status")
def status():
    extra = {"app_version": __version__, "url": get_settings().stash_url, "device": taggers.loaded_device(),
             "db": db.stats()}
    try:
        return {"ok": True, "version": stash().version(), **extra}
    except StashError as e:
        return {"ok": False, "error": str(e), **extra}


# ---- images ------------------------------------------------------------------
def _marker_exclude(mode: str) -> str | None:
    """For the "without marker tag" list: the marker tag's id to leave out."""
    if mode != "unmarked":
        return None
    marker = get_settings().marker_tag
    if not marker:
        raise HTTPException(400, "Set a marker tag in Settings to use this filter.")
    tag = stash().lookup_tag(marker)
    return tag["id"] if tag else None  # tag not created yet: no image has it


@app.get("/api/images")
def list_images(page: int = 1, per_page: int = 40, mode: str = "untagged", q: str = "",
                sort: str = "created_at", direction: str = "DESC", job: int | None = None,
                with_count: bool = True, gallery: str = ""):
    """A page of images. with_count=false leaves out the total (count: null), which roughly halves
    the time Stash takes; the page then asks /api/images/count for it separately."""
    if mode == "review":  # images batch jobs queued for review (kept in the app, not in Stash)
        count, ids = batch.review_page(job, page, per_page, _gallery_images(gallery))
        return {"count": count, "images": [image_summary(i) for i in stash().get_images(ids, IMAGE_FIELDS_UI)]}
    res = stash().find_images(page, per_page, mode, q, sort, direction, _marker_exclude(mode), with_count,
                              IMAGE_FIELDS_UI, gallery=gallery or None)
    return {"count": res["count"], "images": [image_summary(i) for i in res["images"]]}


def _gallery_images(gallery: str) -> list[str] | None:
    """The review queue limited to one gallery's images (from its page in the Library)."""
    return pending.review_images_in(stash(), gallery) if gallery else None


@app.get("/api/images/count")
def count_images(mode: str = "untagged", q: str = "", job: int | None = None, gallery: str = ""):
    if mode == "review":
        return {"count": batch.review_page(job, 1, 0, _gallery_images(gallery))[0]}
    return {"count": stash().count_images(mode, q, _marker_exclude(mode), gallery=gallery or None)}


@app.get("/api/image/{image_id}")
def get_image(image_id: str):
    return image_summary(stash().get_image(image_id, IMAGE_FIELDS_UI))


_thumbs: OrderedDict[str, bytes] = OrderedDict()
_thumb_lock = threading.Lock()


def _small_thumbnail(image_id: str, data: bytes) -> bytes | None:
    """Stash serves the original file as the thumbnail for some formats (e.g. animated
    webp), which can be many MB. Shrink those to a small JPEG for the grid."""
    with _thumb_lock:
        if image_id in _thumbs:
            return _thumbs[image_id]
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.seek(0)
            im.thumbnail((400, 400))
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=85)
    except Exception:  # noqa: BLE001 - not an image PIL can read; serve the original
        return None
    small = out.getvalue()
    with _thumb_lock:
        _thumbs[image_id] = small
        while len(_thumbs) > 2000:
            _thumbs.popitem(last=False)
    return small


@app.get("/api/image/{image_id}/file")
def image_file(image_id: str, request: Request, kind: str = "image"):
    img = stash().get_image(image_id)
    key = "thumbnail" if kind == "thumbnail" else "image"
    if key == "image":
        # Pass Range through so video can seek.
        upstream = stash().open_stream(img["paths"]["image"], request.headers.get("range"))
        ctype = upstream.headers.get("content-type", "application/octet-stream")
        size = int(upstream.headers.get("content-length") or 0)
        cache = {"Cache-Control": "private, max-age=3600"}
        if ctype.startswith("image/") and upstream.status_code == 200 and size <= WHOLE_IMAGE_MAX:
            # A picture: fetched whole, so the connection to Stash is free again at once.
            try:
                data = upstream.read()
            finally:
                upstream.close()
            return Response(data, media_type=ctype, headers=cache)
        # A clip (or a huge picture): streamed.
        headers = {k: upstream.headers[k] for k in ("content-length", "content-range", "accept-ranges")
                   if k in upstream.headers}
        return _ClosingStream(upstream, status_code=upstream.status_code, headers={**headers, **cache}, media_type=ctype)
    with _thumb_lock:
        cached = _thumbs.get(image_id)
    if cached is not None:
        return Response(cached, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
    found = stash().fetch_if_image(img["paths"]["thumbnail"])
    if found is None:
        # A clip without a generated thumbnail: Stash serves the video, so grab a frame instead.
        try:
            data, ctype = media.video_frame(stash(), img["paths"]["image"]), "image/jpeg"
        except Exception as e:  # noqa: BLE001 - no ffmpeg / unreadable video
            raise HTTPException(404, f"No thumbnail: {e}")
        force_small = True
    else:
        (data, ctype), force_small = found, False
    if force_small or len(data) > 300_000:
        small = _small_thumbnail(image_id, data)
        if small is not None:
            data, ctype = small, "image/jpeg"
    return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=3600"})


WHOLE_IMAGE_MAX = 64 * 1024 * 1024  # pictures up to this size are fetched whole rather than streamed


class _ClosingStream(StreamingResponse):
    """Streams a response from Stash and closes it however the stream ends. When the browser gives
    up on a clip partway (seeking, or turning the page), Starlette stops reading but never closes a
    plain generator, so its connection to Stash stayed open; at 100 of those every request to
    Stash waited, and the app looked cut off from Stash."""

    def __init__(self, upstream, **kwargs):
        super().__init__(self._chunks(upstream), **kwargs)
        self._upstream = upstream

    @staticmethod
    async def _chunks(upstream):
        chunks = upstream.iter_bytes(256 * 1024)
        while (chunk := await run_in_threadpool(next, chunks, None)) is not None:
            yield chunk

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self._upstream.close)


class PredictRequest(BaseModel):
    model: str | None = None
    refresh: bool = False
    review_job: int | None = None  # reviewing this job's queue (else: any writing job)
    # In review: the model of the job that queued the image (the default model if that one is no
    # longer offered, or the image isn't queued); model is then left out.
    follow_job: bool = False


@app.post("/api/image/{image_id}/predict")
def predict(image_id: str, body: PredictRequest):
    s = get_settings()
    review = batch.review_info(image_id, body.review_job)
    if body.follow_job:
        model = review["model"] if review and review.get("model") in taggers.MODELS else s.model
    else:
        model = body.model or s.model
    if model not in taggers.MODELS:
        raise HTTPException(400, f"Unknown model {model}")
    img = stash().get_image(image_id)
    fp = fingerprint(img)
    preds = None if body.refresh else db.get_prediction(model, image_id, fp)
    if preds is None:
        # Image "clips" (mp4/webm) can't be read by PIL: tag their thumbnail instead.
        try:
            data = media.fetch_still(stash(), img)
            preds = taggers.predict_bytes(model, data)
        except RuntimeError as e:
            raise HTTPException(500, str(e))
        except Exception as e:  # noqa: BLE001 - surface decode/model errors to the UI
            raise HTTPException(500, f"Tagging failed: {type(e).__name__}: {e}")
        db.put_predictions(model, [(image_id, fp, preds)])

    image = image_summary(img)
    out = match_predictions(preds, image, s, stash())
    feedback.annotate(out, model, s)
    if review and review.get("characters_only") and body.follow_job:
        # Queued by a characters-only job, reviewed with its model: just its characters and series
        # (the model's other tags were never what the job was for).
        out = [p for p in out if batch.is_character(p)]
    if review:
        # "auto" = the job's own decision, even if a different model is selected now.
        batch.mark_auto(out, review.pop("plan"))
    return {"model": model, "image": image, "predictions": out, "device": taggers.loaded_device(),
            "review": review}


class NewPerformer(BaseModel):
    name: str
    disambiguation: str = ""
    alias: str = ""  # raw model tag, stored as an alias so it matches next time


class SaveRequest(BaseModel):
    """Changes applied to every image in image_ids (Stash bulk update: add / remove)."""
    image_ids: list[str]
    add_tag_ids: list[str] = []
    new_tags: list[str] = []  # tag names, looked up or created
    series_tags: list[str] = []  # those of new_tags that are series (get the series parent tag)
    tag_sources: dict[str, str] = {}  # new tag name -> Danbooru tag, for its wiki description
    remove_tag_ids: list[str] = []
    add_performer_ids: list[str] = []
    new_performers: list[NewPerformer] = []
    remove_performer_ids: list[str] = []
    organized: bool | None = None  # None = leave unchanged
    set_rating: bool = False  # change the rating: to rating100, or clear it when that is None
    rating100: int | None = None
    model: str | None = None  # model whose suggestions the feedback is about
    feedback: list[dict] = []  # per image: what was kept / rejected (see app/feedback.py)
    # Reviewing (follow_job: each image's job's suggestions shown): images queued by a job told not
    # to add the marker tag don't get it from this save either.
    review_job: int | None = None
    follow_job: bool = False


@app.post("/api/images/save")
def save(body: SaveRequest):
    s = get_settings()
    client = stash()
    if not body.image_ids:
        raise HTTPException(400, "No images selected")
    created, skipped = [], []

    tag_ids = list(body.add_tag_ids)
    unmarked: set[str] = set()  # images that don't get the marker tag (their job's rule)
    if s.marker_tag and body.follow_job:
        for image_id in body.image_ids:
            review = batch.review_info(image_id, body.review_job)
            if review and review.get("no_marker"):
                unmarked.add(image_id)
    marking = bool(s.marker_tag) and not set(body.image_ids) <= unmarked
    names = list(body.new_tags) + ([s.marker_tag] if marking else [])
    marker_id = None
    for name in (n.strip() for n in names):
        if not name:
            continue
        tag = client.lookup_tag(name)
        if tag is None and name != s.marker_tag and body.tag_sources.get(name):  # another name of it?
            tag = find_tag(client, body.tag_sources[name], name, "general", s, ask_danbooru=True)
        if tag is None:
            if not s.create_missing_tags and name != s.marker_tag:
                skipped.append(name)
                continue
            parents = None
            if s.series_parent_tag and name in body.series_tags:
                parent = client.lookup_tag(s.series_parent_tag) or client.create_tag(s.series_parent_tag)
                parents = [parent["id"]]
            desc = None
            key = body.tag_sources.get(name) or danbooru.booru_source(name, s.tag_prefix)
            if name != s.marker_tag:
                if s.danbooru_tag_descriptions:
                    desc = danbooru.tag_description(key)
                parents = taggroups.with_group_parents(client, key, parents, s)
            tag = client.create_tag(name, parents, desc)
            created.append(tag["name"] + (" (with Danbooru description)" if desc else ""))
        if name == s.marker_tag:
            marker_id = tag["id"]
        tag_ids.append(tag["id"])

    performer_ids = list(body.add_performer_ids)
    for np_ in body.new_performers:
        name = np_.name.strip()
        if not name:
            continue
        perf = client.lookup_performer(name, np_.disambiguation, np_.alias)
        if perf is None:
            if not s.create_missing_performers:
                skipped.append(name)
                continue
            perf = client.create_performer(name, np_.disambiguation, [np_.alias])
            created.append(f"performer {perf_label(perf)}")
        performer_ids.append(perf["id"])

    tag_ids = list(dict.fromkeys(tag_ids))
    performer_ids = list(dict.fromkeys(performer_ids))
    # Never remove something that is also being added.
    remove_tags = [t for t in dict.fromkeys(body.remove_tag_ids) if t not in tag_ids]
    remove_perfs = [p for p in dict.fromkeys(body.remove_performer_ids) if p not in performer_ids]
    if body.set_rating:  # before the tag update, so the images it returns show the new rating
        client.set_rating(body.image_ids, body.rating100)
        autorate.keeper.touch()
    marked = [i for i in body.image_ids if i not in unmarked]
    if unmarked and marked and marker_id:  # some get the marker, some don't: it goes on separately
        tag_ids = [t for t in tag_ids if t != marker_id]
    images = client.bulk_update_images(body.image_ids, tag_ids, remove_tags, performer_ids, remove_perfs,
                                       body.organized)
    if unmarked and marked and marker_id:
        fresh = {i["id"]: i for i in client.bulk_update_images(marked, [marker_id], [], [], [], None)}
        images = [fresh.get(i["id"], i) for i in images]
    batch.mark_reviewed(body.image_ids)  # saved in the tagger: no longer waiting for review
    if body.feedback and body.model in taggers.MODELS:
        feedback.record(body.model, body.feedback)
    return {"images": [image_summary(i) for i in images], "created": created, "skipped": skipped}


def _custom_image(path: str | None) -> bool:
    # Stash returns a generated placeholder (…&default=true) when nothing was uploaded.
    return bool(path) and "default=true" not in path


@app.get("/api/info")
def info(kind: str = "tag", id: str = "", booru: str = "", name: str = ""):
    """Hover-card data: Stash description/image, else the Danbooru wiki summary."""
    out = {"name": name, "description": "", "source": None, "image": None, "aliases": [], "url": None}
    if id:
        client = stash()
        details = client.performer_details(id) if kind == "performer" else client.tag_details(id)
        if details:
            if kind == "performer":
                out["name"] = perf_label(details)
                out["description"] = (details.get("details") or "").strip()
                out["aliases"] = details.get("alias_list") or []
            else:
                out["name"] = details["name"]
                out["description"] = (details.get("description") or "").strip()
                out["aliases"] = details.get("aliases") or []
            if out["description"]:
                out["source"] = "stash"
            if _custom_image(details.get("image_path")):
                out["image"] = f"/api/info/image?kind={kind}&id={id}"
            if kind == "tag":
                out["url"] = f"{get_settings().stash_url}/tags/{id}"
            else:
                out["url"] = f"{get_settings().stash_url}/performers/{id}"
    if not out["description"] and get_settings().danbooru_descriptions:
        wiki = danbooru.wiki(booru or name)
        if wiki:
            out.update(description=wiki["text"], source="danbooru", danbooru_url=wiki["url"])
    return out


@app.get("/api/info/image")
def info_image(kind: str, id: str):
    client = stash()
    details = client.performer_details(id) if kind == "performer" else client.tag_details(id)
    if not details or not _custom_image(details.get("image_path")):
        raise HTTPException(404, "No image")
    data, ctype = client.fetch_bytes(details["image_path"])
    return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/tags/search")
def search_tags(q: str = "", limit: int = 15):
    q = q.strip().lower()
    if not q:
        return []
    seen, out = set(), []
    for key, tag in stash().tag_index().items():
        if q in key and tag["id"] not in seen:
            seen.add(tag["id"])
            out.append(tag)
    out.sort(key=lambda t: (not t["name"].lower().startswith(q), len(t["name"])))
    return out[:limit]


@app.get("/api/performers/search")
def search_performers(q: str = "", limit: int = 15):
    q = q.strip().lower()
    if not q:
        return []
    return [{"id": p["id"], "name": perf_label(p)} for p in stash().search_performers(q, limit)]


@app.get("/api/folders")
def folders(path: str = ""):
    """Browse Stash's library folders (for the folder picker next to the search boxes).
    No path: the libraries themselves. Folders outside them can't be listed."""
    client = stash()
    roots = client.library_roots()
    if not path:
        return {"path": None, "parent": None, "directories": roots}
    root = client.library_root_of(path, roots)
    if root is None:
        raise HTTPException(400, "Only folders inside Stash's libraries can be browsed")
    d = client.directory(path)
    if client.library_root_of(d["path"], roots) is None:  # whatever Stash made of the path
        raise HTTPException(400, "Only folders inside Stash's libraries can be browsed")
    at_root = client.library_root_of(d["parent"] or "", roots) is None
    return {"path": d["path"], "parent": None if at_root else d["parent"],
            "directories": sorted(d["directories"] or [], key=str.casefold)}


@app.post("/api/tags/refresh")
def refresh_tags():
    return {"tags": len(stash().tag_index(refresh=True)), "performers": len(stash().performer_index(refresh=True))}


# ---- batch jobs ----------------------------------------------------------------
class JobRequest(BaseModel):
    mode: str = "dry_run"
    filter_mode: str = "untagged"
    q: str = ""
    model: str | None = None
    rules: dict = {}
    max_images: int | None = None
    gallery: str | None = None        # only this gallery's images (started from its page)
    gallery_name: str | None = None


@app.get("/api/batch/defaults")
def batch_defaults():
    from dataclasses import asdict as _asdict
    return {"rules": _asdict(batch.Rules.defaults()), "gallery_rules": _asdict(gallerytags.GalleryRules.defaults()),
            "gallery_performer_rules": _asdict(gallerytags.GalleryRules.performer_defaults()),
            "owner_rules": _asdict(ownertags.OwnerRules.defaults()),
            "modes": batch.MODES, "enabled_modes": batch.ENABLED_MODES,
            "device": taggers.loaded_device(), "db": db.stats()}


class MissingItem(BaseModel):
    kind: str
    name: str
    booru: str | None = None


class MissingAction(BaseModel):
    items: list[MissingItem]
    target_id: str | None = None  # for alias


@app.get("/missing")
def missing_page():
    return FileResponse(ROOT / "static" / "missing.html")


@app.get("/api/missing")
def missing_list(job: int | None = None, show: str = "missing", kind: str = "", q: str = "",
                 page: int = 1, per_page: int = 50):
    return missing.page(job, stash(), show, kind, q, page, per_page)


class CreateAll(BaseModel):
    job: int | None = None
    kind: str = ""
    q: str = ""


@app.get("/api/missing/create-all")
def missing_create_all_status():
    return missing.create_all_status()


@app.post("/api/missing/create-all")
def missing_create_all(body: CreateAll):
    if body.kind and body.kind not in missing.KINDS:
        raise HTTPException(400, f"Unknown kind {body.kind}")
    try:
        return missing.start_create_all(stash(), body.job, body.kind, body.q)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/missing/create-all/stop")
def missing_create_all_stop():
    return missing.stop_create_all()


@app.post("/api/missing/{action}")
def missing_action(action: str, body: MissingAction):
    items = [i.model_dump() for i in body.items if i.kind in missing.KINDS]
    if not items:
        raise HTTPException(400, "Nothing selected")
    if action == "create":
        return {"results": missing.create(stash(), items)}
    if action == "alias":
        if len(items) != 1 or not body.target_id:
            raise HTTPException(400, "Alias one entry to one existing tag or performer")
        return {"results": [missing.alias(stash(), items[0], body.target_id)]}
    if action == "hide":
        return {"hidden": missing.hide(items)}
    if action == "unhide":
        return {"unhidden": missing.unhide(items)}
    raise HTTPException(404, "Unknown action")


class AccuracyAction(BaseModel):
    model: str
    key: str  # "<kind>:<tag>"
    action: str  # never | threshold | no_auto | auto | reset | dismiss
    value: float | None = None
    rec: str | None = None  # for dismiss


# ---- tag details: descriptions and images for tags / performers without them ---------------
@app.get("/details")
def details_page():
    return FileResponse(ROOT / "static" / "details.html")


def _details_kind(kind: str) -> str:
    if kind not in details.KINDS:
        raise HTTPException(400, f"Unknown kind {kind}")
    return kind


def _details_entry(kind: str, entry_id: str) -> dict:
    entry = stash().get_details(_details_kind(kind), entry_id)
    if entry is None:
        raise HTTPException(404, f"{kind.capitalize()} {entry_id} not found")
    return entry


@app.get("/api/details")
def list_details(kind: str = "tag", missing: str = "either", q: str = ""):
    if missing not in details.MISSING:
        raise HTTPException(400, f"Unknown filter {missing}")
    return details.list_entries(stash(), _details_kind(kind), missing, q.strip())


@app.get("/api/details/{kind}/{entry_id}")
def get_detail(kind: str, entry_id: str):
    return details.summary(kind, _details_entry(kind, entry_id))


@app.get("/api/details/{kind}/{entry_id}/suggest")
def suggest_details(kind: str, entry_id: str):
    """The Danbooru wiki summary for an entry (may wait for Danbooru's rate limit)."""
    found = details.suggest_text(kind, _details_entry(kind, entry_id))
    return found or {"text": None, "booru": None}


@app.get("/api/details/{kind}/{entry_id}/images")
def detail_images(kind: str, entry_id: str, mode: str = "confidence", seed: int = 0, offset: int = 0):
    if mode not in details.IMAGE_MODES:
        raise HTTPException(400, f"Unknown mode {mode}")
    return details.candidates(stash(), kind, _details_entry(kind, entry_id), mode, seed, max(0, offset))


@app.get("/api/details/{kind}/crop/{image_id}")
def detail_crop(kind: str, image_id: str):
    """How an image would look as the tag's / performer's image."""
    data = details.crop(stash(), image_id, _details_kind(kind))
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


class DetailsApply(BaseModel):
    kind: str
    id: str
    text: str | None = None
    image_id: str | None = None


@app.post("/api/details/apply")
def apply_details(body: DetailsApply):
    return details.apply(stash(), _details_kind(body.kind), body.id, body.text, body.image_id)


class DetailsSkip(BaseModel):
    kind: str
    id: str
    skipped: bool = True


@app.post("/api/details/skip")
def skip_detail(body: DetailsSkip):
    db.set_detail_skip(_details_kind(body.kind), body.id, body.skipped)
    return {"ok": True}


class DetailsFill(BaseModel):
    kind: str
    ids: list[str]
    text: bool = True
    image: bool = True
    min_score: float = details.AUTO_MIN_SCORE


@app.post("/api/details/plan")
def plan_details(body: DetailsFill):
    """Auto-fill preview: which entries would get which image (descriptions aren't previewed)."""
    return {"images": details.plan_images(stash(), _details_kind(body.kind), body.ids, body.min_score)}


@app.post("/api/details/fill")
def fill_details(body: DetailsFill):
    """Auto-fill: each entry's empty description from Danbooru and/or image from a confident match."""
    kind = _details_kind(body.kind)
    results = []
    for entry_id in body.ids:
        try:
            results.append({"ok": True, **details.fill(stash(), kind, entry_id, body.text, body.image, body.min_score)})
        except Exception as e:  # noqa: BLE001 - one failure shouldn't stop the rest
            results.append({"ok": False, "id": entry_id, "error": str(e)})
    return {"results": results}


# ---- tag hierarchy: parent tags from Danbooru's implications --------------------------------
@app.get("/hierarchy")
def hierarchy_page():
    return FileResponse(ROOT / "static" / "hierarchy.html")


@app.get("/api/hierarchy/status")
def hierarchy_status():
    """Whether Danbooru's answers are all saved; starts fetching the missing ones (with progress)."""
    return hierarchy.status(stash())


@app.post("/api/hierarchy/refresh")
def hierarchy_refresh():
    """Look every tag up on Danbooru again (the saved answers are used until replaced)."""
    return hierarchy.status(stash(), force=True)


@app.get("/api/hierarchy")
def hierarchy_groups():
    return hierarchy.build(stash())


class HierarchyApply(BaseModel):
    key: str
    parent_id: str | None = None
    new_name: str = ""
    child_ids: list[str] = []
    unticked_ids: list[str] = []
    also_parent_id: str | None = None


@app.post("/api/hierarchy/apply")
def hierarchy_apply(body: HierarchyApply):
    return hierarchy.apply(stash(), body.key, body.parent_id, body.new_name, body.child_ids, body.unticked_ids,
                           body.also_parent_id)


class HierarchySkip(BaseModel):
    key: str
    skipped: bool = True


@app.post("/api/hierarchy/skip")
def hierarchy_skip(body: HierarchySkip):
    db.set_hierarchy_skip(body.key, body.skipped)
    return {"ok": True}


# ---- tag hierarchy: categories from Danbooru's tag groups -----------------------------------
@app.get("/api/hierarchy/groups/status")
def taggroups_status():
    """Whether every tag group page is saved; starts fetching the missing ones (with progress)."""
    return taggroups.status(stash())


@app.post("/api/hierarchy/groups/refresh")
def taggroups_refresh():
    return taggroups.status(stash(), force=True)


@app.get("/api/hierarchy/groups")
def taggroups_list():
    return taggroups.build(stash())


class TagGroupTarget(BaseModel):
    id: str | None = None
    name: str = ""
    path: list[str] = []


class TagGroupPlacement(BaseModel):
    id: str
    path: list[str] = []


class TagGroupApply(BaseModel):
    page: str
    group: TagGroupTarget
    nodes: list[TagGroupTarget] = []
    placements: list[TagGroupPlacement] = []
    unticked_ids: list[str] = []


@app.post("/api/hierarchy/groups/apply")
def taggroups_apply(body: TagGroupApply):
    return taggroups.apply(stash(), body.page, body.group.model_dump(), [n.model_dump() for n in body.nodes],
                           [p.model_dump() for p in body.placements], body.unticked_ids)


# ---- gallery studios: suggest studios for galleries without one, copy studios down to images ------
@app.get("/series-suggestions")
def series_suggestions_page():
    return FileResponse(ROOT / "static" / "series-suggestions.html")


# Series suggestions (app/seriesfind.py): galleries that look like the parts of one story.
@app.get("/api/series-suggestions")
def series_suggestions(refresh: bool = False):
    return seriesfind.build(stash(), refresh)


class SeriesAccept(BaseModel):
    name: str = ""
    gallery_ids: list[str]
    series_id: int | None = None   # add to this series (else make one called name)
    key: str | None = None


@app.post("/api/series-suggestions/accept")
def series_suggestions_accept(body: SeriesAccept):
    try:
        return seriesfind.accept(body.name, body.gallery_ids, body.series_id, body.key)
    except lists.ListError as e:
        raise HTTPException(400, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))


class SeriesDismiss(BaseModel):
    key: str


@app.post("/api/series-suggestions/dismiss")
def series_suggestions_dismiss(body: SeriesDismiss):
    seriesfind.dismiss(body.key)
    return {"ok": True}


@app.post("/api/series-suggestions/undismiss")
def series_suggestions_undismiss(body: SeriesDismiss):
    seriesfind.undismiss(body.key)
    return {"ok": True}


@app.get("/api/library/gallery/{gallery_id}/series-suggestion")
def gallery_series_suggestion(gallery_id: str):
    """A series this gallery looks like part of (for its page, when it's in none)."""
    if lists.series_of(gallery_id):
        return None
    return seriesfind.for_gallery(stash(), gallery_id)


@app.get("/gallery-studios")
def gallery_studios_page():
    return FileResponse(ROOT / "static" / "gallery-studios.html")


@app.get("/api/gallery-studios")
def gallery_studios(refresh: bool = False):
    return studios.build(stash(), refresh)


class StudioAssign(BaseModel):
    gallery_ids: list[str]
    studio_id: str | None = None
    new_name: str | None = None
    images: bool = True  # also the galleries' images without a studio


@app.post("/api/gallery-studios/assign")
def gallery_studios_assign(body: StudioAssign):
    try:
        return studios.assign(stash(), body.gallery_ids, body.studio_id, body.new_name, body.images)
    except ValueError as e:
        raise HTTPException(400, str(e))


class StudioDismiss(BaseModel):
    gallery_ids: list[str]
    studio_key: str


@app.post("/api/gallery-studios/dismiss")
def gallery_studios_dismiss(body: StudioDismiss):
    studios.dismiss(body.gallery_ids, body.studio_key)
    return {"ok": True}


class StudioUndo(BaseModel):
    log_id: int


@app.post("/api/gallery-studios/undo")
def gallery_studios_undo(body: StudioUndo):
    try:
        return studios.undo(stash(), body.log_id)
    except KeyError:
        raise HTTPException(404, "Nothing to undo there (already undone?)")


@app.get("/api/gallery-studios/copy")
def gallery_studios_copy_status():
    return studios.copy_status(stash())


class StudioCopy(BaseModel):
    action: str  # start | stop


@app.post("/api/gallery-studios/copy")
def gallery_studios_copy(body: StudioCopy):
    if body.action == "start":
        return studios.start_copy(lambda: StashClient(get_settings()))
    if body.action == "stop":
        studios.stop_copy()
        return studios.copy_status()
    raise HTTPException(400, "action must be start or stop")


@app.get("/api/library/gallery/{gallery_id}/studio-suggestion")
def gallery_studio_suggestion(gallery_id: str):
    return {"suggestion": studios.for_gallery(stash(), gallery_id)}


# ---- duplicates: find and merge tags / performers that are the same ---------------------------
@app.get("/duplicates")
def duplicates_page():
    return FileResponse(ROOT / "static" / "duplicates.html")


@app.get("/api/duplicates/status")
def duplicates_status():
    """Whether Danbooru's renames are saved for every tag; starts fetching the rest."""
    return duplicates.status(stash())


@app.get("/api/duplicates")
def duplicates_list(kind: str = "tag"):
    if kind not in ("tag", "performer"):
        raise HTTPException(400, "kind must be tag or performer")
    return duplicates.build(stash(), kind)


@app.get("/api/duplicates/plan")
def duplicates_plan(keep: str, ids: str):
    """What merging these tags into `keep` would give (parents, children, aliases)."""
    return duplicates.plan_tags(stash(), keep, [i for i in ids.split(",") if i])


@app.get("/api/duplicates/entries")
def duplicates_entries(kind: str, ids: str):
    """Tags or performers by id, as a merge from their page shows them."""
    if kind not in ("tag", "performer"):
        raise HTTPException(400, "kind must be tag or performer")
    return duplicates.entries(stash(), kind, [i for i in ids.split(",") if i][:50])


class DuplicateMerge(BaseModel):
    kind: str
    keep_id: str
    merge_ids: list[str]
    name: str = ""
    disambiguation: str = ""
    description_from: str | None = None   # an id, "" for none, None to leave the kept one's
    image_from: str | None = None


@app.post("/api/duplicates/merge")
def duplicates_merge(body: DuplicateMerge):
    if body.kind == "tag":
        return duplicates.merge_tags(stash(), body.keep_id, body.merge_ids, body.name, body.description_from,
                                     body.image_from)
    if body.kind == "performer":
        return duplicates.merge_performers(stash(), body.keep_id, body.merge_ids, body.name, body.disambiguation,
                                           body.description_from, body.image_from)
    raise HTTPException(400, "kind must be tag or performer")


class DuplicateDismiss(BaseModel):
    kind: str
    key: str
    dismissed: bool = True


@app.post("/api/duplicates/dismiss")
def duplicates_dismiss(body: DuplicateDismiss):
    db.set_duplicate_dismissed(body.kind, body.key, body.dismissed)
    return {"ok": True}


@app.get("/api/duplicates/log")
def duplicates_log():
    return duplicates.merge_log()


@app.get("/accuracy")
def accuracy_page():
    return FileResponse(ROOT / "static" / "accuracy.html")


@app.get("/api/accuracy")
def accuracy(model: str | None = None):
    s = get_settings()
    model = model or s.model
    return {"model": model, "models": feedback.models_with_feedback(), "tags": feedback.analyse(model, s),
            "thresholds": {"general": s.threshold, "character": s.character_threshold}}


@app.post("/api/accuracy/apply")
def accuracy_apply(body: AccuracyAction):
    if body.model not in taggers.MODELS:
        raise HTTPException(400, f"Unknown model {body.model}")
    kind, _, tag = body.key.partition(":")
    if kind not in feedback.KINDS or not tag:
        raise HTTPException(400, "Bad tag key")
    if body.action == "never":
        feedback.never_suggest(tag)
    elif body.action == "threshold":
        if body.value is None:
            raise HTTPException(400, "Missing threshold")
        feedback.set_rule(body.model, body.key, threshold=body.value)
    elif body.action == "no_auto":
        feedback.set_rule(body.model, body.key, no_auto=True)
    elif body.action == "auto":
        feedback.set_rule(body.model, body.key, no_auto=False)
    elif body.action == "reset":
        feedback.set_rule(body.model, body.key, threshold=None, no_auto=False)
    elif body.action == "dismiss":
        feedback.dismiss(body.model, body.key, body.rec or "")
    else:
        raise HTTPException(404, "Unknown action")
    return {"ok": True}


@app.get("/api/review/jobs")
def review_jobs():
    return batch.review_jobs()


class RecheckRequest(BaseModel):
    job: int | None = None  # None = every job with images waiting
    include_dry_runs: bool = False  # with job None: dry runs too (as the Missing tags page counts them)


@app.post("/api/review/recheck")
def review_recheck(body: RecheckRequest):
    if body.job is None:
        return batch.recheck_all(body.include_dry_runs)
    try:
        job = batch.set_status(body.job, "recheck")
    except KeyError:
        raise HTTPException(404, "No such job")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"started": [job["id"]], "images": job["recheck"]["total"], "skipped": []}


@app.get("/api/jobs")
def jobs():
    return batch.list_jobs()


@app.post("/api/jobs")
def create_job(body: JobRequest):
    for name in batch.BLANKABLE:
        v = body.rules.get(name)
        if v is not None and str(v).strip() != "":
            try:
                if not 0 <= float(v) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a score from 0 to 1, or blank for "
                                         + ("the character threshold" if name not in batch.OPTIONAL else "never"))
    try:
        job_id = batch.create_job(body.mode, body.filter_mode, body.q.strip(), body.model or get_settings().model,
                                  body.rules, body.max_images, gallery=body.gallery, gallery_name=body.gallery_name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return batch.job_row(job_id)


class GalleryJobRequest(BaseModel):
    mode: str = "dry_run"
    scope: str = "tagged"   # tagged (galleries holding tagged images) | job (the galleries of one job's images)
    job: int | None = None  # with scope job
    q: str = ""
    studio: str | None = None
    studio_name: str | None = None
    performer: str | None = None
    performer_name: str | None = None
    rules: dict = {}
    max_galleries: int | None = None


@app.post("/api/gallery-jobs")
def create_gallery_job(body: GalleryJobRequest):
    try:
        job_id = gallerytags.create_job(body.mode, body.scope, body.model_dump(include={
            "job", "q", "studio", "studio_name", "performer", "performer_name"}), body.rules, body.max_galleries)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return batch.job_row(job_id)


@app.get("/api/gallery-jobs/estimate")
def gallery_job_estimate(scope: str = "tagged", job: int | None = None, q: str = "", studio: str = "",
                         performer: str = ""):
    """How many galleries a gallery job would look at (for a job's images: how many images it tagged)."""
    if scope == "job":
        return {"images": len(gallerytags._source_images(job or 0))}
    return {"galleries": gallerytags.count_tagged(stash(), {"q": q.strip(), "studio": studio, "performer": performer})}


class OwnerJobRequest(BaseModel):
    kind: str               # studios | performers
    mode: str = "dry_run"
    scope: str = "tagged"   # tagged (every one with tagged images) | job (those of one job's images)
    job: int | None = None  # with scope job
    rules: dict = {}
    limit: int | None = None


@app.get("/api/owner-jobs/estimate")
def owner_job_estimate(kind: str, min_tagged: int | None = None):
    """How many studios (or performers) have enough tagged images for a job to check."""
    if kind not in ownertags.KINDS:
        raise HTTPException(400, "kind must be studios or performers")
    rules = ownertags.OwnerRules.defaults()
    if min_tagged:
        rules.min_tagged = min_tagged
    return {"count": len(ownertags.candidates(stash(), kind, rules))}


@app.post("/api/owner-jobs")
def create_owner_job(body: OwnerJobRequest):
    try:
        job_id = ownertags.create_job(body.kind, body.mode, body.scope, {"job": body.job}, body.rules, body.limit)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return batch.job_row(job_id)


class RatingJobRequest(BaseModel):
    mode: str = "dry_run"     # dry_run | apply
    kinds: list[str] = ["galleries", "series", "performers", "studios"]
    replace: bool = False     # also replace ratings the app didn't set (once)


@app.post("/api/rating-jobs")
def create_rating_job(body: RatingJobRequest):
    try:
        job_id = autorate.create_job(body.mode, body.kinds, body.replace)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return batch.job_row(job_id)


class DeleteHide(BaseModel):
    hide: list[str] = []   # names to put on Never suggest first


@app.get("/api/delete-hide/{kind}/{entity_id}")
def delete_hide_preview(kind: str, entity_id: str):
    """What deleting a tag or performer would mean (its page asks first)."""
    if kind not in ("tag", "performer"):
        raise HTTPException(400, "kind must be tag or performer")
    got = entityedit.delete_preview(stash(), kind, entity_id)
    if got is None:
        raise HTTPException(404, f"No such {kind}")
    return got


@app.post("/api/delete-hide/{kind}/{entity_id}")
def delete_hide(kind: str, entity_id: str, body: DeleteHide):
    """Delete a tag or performer in Stash, putting its names on Never suggest first."""
    if kind not in ("tag", "performer"):
        raise HTTPException(400, "kind must be tag or performer")
    try:
        return entityedit.delete(stash(), kind, entity_id, body.hide)
    except LookupError as e:
        raise HTTPException(404, str(e))


class NeverCopy(BaseModel):
    kind: str            # galleries | studios | performers
    names: list[str]


@app.post("/api/never-copy/check")
def never_copy_check(body: NeverCopy):
    """Of these tag names, those the kind's never-copy lists don't cover yet."""
    if body.kind not in ("galleries", "studios", "performers"):
        raise HTTPException(400, "kind must be galleries, studios or performers")
    return {"missing": gallerytags.not_listed(stash(), body.kind, body.names)}


@app.post("/api/never-copy/add")
def never_copy_add(body: NeverCopy):
    if body.kind not in ("galleries", "studios", "performers"):
        raise HTTPException(400, "kind must be galleries, studios or performers")
    return {"added": gallerytags.add_never(body.kind, body.names)}


@app.get("/api/ratings/status")
def ratings_status():
    return autorate.status()


@app.get("/api/ratings/auto/{kind}/{entity_id}")
def rating_about(kind: str, entity_id: str):
    """How the app worked out this entry's rating, if it set it (null otherwise)."""
    if kind not in ("gallery", "series", "performer", "studio"):
        raise HTTPException(400, "kind must be gallery, series, performer or studio")
    return {"auto": autorate.about(kind, entity_id)}


@app.get("/api/jobs/{job_id}")
def job(job_id: int):
    row = batch.job_row(job_id)
    if not row:
        raise HTTPException(404, "No such job")
    return row


@app.post("/api/jobs/{job_id}/{action}")
def job_action(job_id: int, action: str, delete_created: bool = False):
    if action not in ("pause", "resume", "cancel", "retry", "undo", "recheck"):
        raise HTTPException(404, "Unknown action")
    try:
        return batch.set_status(job_id, action, delete_created)
    except KeyError:
        raise HTTPException(404, "No such job")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: int):
    try:
        return batch.delete_job(job_id)
    except KeyError:
        raise HTTPException(404, "No such job")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/jobs/{job_id}/items")
def job_items(job_id: int, status: str | None = None, limit: int = 40, offset: int = 0):
    return batch.job_items(job_id, status or None, min(limit, 200), offset)
