"""Fill in descriptions and images for Stash tags and performers that don't have them.

Descriptions come from the Danbooru wiki (the same summaries new tags get). Images come from the
user's own library: images the model was most confident show the tag or character (from saved
predictions), then images that have the tag or performer in Stash. A picked image is cropped
(square for tags, portrait for performers) and sent to Stash as the tag's or performer's image.
Only empty fields are filled: an existing description or image is never replaced.
"""
from __future__ import annotations

import base64
import heapq
import io
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageOps

from . import danbooru, db
from .config import get_settings
from .matching import is_clip
from .stash import StashClient, StashError

KINDS = ("tag", "performer")
MISSING = ("either", "description", "image")
IMAGE_MODES = ("confidence", "random")
CHOICES = 10             # image choices per "page" (More images… shows the next ones)
SERIES_CHECKS = 5        # same-named Danbooru characters whose series are compared with a performer's
SCAN_PAGE = 100          # an entry's images are looked through this many at a time (clips are skipped)
SCAN_PAGES = 10          # ... up to this many pages
AUTO_MIN_SCORE = 0.8     # auto-fill only uses images the model is at least this sure of
INDEX_TOP = 24           # best-scoring images kept per model tag in the index
INDEX_MIN_SCORE = 0.35   # predictions below this don't count as showing the tag
INDEX_MAX_AGE = 60       # seconds before the index checks for new predictions
TAG_SIZE = (512, 512)    # tag images: square
PERFORMER_SIZE = (512, 768)  # performer images: 2:3 portrait, like Stash's own


# ---- which Danbooru names an entry goes by ---------------------------------------------
def booru_keys(kind: str, entry: dict) -> list[str]:
    """Danbooru / model tag names that surely mean this entry, most likely first. For performers
    that's the model tags the app stored as aliases (rem_(re:zero)), "name (disambiguation)"
    and the bare name; the bare name only counts where it's known to be a character
    (see character_key and the category check in candidates)."""
    keys: list[str] = []
    if kind == "tag":
        keys.append(danbooru.booru_source(entry["name"], get_settings().tag_prefix))
        keys += [danbooru.booru_name(a) for a in entry.get("aliases") or []]
    else:
        aliases = entry.get("alias_list") or []
        keys += [a.strip().lower() for a in aliases if "_" in a]
        if entry.get("disambiguation"):
            keys.append(danbooru.booru_name(f'{entry["name"]} ({entry["disambiguation"]})'))
        keys.append(danbooru.booru_name(entry["name"]))
    return list(dict.fromkeys(k for k in keys if k))


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 1}


def character_key(entry: dict) -> str | None:
    """The Danbooru character tag for a performer, found by name: the only one with that name,
    the one whose series qualifier shares words with the disambiguation, or one that has
    nearly all of the name's posts. None when it's unclear (or Danbooru can't be reached)."""
    found = danbooru.character_tags(entry["name"]) or []
    if len(found) <= 1:
        return found[0]["name"] if found else None
    wanted = _words(entry.get("disambiguation") or "")
    if wanted:
        # The tag's own qualifier first (ahri_(league)), then its series on Danbooru
        # (scarlet_(ff7) -> final_fantasy_vii), for the few most-used candidates.
        for words_of in (lambda t: _words(t["name"].partition("_(")[2]),
                         lambda t: _words(" ".join(s["name"] for s in danbooru.series_for(t["name"]) or []))):
            scored = sorted(((len(wanted & words_of(t)), t["posts"], t["name"]) for t in found[:SERIES_CHECKS]),
                            reverse=True)
            if scored[0][0] and scored[0][0] > scored[1][0]:
                return scored[0][2]
    total = sum(t["posts"] for t in found)
    return found[0]["name"] if total and found[0]["posts"] >= 0.8 * total else None


def has_image(entry: dict) -> bool:
    return "default=true" not in (entry.get("image_path") or "default=true")


def text_of(kind: str, entry: dict) -> str:
    return (entry.get("description") if kind == "tag" else entry.get("details")) or ""


def label(entry: dict) -> str:
    return entry["name"] + (f' ({entry["disambiguation"]})' if entry.get("disambiguation") else "")


def summary(kind: str, entry: dict) -> dict:
    """Everything the editor shows for an entry. The image goes through the app (Stash may need
    the API key); Stash's timestamp in the path makes a replaced image load afresh."""
    image_url = None
    if has_image(entry):
        stamp = parse_qs(urlsplit(entry["image_path"]).query).get("t", [""])[0]
        image_url = f"/api/info/image?kind={kind}&id={entry['id']}&t={stamp}"
    return {
        "kind": kind, "id": entry["id"], "name": label(entry), "images": entry.get("image_count") or 0,
        "text": text_of(kind, entry), "has_text": bool(text_of(kind, entry).strip()),
        "has_image": has_image(entry), "image_url": image_url,
        "booru": booru_keys(kind, entry)[0] if kind == "tag" else None,
    }


