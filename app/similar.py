"""Similar images and galleries, from what's known about them: the tags and performers they have in
Stash, and the model's stored tag scores (the predictions table).

Two kinds of likeness, kept apart:
- "characters": the same characters and series: performers, series tags, and the model's character
  tags (with their series, as far as the Danbooru cache knows them; nothing is fetched for this).
- "content": what's in the picture: the other tags (scene, outfit, act...).

What the model saw and what's assigned in Stash are one: a model tag counts as the Stash tag it
matches (as the Tagging page matches them) and a character as its performer, so an image tagged by
hand is found from one the model tagged and the other way round. An assigned tag counts fully; a
model tag by its score.

Each image is a vector of tag weights times how rare the tag is (idf), so a rare tag counts for more
than 1girl does; very common tags, and tags that say nothing about the picture (the marker tag,
Favorite, ratings, watermarks...), are left out. Two images are alike by the cosine of their
vectors. A gallery's vector is its known pages' vectors added up, plus its own tags and performers.

The index is built in the background (kept in memory and saved under data/, so a restart doesn't
rebuild it) and rebuilt once a day when something changed: more predictions, or more images or
galleries with tags or performers. Which galleries an image is in is looked up in Stash once and kept
(image_galleries, shared with the review queue's gallery filter).

Queries: the image's own tags and performers (as they are now) and stored prediction make its
vector, so a change shows at once on its own page; its candidates come from the index. An image's
gallery-mates are left out.
"""
from __future__ import annotations

import json
import math
from array import array
import threading
import time
import zlib
from pathlib import Path

import numpy as np

from . import db
from .config import Settings, get_settings
from .stash import StashClient

KINDS = ("characters", "content")
CONTENT_MIN = 0.35      # a general tag counts from this score (the usual threshold)
CHARACTER_MIN = 0.5     # a character from this score
SERIES_WEIGHT = 0.7     # a character's series counts a bit less than the character
GALLERY_TAGS = 64       # ... and per gallery
COMMON = 0.4            # tags on more than this share of images say little: left out
# below this, "similar" is noise (characters: lower, so a shared series alone still counts)
MIN_SIMILARITY = {"characters": 0.05, "content": 0.12}
MIN_SHARED = 3          # content: fewer tags than this in common (or to go on) is weak evidence
TIE_BREAK = 0.05        # same characters: the content's likeness, a little, orders the many equal ones
MAX_RESULTS = 600       # the most a "like this" list goes to
REBUILD_SECONDS = 24 * 3600       # at most once a day, when something changed...
REBUILD_ANYWAY = 7 * 24 * 3600    # ... and weekly regardless (tag edits needn't change the counts)
OWN_WEIGHT = 1.0                  # a gallery's own tags, against its pages' together
STASH_CHUNK = 5000
CHECK_SECONDS = 1800
LOOKUP_CHUNK = 2000
CHARACTER, RATING = 4, 9
# About the file, not the picture: they'd make images by one uploader look alike.
META = {"watermark", "web_address", "signature", "artist_name", "patreon_logo", "patreon_username",
        "twitter_username", "pixiv_username", "fanbox_username", "dated", "logo", "artist_logo",
        "commentary_request", "english_commentary", "copyright_name", "character_name", "url",
        "simple_background", "white_background", "transparent_background", "grey_background",
        "jpeg_artifacts", "lowres", "highres", "absurdres", "tagme"}

INDEX_PATH = db.DB_PATH.parent / "similar-index.npz"

_lock = threading.Lock()
_building = threading.Lock()
_index: "Index | None" = None
_status = {"state": "idle", "step": "", "done": 0, "total": 0, "error": None}


def _cat_of(c) -> int:
    if isinstance(c, str):  # (older or other models: names)
        return CHARACTER if c == "character" else RATING if c == "rating" else 0
    return int(c)


