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

The index is built in the background and kept under data/similar-index/ (one file an array, read
from disk as it's needed, so a big one needn't fit in memory), and rebuilt once a day when something changed: more predictions, or more images or
galleries with tags or performers. Which galleries an image is in is looked up in Stash once and kept
(image_galleries, shared with the review queue's gallery filter).

Queries: the image's own tags and performers (as they are now) and stored prediction make its
vector, so a change shows at once on its own page; its candidates come from the index. A gallery's
is worked out the same way from its pages and its own tags and performers as they are now (kept
GALLERY_LIVE_SECONDS, for its page's two lists). An image's gallery-mates are left out.
"""
from __future__ import annotations

import gc
import heapq
import json
import math
import shutil
from array import array
import threading
import time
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
GALLERY_LIVE_SECONDS = 30         # a gallery's tags read for a query are kept this long (its page asks twice)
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

INDEX_HOME = db.DB_PATH.parent / "similar-index"       # one folder a build (v<ms>), the newest in use
LEGACY_PATH = db.DB_PATH.parent / "similar-index.npz"  # (before 0.8: read until the first new build)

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

    # ---- saving / loading: one .npy file an array, read from disk as it's needed
    ARRAYS = ("img_ids", "gal_ids", "img_gal_ptr", "img_gal", "gal_img_ptr", "gal_img", "gal_pages")
    SPACE_ARRAYS = ("idf", "post_ptr", "post_img", "post_w", "gpost_ptr", "gpost_gal", "gpost_w", "gal_ptr", "gal_col", "gal_w")
    folder: Path | None = None

    def save(self, folder: Path) -> None:
        def put(name: str, a) -> None:
            if isinstance(a, np.memmap) and a.filename and Path(a.filename).resolve().parent == folder.resolve():
                a.flush()  # (written in place by the build)
            else:
                np.save(folder / f"{name}.npy", np.asarray(a))

        for name in self.ARRAYS:
            put(name, getattr(self, name))
        for k, s in self.spaces.items():
            (folder / f"{k}_vocab.json").write_text(json.dumps(s.vocab), encoding="utf-8")
            for f in self.SPACE_ARRAYS:
                put(f"{k}_{f}", getattr(s, f))
        (folder / "meta.json").write_text(json.dumps(self.meta), encoding="utf-8")  # (last: it's complete)

    @classmethod
    def load(cls, folder: Path) -> "Index":
        def get(name: str):
            try:
                return np.load(folder / f"{name}.npy", mmap_mode="r")
            except ValueError:  # (an empty array can't be mapped)
                return np.load(folder / f"{name}.npy")

        spaces = {k: Space(json.loads((folder / f"{k}_vocab.json").read_text(encoding="utf-8")),
                           *(get(f"{k}_{f}") for f in cls.SPACE_ARRAYS)) for k in KINDS}
        ix = cls(json.loads((folder / "meta.json").read_text(encoding="utf-8")), *(get(n) for n in cls.ARRAYS), spaces)
        ix.folder = folder
        return ix

    @classmethod
    def load_npz(cls, path: Path) -> "Index":
        """An index saved before 0.8 (one .npz, read whole)."""
        with np.load(path) as z:
            spaces = {k: Space(json.loads(z[f"{k}_vocab"].tobytes()), *(z[f"{k}_{f}"] for f in cls.SPACE_ARRAYS))
                      for k in KINDS}
            return cls(json.loads(z["meta"].tobytes()), *(z[n] for n in cls.ARRAYS), spaces)

# ---------------------------------------------------------------- building
# Lean however big the library: each image's tag entries go to files on disk as they're read (the
# stored predictions and Stash's tagged images side by side, in image number order), and the index
# is put together from those files in passes, a block of tags at a time. Memory grows with the number
# of images (a few numbers each), not with their tags; a bigger library takes more passes instead.
BUILD_CHUNK = 1_000_000     # tag entries read from the files at a time
BUILD_BLOCK = 16_000_000    # tag entries put in their place in one pass over the files (6 bytes each)
GALLERY_CHUNK = 5000        # images whose galleries are looked up together


def _rows_to_csr(rows: np.ndarray, size: int) -> np.ndarray:
    ptr = np.zeros(size + 1, dtype=np.int64)
    np.cumsum(np.bincount(rows, minlength=size), out=ptr[1:])
    return ptr


class _Entries:
    """One kind's tag entries (image row, tag number, score), appended to files as they come."""
    TYPES = {"rows": ("i", np.int32), "cols": ("i", np.int32), "score": ("f", np.float32)}

    def __init__(self, folder: Path, k: str):
        self.paths = {f: folder / f"{k}_{f}.bin" for f in self.TYPES}
        self.files = {f: open(p, "wb") for f, p in self.paths.items()}
        self.n = 0
        self.df = np.zeros(0, dtype=np.int64)  # images with each tag
        self._fresh()

    def _fresh(self) -> None:
        self.buf = {f: array(code) for f, (code, _) in self.TYPES.items()}

    def add(self, row: int, cols: list[int], scores: list[float]) -> None:
        self.buf["rows"].extend([row] * len(cols))
        self.buf["cols"].extend(cols)
        self.buf["score"].extend(scores)
        if len(self.buf["rows"]) >= BUILD_CHUNK:
            self.flush()

    def flush(self) -> None:
        if not len(self.buf["rows"]):
            return
        counts = np.bincount(np.frombuffer(self.buf["cols"], dtype=np.int32))
        if len(counts) > len(self.df):
            self.df = np.concatenate([self.df, np.zeros(len(counts) - len(self.df), dtype=np.int64)])
        self.df[:len(counts)] += counts
        for f, b in self.buf.items():
            b.tofile(self.files[f])
        self.n += len(self.buf["rows"])
        self._fresh()

    def close(self) -> None:
        self.flush()
        for f in self.files.values():
            f.close()

    def arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The entries, read from the files as they're used."""
        return tuple(np.memmap(self.paths[f], dtype=dt, mode="r") if self.n else np.zeros(0, dtype=dt)
                     for f, (_, dt) in self.TYPES.items())


def _out(folder: Path, name: str, dtype, n: int) -> np.ndarray:
    """An array of the index, written in place on disk."""
    if not n:
        return np.zeros(0, dtype=dtype)
    return np.lib.format.open_memmap(folder / f"{name}.npy", mode="w+", dtype=dtype, shape=(n,))


def _chunks(n: int):
    for i in range(0, n, BUILD_CHUNK):
        yield slice(i, min(n, i + BUILD_CHUNK))


def _space(k: str, vocab: list[str], entries: _Entries, n_img: int, gal_ptr, gal_rows, n_gal: int,
           own: dict[int, tuple[np.ndarray, np.ndarray]], model_keys: set[str], n_assigned: int, folder: Path) -> Space:
    """One kind's index from its entries (in image order). own: a gallery's own tags and performers
    {gallery position: (columns, weights)}.
    How rare a tag is counts among the images that could have it: all of them for one the model gives,
    but only those with tags or performers in Stash for one only ever assigned there (else a tag on
    most of those would look rare)."""
    nv = len(vocab)
    df = np.zeros(nv, dtype=np.int64)
    df[:len(entries.df)] = entries.df
    pop = np.array([n_img if key in model_keys else max(1, n_assigned) for key in vocab], dtype=np.float64)
    idf = np.log((pop + 1) / (df + 1)).clip(min=0).astype(np.float32)
    if k == "content":
        idf[df > COMMON * pop] = 0
    rows, cols, score = entries.arrays()
    n = len(rows)
    step = f"Putting the index together ({k})"
    _status.update(step=step + ": weighing the tags", done=0, total=0)
    # Each image's length, and how many entries each tag keeps.
    sq = np.zeros(n_img)
    kept = np.zeros(nv, dtype=np.int64)
    for part in _chunks(n):
        c = np.asarray(cols[part])
        w = score[part] * idf[c]
        sq += np.bincount(rows[part], weights=w.astype(np.float64) ** 2, minlength=n_img)
        kept += np.bincount(c[idf[c] > 0], minlength=nv)
    norms = np.sqrt(sq).astype(np.float32)
    norms[norms == 0] = 1
    del sq
    # Each tag's images: a block of tags at a time, gathered from the files in one pass each.
    _status.update(step=step + ": each tag's images")
    post_ptr = np.zeros(nv + 1, dtype=np.int64)
    np.cumsum(kept, out=post_ptr[1:])
    post_img = _out(folder, f"{k}_post_img", np.int32, int(post_ptr[-1]))
    post_w = _out(folder, f"{k}_post_w", np.float16, int(post_ptr[-1]))
    c0 = 0
    while c0 < nv:
        c1 = c0 + 1
        while c1 < nv and post_ptr[c1 + 1] - post_ptr[c0] <= BUILD_BLOCK:
            c1 += 1
        base, size = int(post_ptr[c0]), int(post_ptr[c1] - post_ptr[c0])
        if size:
            b_img = np.empty(size, dtype=np.int32)
            b_w = np.empty(size, dtype=np.float16)
            cursor = np.zeros(c1 - c0, dtype=np.int64)
            for part in _chunks(n):
                c = np.asarray(cols[part])
                sel = (c >= c0) & (c < c1)
                sel[sel] = idf[c[sel]] > 0
                if not sel.any():
                    continue
                c, r, s = c[sel], np.asarray(rows[part])[sel], np.asarray(score[part])[sel]
                o = np.argsort(c, kind="stable")
                c, r, s = c[o], r[o], s[o]
                local = c - c0
                counts = np.bincount(local, minlength=c1 - c0)
                rank = np.arange(len(c)) - np.repeat(np.cumsum(counts) - counts, counts)
                at = post_ptr[c] - base + cursor[local] + rank
                b_img[at] = r
                b_w[at] = (s * idf[c] / norms[r]).astype(np.float16)
                cursor += counts
            post_img[base:base + size] = b_img
            post_w[base:base + size] = b_w
            del b_img, b_w
        c0 = c1
    # Galleries, one at a time: its pages' vectors added up, plus its own tags; its strongest kept.
    _status.update(step=step + ": galleries")
    # (each image's entries; the same type as rows, or numpy would copy all of them to compare)
    starts = np.searchsorted(rows, np.arange(n_img + 1, dtype=rows.dtype)).astype(np.int64)
    g_ptr = np.zeros(n_gal + 1, dtype=np.int64)
    g_cols, g_ws = [], []
    for g in range(n_gal):
        r = gal_rows[gal_ptr[g]:gal_ptr[g + 1]]
        a, cnt = starts[r], starts[r + 1] - starts[r]
        total = int(cnt.sum())
        acc = None
        if total:
            idx = np.repeat(a, cnt) + (np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt))
            c = np.asarray(cols[idx])
            w = score[idx] * idf[c] / norms[np.repeat(r, cnt)]
            acc = np.bincount(c, weights=w.astype(np.float64), minlength=nv)
            acc /= math.sqrt(float((acc ** 2).sum())) or 1
        if g in own:
            oc, ow = own[g]
            ow = ow * idf[oc]
            norm = math.sqrt(float((ow ** 2).sum()))
            if norm:
                acc = np.zeros(nv) if acc is None else acc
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
        if g % 2000 == 0:
            _status.update(done=g, total=n_gal)
    del rows, cols, score, starts  # (the entry files can go once this returns)
    gal_col = np.concatenate(g_cols) if g_cols else np.zeros(0, dtype=np.int32)
    gal_w = np.concatenate(g_ws) if g_ws else np.zeros(0, dtype=np.float32)
    g_rows = np.repeat(np.arange(n_gal, dtype=np.int64), np.diff(g_ptr))
    o = np.argsort(gal_col, kind="stable")
    return Space(vocab, idf, post_ptr, post_img, post_w, _rows_to_csr(gal_col, nv), g_rows[o].astype(np.int32),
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


def _assigned_images(client: StashClient):
    """Every image with tags or performers in Stash, in id order: (id, tag ids, performer ids, gallery ids).
    Read a page at a time (Stash can't OR the two counts: both, side by side)."""
    q = _ASSIGNED.format(kind="Image", plural="Images", arg="image_filter", items="images", extra="galleries { id }")

    def pages(field: str):
        page, last = 1, -1
        while True:
            got = client.gql(q, {"f": {"per_page": STASH_CHUNK, "page": page, "sort": "id", "direction": "ASC"},
                                 "i": {field: {"value": 0, "modifier": "GREATER_THAN"}}})["findImages"]["images"]
            for x in got:
                if x["id"].isdigit() and int(x["id"]) > last:  # (an image moved between pages: once)
                    last = int(x["id"])
                    yield (last, [t["id"] for t in x.get("tags") or []], [p["id"] for p in x.get("performers") or []],
                           [g["id"] for g in x.get("galleries") or []])
            if len(got) < STASH_CHUNK:
                return
            page += 1

    last = -1
    for item in heapq.merge(pages("tag_count"), pages("performer_count"), key=lambda x: x[0]):
        if item[0] != last:  # (one with both comes twice)
            last = item[0]
            yield item


def _predictions(c, model: str):
    """The stored predictions, in image id order: (id, blob)."""
    for image_id, blob in c.execute("SELECT image_id, data FROM predictions WHERE model = ? "
                                    "ORDER BY CAST(image_id AS INTEGER)", (model,)):
        if str(image_id).isdigit():
            yield int(image_id), blob


def build(client: StashClient, model: str | None = None) -> Index:
    """A new index, written to a folder of its own under INDEX_HOME (and then in use from there)."""
    model = model or get_settings().model
    INDEX_HOME.mkdir(parents=True, exist_ok=True)
    part = INDEX_HOME / "building"
    shutil.rmtree(part, ignore_errors=True)
    (part / "work").mkdir(parents=True)
    try:
        _build_into(client, model, part)
    except BaseException:
        gc.collect()
        shutil.rmtree(part, ignore_errors=True)
        raise
    gc.collect()  # (nothing may be left mapping its files before the folder is moved)
    shutil.rmtree(part / "work", ignore_errors=True)
    final = INDEX_HOME / f"v{time.time_ns() // 1_000_000}"
    part.rename(final)
    return Index.load(final)


def _build_into(client: StashClient, model: str, folder: Path) -> None:
    c = db.conn()
    _status.update(state="building", step="Reading tags and performers from Stash", done=0, total=0, error=None)
    mapper = Mapper(client)
    signature = _signature(client, model)
    own_raw = _assigned(client, "Gallery")
    total = signature[0]
    _status.update(step="Reading the stored predictions", done=0, total=total)
    entries = {k: _Entries(folder / "work", k) for k in KINDS}
    numbers: dict[str, dict[str, int]] = {k: {} for k in KINDS}
    ids = array("q")
    pi, pg_raw = array("i"), array("q")            # (image row, gallery id) pairs
    pending: list[tuple[int, int]] = []             # rows whose galleries are to be looked up
    unknown_rows, unknown_ids = array("i"), array("q")

    def galleries(row: int, gals) -> None:
        for g in gals:
            if g.isdigit():
                pi.append(row)
                pg_raw.append(int(g))

    def look_up() -> None:  # (galleries kept from earlier; the others from Stash at the end)
        known = {}
        keys = [str(i) for _, i in pending]
        q = f"SELECT image_id, gallery_ids FROM image_galleries WHERE image_id IN ({','.join('?' * len(keys))})"
        for image_id, gallery_ids in c.execute(q, keys):
            known[image_id] = json.loads(gallery_ids)
        for row, i in pending:
            got = known.get(str(i))
            if got is None:
                unknown_rows.append(row)
                unknown_ids.append(i)
            else:
                galleries(row, got)
        pending.clear()

    def add(image_id: int, preds, tags, perfs, gals) -> None:
        chars, content = features(mapper, preds, tags, perfs)
        if not chars and not content:
            return  # (nothing to go on)
        row = len(ids)
        ids.append(image_id)
        for k, feats in (("characters", chars), ("content", content)):
            if feats:
                num = numbers[k]
                entries[k].add(row, [num.setdefault(key, len(num)) for key in feats], list(feats.values()))
        if gals is None:
            pending.append((row, image_id))
            if len(pending) >= GALLERY_CHUNK:
                look_up()
        else:
            galleries(row, gals)

    # The predictions and Stash's tagged images, side by side in id order.
    n_assigned = done = 0
    preds, stash = _predictions(c, model), _assigned_images(client)
    p, a = next(preds, None), next(stash, None)
    while p is not None or a is not None:
        if a is None or (p is not None and p[0] < a[0]):
            add(p[0], db.unpack_rows(p[1], c), (), (), None)
            p, done = next(preds, None), done + 1
        elif p is None or a[0] < p[0]:  # (tagged in Stash, never seen by the model)
            add(a[0], None, a[1], a[2], a[3])
            a, n_assigned = next(stash, None), n_assigned + 1
        else:
            add(p[0], db.unpack_rows(p[1], c), a[1], a[2], a[3])
            p, a, done, n_assigned = next(preds, None), next(stash, None), done + 1, n_assigned + 1
        if done % 5000 == 0:
            _status["done"] = done
    if pending:
        look_up()
    for e in entries.values():
        e.close()
    # Galleries of images not seen before, from Stash (and kept).
    _status.update(step="Finding which galleries the images are in", done=0, total=len(unknown_ids))
    for i in range(0, len(unknown_ids), LOOKUP_CHUNK):
        chunk = [str(x) for x in unknown_ids[i:i + LOOKUP_CHUNK]]
        found = {img["id"]: [g["id"] for g in img.get("galleries") or []]
                 for img in client.get_images(chunk, fields="id galleries { id }")}
        now = time.time()
        c.executemany("INSERT OR REPLACE INTO image_galleries (image_id, gallery_ids, at) VALUES (?, ?, ?)",
                      [(x, json.dumps(found.get(x, [])), now) for x in chunk])
        for row, x in zip(unknown_rows[i:i + LOOKUP_CHUNK], chunk):
            galleries(row, found.get(x, []))
        _status["done"] = i + len(chunk)
    del unknown_rows, unknown_ids

    _status.update(step="Putting the index together", done=0, total=0)
    n_img = len(ids)
    img_ids = np.frombuffer(ids, dtype=np.int64).copy() if n_img else np.zeros(0, dtype=np.int64)  # (ascending)
    del ids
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
    del pi, pg, pg_raw, o

    model_keys = {v for v in mapper._memo.values() if v}  # (keys the model's tags map to)
    spaces = {}
    for k in KINDS:
        spaces[k] = _space(k, list(numbers[k]), entries[k], n_img, gal_img_ptr, gal_img, n_gal, own[k],
                           model_keys, n_assigned, folder)
    _status.update(step="Saving the index", done=0, total=0)
    meta = {"model": model, "built": time.time(), "predictions": total, "images": n_img, "galleries": n_gal,
            "signature": signature}
    Index(meta, img_ids, gal_ids, img_gal_ptr, img_gal, gal_img_ptr, gal_img, gal_pages, spaces).save(folder)

# ---------------------------------------------------------------- the index in use
def _newest() -> Path | None:
    if not INDEX_HOME.exists():
        return None
    done = [p for p in INDEX_HOME.glob("v*") if p.name[1:].isdigit() and (p / "meta.json").exists()]
    return max(done, key=lambda p: int(p.name[1:]), default=None)


def _clean_up(keep: Path | None) -> None:
    """Older builds (one still in use by a query is removed next time instead) and a pre-0.8 file."""
    gc.collect()
    for p in INDEX_HOME.glob("v*") if INDEX_HOME.exists() else ():
        if p != keep:
            shutil.rmtree(p, ignore_errors=True)
    if keep is not None:
        try:
            LEGACY_PATH.unlink(missing_ok=True)
        except OSError:
            pass


def index() -> Index | None:
    global _index
    with _lock:
        if _index is None:
            folder = _newest()
            try:
                if folder is not None:
                    _index = Index.load(folder)
                elif LEGACY_PATH.exists():
                    _index = Index.load_npz(LEGACY_PATH)
            except Exception:  # noqa: BLE001 - broken: build again
                if folder is not None:
                    shutil.rmtree(folder, ignore_errors=True)
                else:
                    LEGACY_PATH.unlink(missing_ok=True)
        return _index

def status() -> dict:
    ix = index()
    return {**_status, "index": ix.meta if ix else None}


def stale(ix: Index | None, client: StashClient | None = None, model: str | None = None) -> bool:
    """None yet, another model, or a day old and something changed (a week old: anyway)."""
    model = model or get_settings().model
    if ix is None or ix.meta.get("model") != model or "signature" not in ix.meta:
        return True
    if ix.folder is None:  # (saved before 0.8, and held in memory whole: replaced at once)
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
        with _lock:
            _index = ix
        _clean_up(keep=ix.folder)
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
    return db.unpack_rows(row[0]) if row else None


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


def _stored_many(image_ids: list[str], model: str) -> dict[str, list]:
    out = {}
    for i in range(0, len(image_ids), 500):
        part = image_ids[i:i + 500]
        for r in db.conn().execute(f"SELECT image_id, data FROM predictions WHERE model = ? AND image_id IN ({','.join('?' * len(part))})",
                                   (model, *part)):
            out[str(r[0])] = db.unpack_rows(r[1])
    return out


_live: dict[tuple[str, str], tuple[float, list, tuple, bool]] = {}
_live_lock = threading.Lock()


def _gallery_features(client: StashClient, gallery_id: str, model: str) -> tuple[list, tuple, bool]:
    """(each known page's (characters, content), the gallery's own (characters, content), any own tags
    or performers): from Stash and the stored predictions as they are now, kept GALLERY_LIVE_SECONDS."""
    key, now = (str(gallery_id), model), time.time()
    with _live_lock:
        got = _live.get(key)
        if got and now - got[0] < GALLERY_LIVE_SECONDS:
            return got[1:]
    m = mapper(client)
    pages = client.gql("""query($g: [ID!]) { findImages(image_filter: {galleries: {value: $g, modifier: INCLUDES}},
        filter: {per_page: -1}) { images { id tags { id } performers { id } } } }""", {"g": [gallery_id]})["findImages"]["images"]
    preds = _stored_many([p["id"] for p in pages], model)
    feats = []
    for page in pages:
        ch, co = features(m, preds.get(str(page["id"])), [t["id"] for t in page.get("tags") or []],
                          [p["id"] for p in page.get("performers") or []])
        if ch or co:
            feats.append((ch, co))
    own = client.gql("query($id: ID!) { findGallery(id: $id) { tags { id } performers { id } } }", {"id": gallery_id})["findGallery"] or {}
    mine = features(m, None, [t["id"] for t in own.get("tags") or []], [p["id"] for p in own.get("performers") or []])
    result = (feats, mine, bool(own.get("tags") or own.get("performers")))
    with _live_lock:
        for k in [k for k, v in _live.items() if now - v[0] >= GALLERY_LIVE_SECONDS]:
            del _live[k]
        _live[key] = (now, *result)
    return result


def _gallery_vector(client: StashClient, ix: Index, gallery_id: str, kind: str):
    """((columns, weights), pages known, anything known) for a gallery, from its pages and its own
    tags and performers as they are now (as the index works one out), so a tag just added counts at
    once on its page. (The galleries it's compared with are as the index last saw them.)"""
    space = ix.spaces[kind]
    feats, (own_ch, own_co), has_own = _gallery_features(client, gallery_id, ix.meta["model"])
    total = np.zeros(len(space.vocab))
    for ch, co in feats:
        cols, ws = space.vector(list((ch if kind == "characters" else co).items()))
        np.add.at(total, cols, ws)
    known = len(feats)
    norm = math.sqrt(float((total ** 2).sum()))
    if norm:
        total /= norm
    cols, ws = space.vector(list((own_ch if kind == "characters" else own_co).items()))
    np.add.at(total, cols, OWN_WEIGHT * ws)
    top = np.flatnonzero(total)
    if len(top) > GALLERY_TAGS:
        top = top[np.argpartition(-total[top], GALLERY_TAGS)[:GALLERY_TAGS]]
    ws = total[top]
    norm = math.sqrt(float((ws ** 2).sum()))
    return (top.astype(np.int64), ws / norm if norm else ws), known, bool(known or has_own)


def similar_galleries(client: StashClient, gallery_id: str, kind: str, offset: int = 0, limit: int = 12) -> dict:
    """{state, ids, scores, count, analysed}: galleries like this one (analysed: its pages with anything known).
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