# ---- listing -------------------------------------------------------------------------
def list_entries(client: StashClient, kind: str, missing: str, q: str = "") -> dict:
    """Every matching entry, most-used first, for the list: no descriptions, just what's missing.
    Skipped entries are included (marked), so the page can show or hide them."""
    res = client.find_missing_details(kind, missing, q, 1, -1)
    skips = db.detail_skips(kind)
    items = [{"id": e["id"], "name": label(e), "images": e.get("image_count") or 0,
              "has_text": bool(text_of(kind, e).strip()), "has_image": has_image(e), "skipped": e["id"] in skips}
             for e in res["items"]]
    return {"count": len(items), "skipped": sum(it["skipped"] for it in items), "items": items}


# ---- descriptions --------------------------------------------------------------------
def suggest_text(kind: str, entry: dict) -> dict | None:
    """{'text', 'booru'}: the Danbooru wiki summary under the first name that has a page. For a
    performer, a bare name (fern: the plant) is only used once Danbooru confirms the character."""
    keys = booru_keys(kind, entry)
    if kind == "performer":
        keys = keys[:-1]  # the bare name: replaced by the character it's confirmed as
        found = character_key(entry)
        if found:
            keys.append(found)
    for key in list(dict.fromkeys(keys))[:3]:
        text = danbooru.tag_description(key)
        if text:
            return {"text": text, "booru": key}
    return None


# ---- images: an index of the best-scoring saved predictions ------------------------------
_index: dict[str, list[tuple[float, str]]] = {}
_categories: dict[str, str] = {}  # model tag -> its category (general, character, ...)
_index_state: tuple[int, float] | None = None
_index_checked = 0.0
_index_lock = threading.Lock()


def _prediction_index() -> dict[str, list[tuple[float, str]]]:
    """Model tag name -> [(score, image_id)], best first (across every model)."""
    global _index, _categories, _index_state, _index_checked
    with _index_lock:
        if time.time() - _index_checked < INDEX_MAX_AGE and _index_state is not None:
            return _index
        c = db.conn()
        state = tuple(c.execute("SELECT COUNT(*), COALESCE(MAX(created), 0) FROM predictions").fetchone())
        _index_checked = time.time()
        if state == _index_state:
            return _index
        best: dict[str, list[tuple[float, str]]] = {}
        categories: dict[str, str] = {}
        for row in c.execute("SELECT image_id, data FROM predictions"):
            for p in db._unpack(row["data"]):
                if p["score"] < INDEX_MIN_SCORE:
                    continue
                categories[p["name"]] = p["category"]
                heap = best.setdefault(p["name"], [])
                item = (p["score"], row["image_id"])
                if len(heap) < INDEX_TOP:
                    heapq.heappush(heap, item)
                elif item > heap[0]:
                    heapq.heapreplace(heap, item)
        _index = {name: sorted(set(h), reverse=True) for name, h in best.items()}
        _categories = categories
        _index_state = state
        return _index


def predicted(client: StashClient, kind: str, entry: dict, min_score: float = 0.0) -> list[dict]:
    """Images the model was most sure show the entry: [{'id', 'score'}], best first (clips and
    deleted images left out)."""
    index = _prediction_index()
    scored: dict[str, float] = {}
    for key in booru_keys(kind, entry):
        if kind == "performer" and _categories.get(key) != "character":
            continue  # "raven" the bird isn't Raven the character
        for score, image_id in index.get(key, []):
            if score >= min_score:
                scored[image_id] = max(score, scored.get(image_id, 0))
    ranked = sorted(scored, key=scored.get, reverse=True)
    found = {img["id"]: img for img in client.get_images(ranked)} if ranked else {}
    return [{"id": i, "score": round(scored[i], 3)} for i in ranked if i in found and not is_clip(found[i])]


def candidates(client: StashClient, kind: str, entry: dict, mode: str = "confidence", seed: int = 0,
               offset: int = 0, limit: int = CHOICES) -> dict:
    """Image choices for an entry. "confidence": images the model has checked, surest first (only
    those). "random": images that have it in Stash, in a random order the seed keeps stable while
    paging. Clips are left out. {'items': [{'id', 'score'}], 'more': bool}"""
    if mode == "confidence":
        out = predicted(client, kind, entry)
    else:
        out, seen = [], set()
        wanted = offset + limit + 1  # one extra: is there more?
        for page in range(1, SCAN_PAGES + 1):
            batch = client.images_with(kind, entry["id"], SCAN_PAGE, page, sort=f"random_{seed}")
            for img in batch:
                if img["id"] not in seen and not is_clip(img):
                    out.append({"id": img["id"], "score": None})
                    seen.add(img["id"])
            if len(out) >= wanted or len(batch) < SCAN_PAGE:
                break
    return {"items": out[offset:offset + limit], "more": len(out) > offset + limit}


