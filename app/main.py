"""FastAPI app: serves the UI and bridges Stash <-> the tagger models."""
from __future__ import annotations

import io
import re
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from . import danbooru, db, taggers
from .config import ROOT, get_settings, save_settings
from .stash import StashClient, StashError

app = FastAPI(title="Stash BooruTagger")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

# Tags whose underscores are part of the face, not word separators.
KAOMOJI = {
    "0_0", "(o)_(o)", "+_+", "+_-", "._.", "<o>_<o>", "<|>_<|>", "=_=", ">_<", "3_3", "6_9", ">_o",
    "@_@", "^_^", "o_o", "u_u", "x_x", "|_|", "||_||",
}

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


def display_name(model_tag: str, category: str) -> str:
    s = get_settings()
    name = model_tag
    if category == taggers.RATING:
        name = "rating:" + name.removeprefix("rating:")
    if s.underscores_to_spaces and name not in KAOMOJI and len(name) > 3:
        name = name.replace("_", " ")
    if s.title_case and name not in KAOMOJI:
        name = " ".join(w[:1].upper() + w[1:] for w in name.split(" "))
    return s.tag_prefix + name


def _title(words: str) -> str:
    """'frozen (disney)' -> 'Frozen (Disney)'; only first letters change."""
    return re.sub(r"(^|[\s(])([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), words)


def character_name(model_tag: str) -> tuple[str, str]:
    """'rem_(re:zero)' -> ('Rem', 're:zero'); 'hatsune_miku' -> ('Hatsune Miku', '')."""
    m = re.match(r"^(.+?)_\(([^()]+)\)$", model_tag)
    base, qualifier = (m.group(1), m.group(2)) if m else (model_tag, "")
    return _title(base.replace("_", " ").strip()), qualifier.replace("_", " ").strip()


def perf_label(p: dict) -> str:
    return f'{p["name"]} ({p["disambiguation"]})' if p.get("disambiguation") else p["name"]


def fingerprint(image: dict) -> str:
    """Identifies the file's content, so saved predictions are redone when the file changes."""
    vf = (image.get("visual_files") or [{}])[0]
    for fp in vf.get("fingerprints") or []:
        if fp.get("type") in ("md5", "oshash") and fp.get("value"):
            return f'{fp["type"]}:{fp["value"]}'
    return f'{vf.get("path")}|{vf.get("size")}|{vf.get("mod_time")}'


def is_clip(image: dict) -> bool:
    files = image.get("visual_files") or []
    return bool(files) and files[0].get("__typename") == "VideoFile"


def image_summary(img: dict) -> dict:
    vf = (img.get("visual_files") or [{}])[0]
    return {
        "id": img["id"],
        "title": img.get("title") or (vf.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1],
        "organized": img.get("organized", False),
        "tags": img.get("tags") or [],
        "performers": [{"id": p["id"], "name": perf_label(p)} for p in img.get("performers") or []],
        "width": vf.get("width"),
        "height": vf.get("height"),
        "path": vf.get("path"),
        "is_clip": is_clip(img),
    }


# ---- pages / settings ------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/settings")
def read_settings():
    data = asdict(get_settings())
    data["has_api_key"] = bool(data.pop("stash_api_key"))
    return data


@app.post("/api/settings")
def write_settings(data: dict):
    data.pop("has_api_key", None)
    if not data.get("stash_api_key"):
        data.pop("stash_api_key", None)  # blank = keep current key
    if data.pop("clear_api_key", False):
        data["stash_api_key"] = ""
    if "model" in data and data["model"] not in taggers.MODELS:
        raise HTTPException(400, f"Unknown model {data['model']}")
    save_settings(data)
    reset_stash()
    return read_settings()


@app.get("/api/models")
def models():
    return [{"key": m.key, "label": m.label} for m in taggers.MODELS.values()]


@app.get("/api/status")
def status():
    extra = {"url": get_settings().stash_url, "device": taggers.loaded_device(), "db": db.stats()}
    try:
        return {"ok": True, "version": stash().version(), **extra}
    except StashError as e:
        return {"ok": False, "error": str(e), **extra}


# ---- images ------------------------------------------------------------------
@app.get("/api/images")
def list_images(page: int = 1, per_page: int = 40, mode: str = "untagged", q: str = "",
                sort: str = "created_at", direction: str = "DESC"):
    exclude = None
    if mode == "unmarked":
        marker = get_settings().marker_tag
        if not marker:
            raise HTTPException(400, "Set a marker tag in Settings to use this filter.")
        tag = stash().lookup_tag(marker)
        exclude = tag["id"] if tag else None  # tag not created yet: no image has it
    res = stash().find_images(page, per_page, mode, q, sort, direction, exclude)
    return {"count": res["count"], "images": [image_summary(i) for i in res["images"]]}


@app.get("/api/image/{image_id}")
def get_image(image_id: str):
    return image_summary(stash().get_image(image_id))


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
        # Stream the original (clips can be large) and pass Range through so video can seek.
        upstream = stash().open_stream(img["paths"]["image"], request.headers.get("range"))
        headers = {k: upstream.headers[k] for k in ("content-length", "content-range", "accept-ranges")
                   if k in upstream.headers}
        headers["Cache-Control"] = "private, max-age=3600"
        return StreamingResponse(_iter_and_close(upstream), status_code=upstream.status_code, headers=headers,
                                 media_type=upstream.headers.get("content-type", "application/octet-stream"))
    data, ctype = stash().fetch_bytes(img["paths"][key])
    if key == "thumbnail" and len(data) > 300_000:
        small = _small_thumbnail(image_id, data)
        if small is not None:
            data, ctype = small, "image/jpeg"
    return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=3600"})


def _iter_and_close(upstream):
    try:
        yield from upstream.iter_bytes(256 * 1024)
    finally:
        upstream.close()


class PredictRequest(BaseModel):
    model: str | None = None
    refresh: bool = False


@app.post("/api/image/{image_id}/predict")
def predict(image_id: str, body: PredictRequest):
    s = get_settings()
    model = body.model or s.model
    if model not in taggers.MODELS:
        raise HTTPException(400, f"Unknown model {model}")
    img = stash().get_image(image_id)
    fp = fingerprint(img)
    preds = None if body.refresh else db.get_prediction(model, image_id, fp)
    if preds is None:
        # Image "clips" (mp4/webm) can't be read by PIL: tag their thumbnail instead.
        data, _ = stash().fetch_bytes(img["paths"]["thumbnail" if is_clip(img) else "image"])
        try:
            preds = taggers.predict_bytes(model, data)
        except RuntimeError as e:
            raise HTTPException(500, str(e))
        except Exception as e:  # noqa: BLE001 - surface decode/model errors to the UI
            raise HTTPException(500, f"Tagging failed: {type(e).__name__}: {e}")
        db.put_predictions(model, [(image_id, fp, preds)])

    image = image_summary(img)
    on_image = {t["id"] for t in image["tags"]}
    perfs_on_image = {p["id"] for p in image["performers"]}
    blacklist = {b.lower() for b in s.blacklist}
    out = []
    seen = set()
    for p in preds:
        if p["category"] == taggers.RATING and not s.include_ratings:
            continue
        if p["category"] == taggers.CHARACTER and not s.include_characters:
            continue
        if p["name"].lower() in blacklist or p["name"].replace("_", " ").lower() in blacklist:
            continue
        if p["category"] == taggers.CHARACTER:
            # Characters become performers in Stash.
            name, qualifier = character_name(p["name"])
            existing = stash().lookup_performer(name, qualifier, p["name"])
            item = {
                **p, "kind": "performer",
                "display": perf_label(existing) if existing else (f"{name} ({qualifier})" if qualifier else name),
                "match_id": existing["id"] if existing else None,
                "on_image": bool(existing and existing["id"] in perfs_on_image),
                "new_name": name, "new_disambiguation": qualifier,
                "threshold": s.character_threshold,
            }
        else:
            name = display_name(p["name"], p["category"])
            existing = stash().lookup_tag(name)
            item = {
                **p, "kind": "tag",
                "display": existing["name"] if existing else name,
                "match_id": existing["id"] if existing else None,
                "on_image": bool(existing and existing["id"] in on_image),
                "threshold": s.threshold,
            }
        key = (item["kind"], item["match_id"] or item["display"].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    if s.suggest_series:
        out = add_series(out, preds, s, on_image, seen)
    return {"model": model, "image": image, "predictions": out, "device": taggers.loaded_device()}


SERIES_LOOKUP_MIN = 0.25  # only look up series for characters at least this likely


def add_series(out: list[dict], preds: list[dict], s, on_image: set[str], seen: set) -> list[dict]:
    """Add series (copyright) suggestions for the detected characters, via Danbooru."""
    chars = [p for p in preds if p["category"] == taggers.CHARACTER and p["score"] >= SERIES_LOOKUP_MIN][:5]
    if not chars:
        return out
    with ThreadPoolExecutor(max_workers=len(chars)) as ex:
        found = list(ex.map(lambda p: danbooru.series_for(p["name"]), chars))
    blacklist = {b.lower().replace(" ", "_") for b in s.blacklist}
    series: dict[tuple, dict] = {}
    for char, entries in zip(chars, found):
        for entry in entries or []:
            if entry["name"].lower() in blacklist:
                continue
            candidates = danbooru.series_name_candidates(entry["name"])
            existing = next((t for t in map(stash().lookup_tag, (s.tag_prefix + c for c in candidates)) if t), None)
            name = s.tag_prefix + (_title(candidates[-1]) if s.title_case else candidates[-1])
            key = ("tag", existing["id"] if existing else name.lower())
            if key in seen and key not in series:
                continue  # the model suggested this tag directly
            item = series.get(key)
            if item is None or char["score"] > item["score"]:
                series[key] = item = {
                    "name": entry["name"], "category": "copyright", "kind": "tag", "score": char["score"],
                    "display": existing["name"] if existing else name,
                    "match_id": existing["id"] if existing else None,
                    "on_image": bool(existing and existing["id"] in on_image),
                    "threshold": s.character_threshold,
                    "via": [], "frequency": entry["frequency"],
                }
            item["via"].append(char["name"])
    if not series:
        return out
    seen.update(series)
    return sorted(out + list(series.values()), key=lambda p: -p["score"])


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
    remove_tag_ids: list[str] = []
    add_performer_ids: list[str] = []
    new_performers: list[NewPerformer] = []
    remove_performer_ids: list[str] = []
    organized: bool | None = None  # None = leave unchanged


@app.post("/api/images/save")
def save(body: SaveRequest):
    s = get_settings()
    client = stash()
    if not body.image_ids:
        raise HTTPException(400, "No images selected")
    created, skipped = [], []

    tag_ids = list(body.add_tag_ids)
    names = list(body.new_tags) + ([s.marker_tag] if s.marker_tag else [])
    for name in (n.strip() for n in names):
        if not name:
            continue
        tag = client.lookup_tag(name)
        if tag is None:
            if not s.create_missing_tags and name != s.marker_tag:
                skipped.append(name)
                continue
            parents = None
            if s.series_parent_tag and name in body.series_tags:
                parent = client.lookup_tag(s.series_parent_tag) or client.create_tag(s.series_parent_tag)
                parents = [parent["id"]]
            tag = client.create_tag(name, parents)
            created.append(tag["name"])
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
    images = client.bulk_update_images(body.image_ids, tag_ids, remove_tags, performer_ids, remove_perfs,
                                       body.organized)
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


@app.post("/api/tags/refresh")
def refresh_tags():
    return {"tags": len(stash().tag_index(refresh=True)), "performers": len(stash().performer_index(refresh=True))}