class Mapper:
    """Names -> keys: a model tag -> the Stash tag it matches ("t:12"), a character -> its performer
    ("p:5"); unmatched ones keep the model's name ("g:maid", "c:rem_(re:zero)", "s:re:zero"). Also which
    Stash tags are series, and which say nothing about the picture."""

    def __init__(self, client: StashClient, s: Settings | None = None):
        from . import library
        self.client, self.s = client, s or get_settings()
        self.made = time.time()
        self._memo: dict[tuple, str | None] = {}
        self._series_memo: dict[str, list[str]] = {}
        prefix = (self.s.tag_prefix + "rating:").lower()
        self.excluded = {t["id"] for key, t in client.tag_index().items() if key.startswith(prefix) or key.startswith("rating:")}
        for name in (self.s.marker_tag, library.FAVORITE_TAG):
            t = client.lookup_tag(name) if name else None
            if t:
                self.excluded.add(t["id"])
        for m in META:
            t = self._find(m, "general")
            if t:
                self.excluded.add(t["id"])
        self.series_ids = set()
        for row in db.conn().execute("SELECT series FROM danbooru_series"):
            for entry in json.loads(row[0]):
                t = self._find(entry["name"], "copyright")
                if t:
                    self.series_ids.add(t["id"])

    def _find(self, name: str, category: str):
        from .matching import display_name, find_tag
        return find_tag(self.client, name, display_name(name, category, self.s), category, self.s)

    def character(self, name: str) -> str:
        key = ("c", name)
        if key not in self._memo:
            from .matching import character_name
            n, q = character_name(name)
            p = self.client.lookup_performer(n, q, name)
            self._memo[key] = f"p:{p['id']}" if p else f"c:{name}"
        return self._memo[key]

    def series(self, name: str) -> str:
        key = ("s", name)
        if key not in self._memo:
            t = self._find(name, "copyright")
            self._memo[key] = f"t:{t['id']}" if t else f"s:{name}"
        return self._memo[key]

    def general(self, name: str) -> tuple[str, str] | None:
        """(kind, key), or None for a tag that says nothing."""
        key = ("g", name)
        if key not in self._memo:
            t = self._find(name, "general")
            self._memo[key] = None if t and t["id"] in self.excluded else f"t:{t['id']}" if t else f"g:{name}"
        k = self._memo[key]
        if k is None:
            return None
        return ("characters", k) if k[2:] in self.series_ids and k.startswith("t:") else ("content", k)

    def series_of(self, character: str) -> list[str]:
        if character not in self._series_memo:
            got = db.get_series(character)
            self._series_memo[character] = [s["name"] for s in (got[0] if got else [])][:2]
        return self._series_memo[character]

    def stash_tag(self, tag_id: str) -> tuple[str, str] | None:
        if tag_id in self.excluded:
            return None
        return ("characters" if tag_id in self.series_ids else "content", f"t:{tag_id}")


def features(mapper: Mapper, preds=None, tag_ids=(), performer_ids=()) -> tuple[dict, dict]:
    """({key: weight} for characters, {key: weight} for content) from what's known of one image:
    its stored prediction ([[name, category, score]...]) and its tags and performers in Stash."""
    chars: dict[str, float] = {}
    content: dict[str, float] = {}
    put = lambda d, k, w: d.__setitem__(k, max(d.get(k, 0.0), w))  # noqa: E731
    for name, cat, score in preds or ():
        cat = _cat_of(cat)
        if cat == CHARACTER:
            if score >= CHARACTER_MIN:
                put(chars, mapper.character(name), score)
                for s in mapper.series_of(name):
                    put(chars, mapper.series(s), score * SERIES_WEIGHT)
        elif cat != RATING and score >= CONTENT_MIN and name not in META:
            got = mapper.general(name)
            if got:
                put(chars if got[0] == "characters" else content, got[1], score * (SERIES_WEIGHT if got[0] == "characters" else 1))
    for p in performer_ids:
        put(chars, f"p:{p}", 1.0)
    for t in tag_ids:
        got = mapper.stash_tag(t)
        if got:
            put(chars if got[0] == "characters" else content, got[1], SERIES_WEIGHT if got[0] == "characters" else 1.0)
    return chars, content