def crop(client: StashClient, image_id: str, kind: str) -> bytes:
    """The image, cropped and sized for a tag or performer, as a JPEG."""
    img = client.get_image(image_id)
    if is_clip(img):
        raise StashError("Clips can't be used as images")
    got = client.fetch_if_image(img["paths"]["image"])
    if not got:
        raise StashError(f"Image {image_id} isn't a picture")
    size = TAG_SIZE if kind == "tag" else PERFORMER_SIZE
    pic = Image.open(io.BytesIO(got[0]))
    pic.draft("RGB", (size[0] * 2, size[1] * 2))  # big JPEGs decode at a fraction of full size
    pic = ImageOps.exif_transpose(pic).convert("RGB")  # an animation's first frame
    # Portraits keep the top of the picture (where faces usually are); squares stay centred.
    pic = ImageOps.fit(pic, size, Image.LANCZOS, centering=(0.5, 0.5 if kind == "tag" else 0.25))
    buf = io.BytesIO()
    pic.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def cropped_image(client: StashClient, image_id: str, kind: str) -> str:
    """The cropped image as a data URL, the form Stash takes it in."""
    return "data:image/jpeg;base64," + base64.b64encode(crop(client, image_id, kind)).decode()


# ---- applying ------------------------------------------------------------------------
def apply(client: StashClient, kind: str, entry_id: str, text: str | None = None,
          image_id: str | None = None) -> dict:
    """Fill the entry's empty description and/or image. Returns the updated summary plus what
    was done. A field that isn't empty any more (changed meanwhile in Stash) is left alone."""
    entry = client.get_details(kind, entry_id)
    if entry is None:
        raise StashError(f"{kind.capitalize()} {entry_id} no longer exists")
    changes: dict = {}
    done: list[str] = []
    if text and text.strip() and not text_of(kind, entry).strip():
        changes["text"] = text.strip()
        done.append("description")
    if image_id and not has_image(entry):
        changes["image"] = cropped_image(client, image_id, kind)
        done.append("image")
    if changes:
        client.set_details(kind, entry_id, **changes)
        entry = client.get_details(kind, entry_id) or entry
    return {**summary(kind, entry), "done": done}


def auto_image(client: StashClient, kind: str, entry: dict, min_score: float = AUTO_MIN_SCORE) -> dict | None:
    """The image auto-fill would use: the model's surest match, if it's sure enough. Never just
    any image with the tag (that's left for picking by hand)."""
    top = predicted(client, kind, entry, min_score)
    return top[0] if top else None


def fill(client: StashClient, kind: str, entry_id: str, text: bool, image: bool,
         min_score: float = AUTO_MIN_SCORE) -> dict:
    """Auto-fill: the Danbooru description and/or a confident image, for whichever is empty."""
    entry = client.get_details(kind, entry_id)
    if entry is None:
        raise StashError(f"{kind.capitalize()} {entry_id} no longer exists")
    need_text = text and not text_of(kind, entry).strip()
    need_image = image and not has_image(entry)
    new_text = new_image = None
    if need_text:
        found = suggest_text(kind, entry)
        new_text = found["text"] if found else None
    if need_image:
        top = auto_image(client, kind, entry, min_score)
        new_image = top["id"] if top else None
    result = apply(client, kind, entry_id, new_text, new_image)
    # Asked for and empty, but nothing to fill it with (no wiki page, no confident image).
    skipped = [f for f, needed, got in (("description", need_text, new_text), ("image", need_image, new_image))
               if needed and not got]
    return {**result, "skipped": skipped}


def plan_images(client: StashClient, kind: str, ids: list[str], min_score: float = AUTO_MIN_SCORE) -> list[dict]:
    """Auto-fill's preview: [{'id', 'name', 'image_id', 'score'}] for the entries without an image
    that have a confident match. Quick: no Danbooru calls."""
    out = []
    for entry_id in ids:
        entry = client.get_details(kind, entry_id)
        if entry is None or has_image(entry):
            continue
        top = auto_image(client, kind, entry, min_score)
        if top:
            out.append({"id": entry_id, "name": label(entry), "image_id": top["id"], "score": top["score"]})
    return out