class Space:
    """One kind of likeness: the tags (vocab, idf) and, per tag, the images and galleries with it."""

    def __init__(self, vocab: list[str], idf: np.ndarray, post_ptr, post_img, post_w, gpost_ptr, gpost_gal, gpost_w,
                 gal_ptr, gal_col, gal_w):
        self.vocab = vocab
        self.col = {t: i for i, t in enumerate(vocab)}
        self.idf = idf
        self.post_ptr, self.post_img, self.post_w = post_ptr, post_img, post_w
        self.gpost_ptr, self.gpost_gal, self.gpost_w = gpost_ptr, gpost_gal, gpost_w
        self.gal_ptr, self.gal_col, self.gal_w = gal_ptr, gal_col, gal_w

    def vector(self, tags: list[tuple[str, float]], top: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        cols, ws = [], []
        for name, score in tags:
            i = self.col.get(name)
            if i is not None and self.idf[i] > 0:
                cols.append(i)
                ws.append(score * self.idf[i])
        cols, ws = np.array(cols, dtype=np.int64), np.array(ws, dtype=np.float64)
        if top and len(ws) > top:
            keep = np.argsort(-ws)[:top]
            cols, ws = cols[keep], ws[keep]
        n = math.sqrt(float((ws ** 2).sum()))
        return cols, (ws / n if n else ws)

    @staticmethod
    def _scores(cols, ws, ptr, who, w, size: int) -> np.ndarray:
        if not len(cols):
            return np.zeros(size)
        parts = [(who[ptr[c]:ptr[c + 1]], w[ptr[c]:ptr[c + 1]].astype(np.float64) * q) for c, q in zip(cols, ws)]
        idx = np.concatenate([p[0] for p in parts])
        return np.bincount(idx, weights=np.concatenate([p[1] for p in parts]), minlength=size)

    @staticmethod
    def _shared(cols, ptr, who, size: int) -> np.ndarray:
        if not len(cols):
            return np.zeros(size)
        return np.bincount(np.concatenate([who[ptr[c]:ptr[c + 1]] for c in cols]), minlength=size)

    def image_scores(self, cols, ws, n_images: int, damp: bool = False) -> np.ndarray:
        s = self._scores(cols, ws, self.post_ptr, self.post_img, self.post_w, n_images)
        if damp:  # (one or two tags in common is weak evidence, however rare they are)
            s *= np.minimum(1, self._shared(cols, self.post_ptr, self.post_img, n_images) / MIN_SHARED)
        return s

    def gallery_scores(self, cols, ws, n_galleries: int, damp: bool = False) -> np.ndarray:
        s = self._scores(cols, ws, self.gpost_ptr, self.gpost_gal, self.gpost_w, n_galleries)
        if damp:
            s *= np.minimum(1, self._shared(cols, self.gpost_ptr, self.gpost_gal, n_galleries) / MIN_SHARED)
        return s

    def gallery_vector(self, g: int) -> tuple[np.ndarray, np.ndarray]:
        a, b = self.gal_ptr[g], self.gal_ptr[g + 1]
        return self.gal_col[a:b].astype(np.int64), self.gal_w[a:b].astype(np.float64)


class Index:
    def __init__(self, meta: dict, img_ids, gal_ids, img_gal_ptr, img_gal, gal_img_ptr, gal_img, gal_pages, spaces):
        self.meta = meta
        self.img_ids, self.gal_ids = img_ids, gal_ids            # sorted int64
        self.img_gal_ptr, self.img_gal = img_gal_ptr, img_gal    # image -> gallery positions
        self.gal_img_ptr, self.gal_img = gal_img_ptr, gal_img    # gallery -> image positions
        self.gal_pages = gal_pages                               # analysed pages per gallery
        self.spaces: dict[str, Space] = spaces

    @staticmethod
    def _pos(ids: np.ndarray, x: str) -> int | None:
        try:
            v = int(x)
        except ValueError:
            return None
        i = int(np.searchsorted(ids, v))
        return i if i < len(ids) and ids[i] == v else None

    def image_pos(self, image_id: str) -> int | None:
        return self._pos(self.img_ids, image_id)

    def gallery_pos(self, gallery_id: str) -> int | None:
        return self._pos(self.gal_ids, gallery_id)

    # ---- saving / loading
    def save(self, path: Path) -> None:
        arrays = {"img_ids": self.img_ids, "gal_ids": self.gal_ids, "img_gal_ptr": self.img_gal_ptr, "img_gal": self.img_gal,
                  "gal_img_ptr": self.gal_img_ptr, "gal_img": self.gal_img, "gal_pages": self.gal_pages,
                  "meta": np.frombuffer(json.dumps(self.meta).encode(), dtype=np.uint8)}
        for k, s in self.spaces.items():
            arrays[f"{k}_vocab"] = np.frombuffer(json.dumps(s.vocab).encode(), dtype=np.uint8)
            for f in ("idf", "post_ptr", "post_img", "post_w", "gpost_ptr", "gpost_gal", "gpost_w", "gal_ptr", "gal_col", "gal_w"):
                arrays[f"{k}_{f}"] = getattr(s, f)
        tmp = path.with_suffix(".part.npz")
        np.savez(tmp, **arrays)
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Index":
        with np.load(path) as z:
            spaces = {}
            for k in KINDS:
                spaces[k] = Space(json.loads(z[f"{k}_vocab"].tobytes()), *(z[f"{k}_{f}"] for f in (
                    "idf", "post_ptr", "post_img", "post_w", "gpost_ptr", "gpost_gal", "gpost_w", "gal_ptr", "gal_col", "gal_w")))
            return cls(json.loads(z["meta"].tobytes()), z["img_ids"], z["gal_ids"], z["img_gal_ptr"], z["img_gal"],
                       z["gal_img_ptr"], z["gal_img"], z["gal_pages"], spaces)


# ---------------------------------------------------------------- building
# (Kept lean: 25M tag entries. Numbers rather than names, 32-bit where it'll do, and galleries one
# at a time, so a build stays well under a gigabyte.)
def _rows_to_csr(rows: np.ndarray, size: int) -> np.ndarray:
    ptr = np.zeros(size + 1, dtype=np.int64)
    np.cumsum(np.bincount(rows, minlength=size), out=ptr[1:])
    return ptr


def _galleries_of(client: StashClient, image_ids: list[str]) -> dict[str, list[str]]:
    """Each image's galleries: kept in image_galleries, looked up in Stash for those not known yet."""
    c = db.conn()
    known: dict[str, list[str]] = {}
    for row in c.execute("SELECT image_id, gallery_ids FROM image_galleries"):
        known[row[0]] = json.loads(row[1])
    todo = [i for i in image_ids if i not in known]
    _status.update(step="Finding which galleries the images are in", done=0, total=len(todo))
    for i in range(0, len(todo), LOOKUP_CHUNK):
        chunk = todo[i:i + LOOKUP_CHUNK]
        found = {img["id"]: [g["id"] for g in img.get("galleries") or []]
                 for img in client.get_images(chunk, fields="id galleries { id }")}
        now = time.time()
        c.executemany("INSERT OR REPLACE INTO image_galleries (image_id, gallery_ids, at) VALUES (?, ?, ?)",
                      [(x, json.dumps(found.get(x, [])), now) for x in chunk])
        known.update({x: found.get(x, []) for x in chunk})
        _status["done"] = i + len(chunk)
    return known


def _space(k: str, vocab: list[str], rows, cols, scores, n_old: int, where, gal_old_ptr, gal_old_rows, n_gal: int,
           own: dict[int, tuple[np.ndarray, np.ndarray]], model_keys: set[str], n_assigned: int) -> Space:
    """One kind's index from its entries (rows: images in reading order, ascending). own: a gallery's
    own tags and performers {gallery position: (columns, weights)}.
    How rare a tag is counts among the images that could have it: all of them for one the model gives,
    but only those with tags or performers in Stash for one only ever assigned there (else a tag on
    most of those would look rare)."""
    n_img = len(where)
    df = np.bincount(cols, minlength=len(vocab))  # (a tag appears once per image)
    pop = np.array([n_img if key in model_keys else max(1, n_assigned) for key in vocab], dtype=np.float64)
    idf = np.log((pop + 1) / (df + 1)).clip(min=0).astype(np.float32)
    if k == "content":
        idf[df > COMMON * pop] = 0
    keep = idf[cols] > 0
    rows, cols = rows[keep], cols[keep]
    w = scores[keep]
    del keep
    scores = None
    w *= idf[cols]
    # each image's length, in pieces (a float64 copy of 25M weights at once is 200 MB)
    sq = np.zeros(n_old)
    for i in range(0, len(w), 4_000_000):
        sq += np.bincount(rows[i:i + 4_000_000], weights=w[i:i + 4_000_000] ** 2, minlength=n_old)
    norms = np.sqrt(sq).astype(np.float32)
    norms[norms == 0] = 1
    for i in range(0, len(w), 4_000_000):
        w[i:i + 4_000_000] /= norms[rows[i:i + 4_000_000]]
    del sq, norms
    o = np.argsort(cols, kind="stable")
    post_ptr = _rows_to_csr(cols, len(vocab))
    post_img = where[rows[o]].astype(np.int32)
    post_w = w[o].astype(np.float16)
    del o
    # Galleries, one at a time: its pages' vectors added up, plus its own tags; its strongest kept.
    starts = np.searchsorted(rows, np.arange(n_old + 1))
    g_ptr = np.zeros(n_gal + 1, dtype=np.int64)
    g_cols, g_ws = [], []
    for g in range(n_gal):
        r = gal_old_rows[gal_old_ptr[g]:gal_old_ptr[g + 1]]
        a, n = starts[r], starts[r + 1] - starts[r]
        total = int(n.sum())
        acc = None
        if total:
            idx = np.repeat(a, n) + (np.arange(total) - np.repeat(np.cumsum(n) - n, n))
            acc = np.bincount(cols[idx], weights=w[idx], minlength=len(vocab))
            acc /= math.sqrt(float((acc ** 2).sum())) or 1
        if g in own:
            oc, ow = own[g]
            ow = ow * idf[oc]
            norm = math.sqrt(float((ow ** 2).sum()))
            if norm:
                acc = np.zeros(len(vocab)) if acc is None else acc
                np.add.at(acc, oc, OWN_WEIGHT * ow / norm)
        if acc is not None and acc.any():
            top = np.flatnonzero(acc)
            if len(top) > GALLERY_TAGS:
                top = top[np.argpartition(-acc[top], GALLERY_TAGS)[:GALLERY_TAGS]]
            vals = acc[top]
            vals = vals / math.sqrt(float((vals ** 2).sum()))
            g_cols.append(top.astype(np.int32))
            g_ws.append(vals.astype(np.float32))
            g_ptr[g + 1] = g_ptr[g] + len(top)
        else:
            g_ptr[g + 1] = g_ptr[g]
    gal_col = np.concatenate(g_cols) if g_cols else np.zeros(0, dtype=np.int32)
    gal_w = np.concatenate(g_ws) if g_ws else np.zeros(0, dtype=np.float32)
    g_rows = np.repeat(np.arange(n_gal, dtype=np.int64), np.diff(g_ptr))
    o = np.argsort(gal_col, kind="stable")
    return Space(vocab, idf, post_ptr, post_img, post_w, _rows_to_csr(gal_col, len(vocab)), g_rows[o].astype(np.int32),
                 gal_w[o].astype(np.float16), g_ptr, gal_col, gal_w)


_ASSIGNED = """query($f: FindFilterType, $i: {kind}FilterType) {{ find{plural}(filter: $f, {arg}: $i) {{
    {items} {{ id tags {{ id }} performers {{ id }} {extra} }} }} }}"""


def _assigned(client: StashClient, kind: str) -> dict[str, tuple[list, list, list]]:
    """Every image (kind "Image") or gallery ("Gallery") with tags or performers in Stash:
    {id: (tag ids, performer ids, gallery ids (images))}."""
    plural, arg, items = ("Images", "image_filter", "images") if kind == "Image" else ("Galleries", "gallery_filter", "galleries")
    q = _ASSIGNED.format(kind=kind, plural=plural, arg=arg, items=items, extra="galleries { id }" if kind == "Image" else "")
    out: dict[str, tuple[list, list, list]] = {}
    for field in ("tag_count", "performer_count"):  # (Stash can't OR them: one after the other)
        page = 1
        while True:
            got = client.gql(q, {"f": {"per_page": STASH_CHUNK, "page": page, "sort": "id", "direction": "ASC"},
                                 "i": {field: {"value": 0, "modifier": "GREATER_THAN"}}})[f"find{plural}"][items]
            for x in got:
                out[x["id"]] = ([t["id"] for t in x.get("tags") or []], [p["id"] for p in x.get("performers") or []],
                                [g["id"] for g in x.get("galleries") or []])
            if len(got) < STASH_CHUNK:
                break
            page += 1
    return out


def _signature(client: StashClient, model: str) -> list[int]:
    """What a rebuild would pick up, counted: predictions, and images and galleries with tags or performers."""
    sig = [db.conn().execute("SELECT COUNT(*) FROM predictions WHERE model = ?", (model,)).fetchone()[0]]
    for kind, plural, arg in (("Image", "Images", "image_filter"), ("Gallery", "Galleries", "gallery_filter")):
        for field in ("tag_count", "performer_count"):
            sig.append(client.gql(f"query($i: {kind}FilterType) {{ find{plural}({arg}: $i, filter: {{per_page: 0}}) {{ count }} }}",
                                  {"i": {field: {"value": 0, "modifier": "GREATER_THAN"}}})[f"find{plural}"]["count"])
    return sig


def build(client: StashClient, model: str | None = None) -> Index:
    model = model or get_settings().model
    c = db.conn()
    _status.update(state="building", step="Reading tags and performers from Stash", done=0, total=0, error=None)
    mapper = Mapper(client)
    signature = _signature(client, model)
    assigned = _assigned(client, "Image")
    n_assigned = len(assigned)
    own_raw = _assigned(client, "Gallery")
    total = signature[0]
    _status.update(step="Reading the stored predictions", done=0, total=total)
    ids = array("q")
    per_kind = {k: (array("i"), array("i"), array("f")) for k in KINDS}  # rows, tag numbers, weights
    numbers: dict[str, dict[str, int]] = {k: {} for k in KINDS}
    galleries_known: dict[str, list[str]] = {}

    def add(image_id: str, chars: dict, content: dict) -> None:
        if not chars and not content:
            return  # (nothing to go on)
        row = len(ids)
        ids.append(int(image_id))
        for k, feats in (("characters", chars), ("content", content)):
            r, tg, s = per_kind[k]
            num = numbers[k]
            r.extend([row] * len(feats))
            tg.extend(num.setdefault(key, len(num)) for key in feats)
            s.extend(feats.values())

    for n, (image_id, blob) in enumerate(c.execute("SELECT image_id, data FROM predictions WHERE model = ?", (model,))):
        if not str(image_id).isdigit():
            continue
        a = assigned.pop(image_id, None)
        if a:
            galleries_known[image_id] = a[2]
        add(image_id, *features(mapper, json.loads(zlib.decompress(blob)), a[0] if a else (), a[1] if a else ()))
        if n % 5000 == 0:
            _status["done"] = n
    for image_id, (tags, perfs, gals) in assigned.items():  # tagged in Stash, never seen by the model
        if image_id.isdigit():
            galleries_known[image_id] = gals
            add(image_id, *features(mapper, None, tags, perfs))
    del assigned
    raw_ids = np.frombuffer(ids, dtype=np.int64).copy() if len(ids) else np.zeros(0, dtype=np.int64)
    del ids
    order = np.argsort(raw_ids, kind="stable")
    img_ids = raw_ids[order]
    where = np.empty(len(order), dtype=np.int32)
    where[order] = np.arange(len(order), dtype=np.int32)   # reading order -> sorted position
    n_img = len(img_ids)

    # Which galleries each image is in (those read with their tags are known already).
    gal_map = _galleries_of(client, [str(i) for i in img_ids if str(i) not in galleries_known])
    gal_map.update(galleries_known)
    del galleries_known
    _status.update(step="Putting the index together", done=0, total=0)
    pi, pg_raw = array("i"), array("q")
    for p, i in enumerate(img_ids):
        for g in gal_map.get(str(i), ()):
            if g.isdigit():
                pi.append(p)
                pg_raw.append(int(g))
    del gal_map
    pi = np.frombuffer(pi, dtype=np.int32).astype(np.int64) if len(pi) else np.zeros(0, dtype=np.int64)
    pg_raw = np.frombuffer(pg_raw, dtype=np.int64).copy() if len(pg_raw) else np.zeros(0, dtype=np.int64)
    # A gallery's own tags and performers.
    own_feats = {}
    for gid, (tags, perfs, _) in own_raw.items():
        if gid.isdigit():
            ch, co = features(mapper, None, tags, perfs)
            if ch or co:
                own_feats[int(gid)] = (ch, co)
    del own_raw
    gal_ids = np.unique(np.concatenate([pg_raw, np.array(sorted(own_feats), dtype=np.int64)]))
    pg = np.searchsorted(gal_ids, pg_raw)
    n_gal = len(gal_ids)
    own = {k: {} for k in KINDS}
    for gid, feats in own_feats.items():
        g = int(np.searchsorted(gal_ids, gid))
        for k, d in zip(KINDS, feats):
            if d:
                own[k][g] = (np.array([numbers[k].setdefault(key, len(numbers[k])) for key in d], dtype=np.int64),
                             np.array(list(d.values()), dtype=np.float64))
    del own_feats
    o = np.argsort(pi, kind="stable")
    img_gal_ptr, img_gal = _rows_to_csr(pi, n_img), pg[o].astype(np.int32)
    o = np.argsort(pg, kind="stable")
    gal_img_ptr, gal_img = _rows_to_csr(pg, n_gal), pi[o].astype(np.int32)
    gal_pages = np.diff(gal_img_ptr).astype(np.int32)
    gal_old_rows = order[gal_img]                       # each gallery's images, in reading order numbers
    del pi, pg, pg_raw, o

    def arrays(k):  # (handed straight on, so _space can let them go as it goes)
        r, tg, s = per_kind.pop(k)
        return (np.frombuffer(r, dtype=np.int32) if len(r) else np.zeros(0, dtype=np.int32),
                np.frombuffer(tg, dtype=np.int32) if len(tg) else np.zeros(0, dtype=np.int32),
                np.frombuffer(s, dtype=np.float32) if len(s) else np.zeros(0, dtype=np.float32))

    model_keys = {v for v in mapper._memo.values() if v}  # (keys the model's tags map to)
    spaces = {k: _space(k, list(numbers[k]), *arrays(k), n_img, where, gal_img_ptr, gal_old_rows, n_gal, own[k],
                        model_keys, n_assigned) for k in KINDS}
    meta = {"model": model, "built": time.time(), "predictions": total, "images": n_img, "galleries": n_gal,
            "signature": signature}
    return Index(meta, img_ids, gal_ids, img_gal_ptr, img_gal, gal_img_ptr, gal_img, gal_pages, spaces)


# ---------------------------------------------------------------- the index in use
def index() -> Index | None:
    global _index
    with _lock:
        if _index is None and INDEX_PATH.exists():
            try:
                _index = Index.load(INDEX_PATH)
            except Exception:  # noqa: BLE001 - a broken file: build again
                INDEX_PATH.unlink(missing_ok=True)
        return _index


def status() -> dict:
    ix = index()
    return {**_status, "index": ix.meta if ix else None}


def stale(ix: Index | None, client: StashClient | None = None, model: str | None = None) -> bool:
    """None yet, another model, or a day old and something changed (a week old: anyway)."""
    model = model or get_settings().model
    if ix is None or ix.meta.get("model") != model or "signature" not in ix.meta:
        return True
    age = time.time() - ix.meta["built"]
    if age < REBUILD_SECONDS:
        return False
    if age > REBUILD_ANYWAY:
        return True
    return client is not None and _signature(client, model) != ix.meta["signature"]


def rebuild(client: StashClient) -> None:
    global _index
    if not _building.acquire(blocking=False):
        return  # (one at a time)
    try:
        ix = build(client)
        ix.save(INDEX_PATH)
        with _lock:
            _index = ix
        _status.update(state="idle", step="", done=0, total=0)
    except Exception as e:  # noqa: BLE001 - shown in status; tried again later
        _status.update(state="error", step="", error=str(e))
    finally:
        _building.release()


def start_rebuild(client: StashClient) -> bool:
    if _building.locked():
        return False
    threading.Thread(target=rebuild, args=(client,), name="similar-index", daemon=True).start()
    return True


class Builder:
    """Builds the index when there's none, and rebuilds it when it's stale (checked now and then)."""

    def __init__(self, client_factory):
        self._client = client_factory
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="similar-builder", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        if self._stop.wait(60):  # (let the app start first)
            return
        while True:
            try:
                client = self._client()
                if stale(index(), client):
                    rebuild(client)
            except Exception:  # noqa: BLE001 - try again next time
                pass
            if self._stop.wait(CHECK_SECONDS):
                return

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- queries
_mapper: list = [None]
MAPPER_SECONDS = 300


def mapper(client: StashClient) -> Mapper:
    m = _mapper[0]
    if m is None or time.time() - m.made > MAPPER_SECONDS:
        m = _mapper[0] = Mapper(client)
    return m


def _stored(image_id: str, model: str) -> list | None:
    row = db.conn().execute("SELECT data FROM predictions WHERE model = ? AND image_id = ?", (model, image_id)).fetchone()
    return json.loads(zlib.decompress(row[0])) if row else None


def _top(scores: np.ndarray, offset: int, limit: int, kind: str) -> tuple[list[int], list[float], int]:
    found = np.flatnonzero(scores >= MIN_SIMILARITY[kind])
    if len(found) > MAX_RESULTS:
        found = found[np.argpartition(-scores[found], MAX_RESULTS)[:MAX_RESULTS]]
    found = found[np.argsort(-scores[found], kind="stable")]
    page = found[offset:offset + limit]
    return [int(x) for x in page], [round(min(1.0, float(scores[x])), 3) for x in page], len(found)


def _empty(state: str, **extra) -> dict:
    return {"state": state, "ids": [], "scores": [], "count": 0, **extra}


def similar_images(client: StashClient, image_id: str, kind: str, offset: int = 0, limit: int = 12) -> dict:
    """{state, ids, scores, count}: images like this one, its gallery-mates left out.
    state: ok | building (no index yet) | nothing (no tags, performers or prediction) | no_characters | no_tags."""
    ix = index()
    if ix is None:
        return _empty("building")
    found = client.get_images([image_id], fields="id tags { id } performers { id } galleries { id }")
    img = found[0] if found else {}
    preds = _stored(image_id, ix.meta["model"])
    chars, content = features(mapper(client), preds, [t["id"] for t in img.get("tags") or []],
                              [p["id"] for p in img.get("performers") or []])
    if not chars and not content:
        return _empty("nothing")
    mine = chars if kind == "characters" else content
    space = ix.spaces[kind]
    cols, ws = space.vector(list(mine.items()))
    if not len(cols) or (kind == "content" and len(cols) < MIN_SHARED):
        return _empty("no_characters" if kind == "characters" else "no_tags")
    scores = space.image_scores(cols, ws, len(ix.img_ids), damp=kind == "content")
    if kind == "characters":
        ccols, cws = ix.spaces["content"].vector(list(content.items()))
        if len(ccols):
            scores += TIE_BREAK * ix.spaces["content"].image_scores(ccols, cws, len(ix.img_ids), damp=True) * (scores >= MIN_SIMILARITY["characters"])
    me = ix.image_pos(image_id)
    if me is not None:
        scores[me] = 0
    for gid in [g["id"] for g in img.get("galleries") or []]:  # (its galleries as they are now)
        g = ix.gallery_pos(gid)
        if g is not None:
            scores[ix.gal_img[ix.gal_img_ptr[g]:ix.gal_img_ptr[g + 1]]] = 0
    pos, sc, count = _top(scores, offset, limit, kind)
    return {"state": "ok", "ids": [str(ix.img_ids[p]) for p in pos], "scores": sc, "count": count}


def _gallery_vector(client: StashClient, ix: Index, gallery_id: str, kind: str):
    """((columns, weights), pages known, anything known) for a gallery: from the index, or, for one it
    doesn't have (new, or tagged since), worked out the same way from its pages and its own tags now."""
    g = ix.gallery_pos(gallery_id)
    if g is not None:
        return ix.spaces[kind].gallery_vector(g), int(ix.gal_pages[g]), True
    space = ix.spaces[kind]
    m = mapper(client)
    pages = client.gql("""query($g: [ID!]) { findImages(image_filter: {galleries: {value: $g, modifier: INCLUDES}},
        filter: {per_page: -1}) { images { id tags { id } performers { id } } } }""", {"g": [gallery_id]})["findImages"]["images"]
    total = np.zeros(len(space.vocab))
    known = 0
    for page in pages:
        ch, co = features(m, _stored(page["id"], ix.meta["model"]), [t["id"] for t in page.get("tags") or []],
                          [p["id"] for p in page.get("performers") or []])
        if ch or co:
            known += 1
        cols, ws = space.vector(list((ch if kind == "characters" else co).items()))
        np.add.at(total, cols, ws)
    norm = math.sqrt(float((total ** 2).sum()))
    if norm:
        total /= norm
    own = client.gql("query($id: ID!) { findGallery(id: $id) { tags { id } performers { id } } }", {"id": gallery_id})["findGallery"] or {}
    ch, co = features(m, None, [t["id"] for t in own.get("tags") or []], [p["id"] for p in own.get("performers") or []])
    cols, ws = space.vector(list((ch if kind == "characters" else co).items()))
    np.add.at(total, cols, OWN_WEIGHT * ws)
    top = np.flatnonzero(total)
    if len(top) > GALLERY_TAGS:
        top = top[np.argpartition(-total[top], GALLERY_TAGS)[:GALLERY_TAGS]]
    ws = total[top]
    norm = math.sqrt(float((ws ** 2).sum()))
    return (top.astype(np.int64), ws / norm if norm else ws), known, bool(known or own.get("tags") or own.get("performers"))


def similar_galleries(client: StashClient, gallery_id: str, kind: str, offset: int = 0, limit: int = 12) -> dict:
    """{state, ids, scores, count, analysed}: galleries like this one (analysed: its pages the index knows).
    state: ok | building | nothing (nothing known of it or its pages) | no_characters | no_tags."""
    ix = index()
    if ix is None:
        return _empty("building", analysed=0)
    (cols, ws), analysed, anything = _gallery_vector(client, ix, gallery_id, kind)
    if not len(cols) or (kind == "content" and len(cols) < MIN_SHARED):
        state = "nothing" if not anything else "no_characters" if kind == "characters" else "no_tags"
        return _empty(state, analysed=analysed)
    scores = ix.spaces[kind].gallery_scores(cols, ws, len(ix.gal_ids), damp=kind == "content")
    if kind == "characters":
        (ccols, cws), _, _ = _gallery_vector(client, ix, gallery_id, "content")
        if len(ccols):
            scores += TIE_BREAK * ix.spaces["content"].gallery_scores(ccols, cws, len(ix.gal_ids), damp=True) * (scores >= MIN_SIMILARITY["characters"])
    me = ix.gallery_pos(gallery_id)
    if me is not None:
        scores[me] = 0
    pos, sc, count = _top(scores, offset, limit, kind)
    return {"state": "ok", "ids": [str(ix.gal_ids[p]) for p in pos], "scores": sc, "count": count, "analysed": analysed}
