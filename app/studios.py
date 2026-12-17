"""Gallery studios: suggest a studio for galleries that have none, and give images their gallery's.

Suggestions come from signals any library can have, weighed by what this library's own galleries
that already have a studio show (nothing here assumes one way of organising files):
- a folder in the gallery's path is named after an existing studio (name or alias; case, spaces
  and punctuation don't count);
- most galleries in the same folder that have a studio have this one (learned, whatever the
  folder is called);
- most of the gallery's images that have a studio have this one;
- its file name's "[Circle]" or "[Circle (Artist)]" names an existing studio.
When none of those finds an existing studio, a new one is suggested: from the name's circle or
artist (whichever this library's studios follow, as far as its galleries show), and from the
gallery's folder when this library's galleries tend to sit in folders named after their studio.
Galleries are grouped by suggested studio; each shows its evidence. "Not this" is remembered per
gallery and studio. Assigning can also give the galleries' images that have no studio the same
one; each assignment can be undone.

Copying studios down: images with no studio, in galleries that have one, get their gallery's (an
image in galleries with different studios is left alone). It runs in the background, can be
stopped, and the last run can be undone.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter, defaultdict

from . import db, library
from .stash import StashClient, StashError

FOLDER_NAME, FOLDER_LEARNED, IMAGES, NAME = 3, 3, 3, 2   # signal weights (existing studios)
NEW_NAME, NEW_FOLDER = 2, 1                               # suggesting a new studio
LEARNED_MIN, LEARNED_SHARE = 3, 0.75     # a folder's galleries: at least 3 with a studio, 75% the same one
IMAGES_MAX = 200_000                     # images-with-a-studio signal: skipped past this many (one query)
CACHE_SECONDS = 600
CHUNK = 500
# Writing images' studios: Stash takes a while per image (a bulk update of 1,000 can outlast the
# client's 60 s timeout), so images go in small batches that grow while Stash keeps up and shrink
# when it slows.
WRITE_START, WRITE_MIN, WRITE_MAX = 100, 10, 500
WRITE_SLOW, WRITE_FAST = 20.0, 5.0     # seconds a batch took: shrink above, grow below
SETTLE_SECONDS, SETTLE_TRIES = 15, 4   # after a timeout: wait for Stash to finish, then check

# (Every gallery: only what's cheap for Stash. Covers and image counts cost it per gallery, so they're
# asked for only for the galleries without a studio.)
GALLERIES_Q = """{ findGalleries(filter: {per_page: -1}) { galleries { id title files { path } folder { path } studio { id } } } }"""
DETAILS_Q = """query($i: [ID!]) { findGalleries(ids: $i, filter: {per_page: -1}) { galleries { id image_count cover { id } } } }"""
STUDIOS_Q = "{ findStudios(filter: {per_page: -1}) { studios { id name aliases } } }"
ROOTS_Q = "{ configuration { general { stashes { path } } } }"
IMAGE_STUDIOS_COUNT_Q = """{ findImages(filter: {per_page: 0}, image_filter: {studios: {modifier: NOT_NULL},
    galleries_filter: {studios: {modifier: IS_NULL}}}) { count } }"""
IMAGE_STUDIOS_Q = """{ findImages(filter: {per_page: -1}, image_filter: {studios: {modifier: NOT_NULL},
    galleries_filter: {studios: {modifier: IS_NULL}}}) { images { studio { id } galleries { id } } } }"""
GALLERY_UPDATE_Q = "mutation($i: BulkGalleryUpdateInput!) { bulkGalleryUpdate(input: $i) { id } }"
IMAGE_UPDATE_Q = "mutation($i: BulkImageUpdateInput!) { bulkImageUpdate(input: $i) { id } }"


def norm(name: str | None) -> str:
    return re.sub(r"[\W_]+", "", (name or "").casefold())


def _dirs(path: str) -> list[str]:
    """The folders a gallery sits in, outermost first (not the gallery's own file or folder)."""
    return [p for p in re.split(r"[\\/]", path.rstrip("\\/"))[:-1] if p and not p.endswith(":")]


def _parent(path: str) -> str:
    return re.sub(r"[\\/]+[^\\/]*$", "", path.rstrip("\\/"))


def name_parts(g: dict) -> tuple[str | None, str | None]:
    """(circle, artist) from the file name: "[Circle (Artist)] Title", "[Circle, Artist] Title" or
    "[Circle] Title"."""
    circle = library.display_name({**g, "title": ""})["circle"]
    if not circle:
        return None, None
    m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", circle) or re.match(r"([^,]+),\s*([^,]+)$", circle)
    return (m.group(1).strip() or None, m.group(2).strip() or None) if m else (circle, None)


def _preferred(parts: tuple[str | None, str | None], prefer: str) -> str | None:
    circle, artist = parts
    return artist if prefer == "artist" and artist else circle


# ---- what this library shows --------------------------------------------------------------
def _learn(assigned: list[dict], keys: dict[str, set[str]], studio_keys: dict[str, set[str]]) -> dict:
    """From galleries that have a studio: do folders carry studio names, and does a studio follow
    the circle or the artist in "[Circle (Artist)]"; and which studios each folder holds."""
    folder_hits = circle = artist = 0
    by_folder: dict[str, Counter] = defaultdict(Counter)
    for g in assigned:
        sid, path = g["studio"]["id"], library.path_of(g)
        mine = studio_keys.get(sid, set())
        if any(norm(d) in mine for d in _dirs(path)):
            folder_hits += 1
        c, a = name_parts(g)
        if c and a:
            circle += norm(c) in mine
            artist += norm(a) in mine
        by_folder[norm(_parent(path))][sid] += 1
    return {"assigned": len(assigned),
            "folder_names": folder_hits / len(assigned) if len(assigned) >= 20 else None,
            "prefer": "artist" if artist > circle else "circle",
            "circle_vs_artist": [circle, artist], "by_folder": by_folder}


# ---- building the suggestions ---------------------------------------------------------------
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}


def _studio_maps(studios: list[dict]) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]]:
    keys: dict[str, set[str]] = defaultdict(set)      # name key -> studio ids
    studio_keys: dict[str, set[str]] = defaultdict(set)
    names = {}
    for s in studios:
        names[s["id"]] = s["name"]
        for n in [s["name"], *(s.get("aliases") or [])]:
            if norm(n):
                keys[norm(n)].add(s["id"])
                studio_keys[s["id"]].add(norm(n))
    return keys, studio_keys, names


def _dismissed() -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for r in db.conn().execute("SELECT gallery_id, studio_key FROM studio_dismissed"):
        out[r["gallery_id"]].add(r["studio_key"])
    return out


def suggest(g: dict, ctx: dict) -> dict | None:
    """The best studio for one gallery without one, with its evidence (None: no idea)."""
    keys, names, learned = ctx["keys"], ctx["names"], ctx["learned"]
    cands: dict[str, dict] = {}

    def add(key: str, weight: int, why: str, studio: dict):
        c = cands.setdefault(key, {"key": key, "studio": studio, "score": 0, "evidence": []})
        if why not in c["evidence"]:
            c["score"] += weight
            c["evidence"].append(why)

    def existing(sid: str) -> tuple[str, dict]:
        return f"id:{sid}", {"id": sid, "name": names.get(sid, sid), "new": False}

    path = library.path_of(g)
    for d in _dirs(path):
        if norm(d) in ctx["roots"]:
            continue
        found = keys.get(norm(d), set())
        if len(found) == 1:
            k, st = existing(next(iter(found)))
            add(k, FOLDER_NAME, f"folder “{d}”", st)
    held = learned["by_folder"].get(norm(_parent(path)))
    if held:
        sid, n = held.most_common(1)[0]
        total = sum(held.values())
        if total >= LEARNED_MIN and n / total >= LEARNED_SHARE:
            k, st = existing(sid)
            add(k, FOLDER_LEARNED, f"{n} of {total} galleries in its folder have it", st)
    imgs = ctx["image_studios"].get(g["id"])
    if imgs:
        sid, n = imgs.most_common(1)[0]
        if n >= max(1, ctx["image_counts"].get(g["id"], 0)) / 2:  # (at least half its images)
            k, st = existing(sid)
            add(k, IMAGES, f"{n} of its images have it", st)
    circle, artist = parts = name_parts(g)
    matched_name = False
    for part in (circle, artist):
        found = keys.get(norm(part), set()) if part else set()
        if len(found) == 1:
            k, st = existing(next(iter(found)))
            add(k, NAME, f"“{part}” in its name", st)
            matched_name = True
    if not any(not c["studio"]["new"] for c in cands.values()):
        # Nothing existing: a new studio, from the name and (where this library does it) the folder.
        pick = _preferred(parts, learned["prefer"])
        other = circle if pick == artist else artist
        if pick and not matched_name:
            add(f"new:{norm(pick)}", NEW_NAME, f"“{pick}” in its name",
                {"name": pick, "new": True, "alt": other})
        parent = _dirs(path)[-1] if _dirs(path) else None
        folder_ok = learned["folder_names"] is None or learned["folder_names"] >= 0.3
        # A folder holding several studios, or galleries named for different circles or artists, is a
        # container, not one studio's.
        mixed = (held and len(held) > 1) or len(ctx["folder_names"].get(norm(_parent(path)), ())) > 1
        if parent and folder_ok and not mixed and norm(parent) not in ctx["roots"] and not keys.get(norm(parent)):
            weight = NEW_FOLDER + (1 if (learned["folder_names"] or 0) >= 0.5 else 0)
            add(f"new:{norm(parent)}", weight, f"its folder “{parent}”", {"name": parent, "new": True, "alt": None})
    for key in ctx["dismissed"].get(g["id"], ()):
        cands.pop(key, None)
    if not cands:
        return None
    ranked = sorted(cands.values(), key=lambda c: (-c["score"], c["studio"]["new"], c["studio"]["name"].casefold()))
    best = ranked[0]
    return {**best, "agree": len(best["evidence"]), "others": [c["studio"]["name"] for c in ranked[1:4]]}


def build(client: StashClient, refresh: bool = False) -> dict:
    """Every gallery without a studio, grouped by suggested studio (kept 10 minutes)."""
    with _lock:
        if not refresh and _cache["data"] and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["data"]
        galleries = client.gql(GALLERIES_Q)["findGalleries"]["galleries"]
        studios = client.gql(STUDIOS_Q)["findStudios"]["studios"]
        try:
            roots = {norm(d) for s in client.gql(ROOTS_Q)["configuration"]["general"]["stashes"]
                     for d in re.split(r"[\\/]", s["path"]) if d}
        except Exception:  # noqa: BLE001 - only used to skip the library's own folders
            roots = set()
        keys, studio_keys, names = _studio_maps(studios)
        assigned = [g for g in galleries if g.get("studio")]
        missing = [g for g in galleries if not g.get("studio")]
        details = {}
        for i in range(0, len(missing), CHUNK):
            for d in client.gql(DETAILS_Q, {"i": [g["id"] for g in missing[i:i + CHUNK]]})["findGalleries"]["galleries"]:
                details[d["id"]] = d
        image_studios: dict[str, Counter] = defaultdict(Counter)
        if missing and client.gql(IMAGE_STUDIOS_COUNT_Q)["findImages"]["count"] <= IMAGES_MAX:
            for img in client.gql(IMAGE_STUDIOS_Q)["findImages"]["images"]:
                for gal in img.get("galleries") or []:
                    image_studios[gal["id"]][img["studio"]["id"]] += 1
        learned = _learn(assigned, keys, studio_keys)
        folder_names: dict[str, set[str]] = defaultdict(set)  # folder -> the circles/artists its galleries name
        for g in galleries:
            part = _preferred(name_parts(g), learned["prefer"])
            if part:
                folder_names[norm(_parent(library.path_of(g)))].add(norm(part))
        ctx = {"keys": keys, "names": names, "learned": learned, "roots": roots, "image_studios": image_studios,
               "image_counts": {k: v.get("image_count") or 0 for k, v in details.items()},
               "folder_names": folder_names, "dismissed": _dismissed()}
        groups: dict[str, dict] = {}
        unsure = 0
        for g in missing:
            s = suggest(g, ctx)
            if not s:
                unsure += 1
                continue
            grp = groups.setdefault(s["key"], {"key": s["key"], "studio": s["studio"], "galleries": []})
            d = library.display_name(g)
            more = details.get(g["id"], {})
            grp["galleries"].append({"id": g["id"], "name": d["name"], "full": d["full"], "path": library.path_of(g),
                                     "cover_id": (more.get("cover") or {}).get("id"), "images": more.get("image_count") or 0,
                                     "evidence": s["evidence"], "agree": s["agree"], "others": s["others"]})
        for grp in groups.values():
            grp["strong"] = sum(1 for x in grp["galleries"] if x["agree"] >= 2)  # (two or more signals agree)
        # Surest first: groups where every gallery has signals that agree, then by size.
        ordered = sorted(groups.values(), key=lambda x: (x["strong"] < len(x["galleries"]), not x["strong"],
                                                          -len(x["galleries"]), x["studio"]["name"].casefold()))
        data = {"at": time.time(), "galleries": len(galleries), "without": len(missing), "unsure": unsure,
                "groups": ordered,
                "learned": {"assigned": learned["assigned"], "folder_names": learned["folder_names"],
                            "prefer": learned["prefer"], "circle_vs_artist": learned["circle_vs_artist"]}}
        _cache.update(at=time.time(), data=data)
        return data


def for_gallery(client: StashClient, gallery_id: str) -> dict | None:
    """The suggestion for one gallery (from the page's list, built if need be)."""
    for grp in build(client)["groups"]:
        for g in grp["galleries"]:
            if g["id"] == gallery_id:
                return {"key": grp["key"], "studio": grp["studio"], "evidence": g["evidence"], "others": g["others"]}
    return None


def _forget(gallery_ids: set[str]) -> None:
    """Drop galleries from the kept list (assigned, or a suggestion turned down)."""
    data = _cache["data"]
    if not data:
        return
    for grp in data["groups"]:
        grp["galleries"] = [g for g in grp["galleries"] if g["id"] not in gallery_ids]
    data["groups"] = [g for g in data["groups"] if g["galleries"]]


# ---- acting on them -------------------------------------------------------------------------------
class ImageWriter:
    """Sets (or clears) the studio of many images in batches sized to how fast Stash is. A batch is
    passed to before() ahead of being sent, so whoever records it for Undo has it even if Stash
    doesn't answer in time; after a timeout the images Stash did change are checked for, and the
    rest are sent again."""

    def __init__(self, client: StashClient, sleep=time.sleep):
        self.client, self.sleep, self.size = client, sleep, WRITE_START

    def write(self, ids: list[str], studio_id: str | None, before=None, after=None, stop=None) -> int:
        done, i = 0, 0
        while i < len(ids):
            if stop and stop():
                break
            batch = ids[i:i + self.size]
            if before:
                before(batch)
            self._send(batch, studio_id)
            i += len(batch)
            done += len(batch)
            if after:
                after(len(batch))
        return done

    def _send(self, batch: list[str], studio_id: str | None) -> None:
        left = batch
        for attempt in range(3):
            started = time.time()
            try:
                self.client.gql(IMAGE_UPDATE_Q, {"i": {"ids": left, "studio_id": studio_id}})
            except StashError as e:
                if "Cannot reach Stash" not in str(e):
                    raise  # (Stash answered with an error: not a slow write)
                self.size = max(WRITE_MIN, self.size // 4)
                left = self._settle(left, studio_id)
                if not left:
                    return
                continue
            took = time.time() - started
            if took > WRITE_SLOW:
                self.size = max(WRITE_MIN, self.size // 2)
            elif took < WRITE_FAST and len(batch) >= self.size:
                self.size = min(WRITE_MAX, self.size * 2)
            return
        raise StashError("Stash keeps timing out writing images' studios; try again later")

    def _settle(self, ids: list[str], studio_id: str | None) -> list[str]:
        """After a timeout Stash usually carries on with the write: wait for it, then return the
        images it hasn't changed (all of them if it can't be asked)."""
        left = ids
        for _ in range(SETTLE_TRIES):
            self.sleep(SETTLE_SECONDS)
            try:
                found = self.client.gql("query($i: [ID!]) { findImages(ids: $i, filter: {per_page: -1}) { images { id studio { id } } } }",
                                        {"i": left})["findImages"]["images"]
            except StashError:
                continue
            now = {img["id"]: (img.get("studio") or {}).get("id") for img in found}
            left = [i for i in left if i in now and now[i] != studio_id]  # (an image gone from Stash is done with)
            if not left:
                break
        return left


def _chunks(ids: list[str]):
    for i in range(0, len(ids), CHUNK):
        yield ids[i:i + CHUNK]


def _studio_for(client: StashClient, studio_id: str | None, new_name: str | None) -> tuple[str, bool]:
    """The studio to use: the one given, or one by that name (made if there's none)."""
    if studio_id:
        return studio_id, False
    name = (new_name or "").strip()
    if not name:
        raise ValueError("Give the new studio a name")
    for s in client.gql(STUDIOS_Q)["findStudios"]["studios"]:
        if norm(name) in {norm(n) for n in [s["name"], *(s.get("aliases") or [])]}:
            return s["id"], False
    made = client.gql("mutation($i: StudioCreateInput!) { studioCreate(input: $i) { id } }", {"i": {"name": name}})
    return made["studioCreate"]["id"], True


def _images_without_studio(client: StashClient, gallery_ids: list[str]) -> list[str]:
    out: list[str] = []
    for chunk in _chunks(gallery_ids):
        data = client.gql("""query($g: [ID!]) { findImages(filter: {per_page: -1}, image_filter: {
            galleries: {value: $g, modifier: INCLUDES}, studios: {modifier: IS_NULL}}) { images { id } } }""", {"g": chunk})
        out += [i["id"] for i in data["findImages"]["images"]]
    return list(dict.fromkeys(out))


def assign(client: StashClient, gallery_ids: list[str], studio_id: str | None = None, new_name: str | None = None,
           images: bool = True) -> dict:
    if not gallery_ids:
        raise ValueError("Pick some galleries")
    sid, created = _studio_for(client, studio_id, new_name)
    for chunk in _chunks(gallery_ids):
        client.gql(GALLERY_UPDATE_Q, {"i": {"ids": chunk, "studio_id": sid}})
    image_ids = _images_without_studio(client, gallery_ids) if images else []
    # (Recorded before the images are written, so Undo has them even if that's cut short.)
    log_id = db.conn().execute(
        "INSERT INTO studio_log (at, kind, studio_id, created, gallery_ids, image_ids) VALUES (?, 'assign', ?, ?, ?, ?)",
        (time.time(), sid, int(created), json.dumps(gallery_ids), json.dumps(image_ids))).lastrowid
    _forget(set(gallery_ids))
    ImageWriter(client).write(image_ids, sid)
    return {"log_id": log_id, "studio_id": sid, "created": created, "galleries": len(gallery_ids), "images": len(image_ids)}


def undo(client: StashClient, log_id: int) -> dict:
    """Take a studio back off what one assignment (or copying run) gave it, and delete a studio it
    made if nothing else has it now."""
    row = db.conn().execute("SELECT * FROM studio_log WHERE id = ? AND undone IS NULL", (log_id,)).fetchone()
    if not row:
        raise KeyError(log_id)
    gallery_ids, image_ids = json.loads(row["gallery_ids"] or "[]"), json.loads(row["image_ids"] or "[]")
    if row["kind"] == "copy":
        image_ids = [r["image_id"] for r in db.conn().execute("SELECT image_id FROM studio_copied WHERE run_id = ?", (log_id,))]
    for chunk in _chunks(gallery_ids):
        client.gql(GALLERY_UPDATE_Q, {"i": {"ids": chunk, "studio_id": None}})
    ImageWriter(client).write(image_ids, None)
    deleted = False
    if row["created"]:
        used = client.gql("""query($s: [ID!]) { findStudios(ids: $s) { studios { gallery_count image_count scene_count } } }""",
                          {"s": [row["studio_id"]]})["findStudios"]["studios"]
        if used and not any(used[0].values()):
            client.gql("mutation($i: StudioDestroyInput!) { studioDestroy(input: $i) }", {"i": {"id": row["studio_id"]}})
            deleted = True
    db.conn().execute("UPDATE studio_log SET undone = ? WHERE id = ?", (time.time(), log_id))
    _cache["at"] = 0.0  # (rebuilt next time: those galleries are back)
    return {"galleries": len(gallery_ids), "images": len(image_ids), "deleted_studio": deleted}


def dismiss(gallery_ids: list[str], studio_key: str) -> None:
    db.conn().executemany("INSERT OR IGNORE INTO studio_dismissed (gallery_id, studio_key, at) VALUES (?, ?, ?)",
                          [(g, studio_key, time.time()) for g in gallery_ids])
    _cache["at"] = 0.0  # (their next best suggestion comes up when the list is built again)


# ---- copying studios down to images -----------------------------------------------------------------
COPY_COUNT_Q = """{ findImages(filter: {per_page: 0}, image_filter: {studios: {modifier: IS_NULL},
    galleries_filter: {studios: {modifier: NOT_NULL}}}) { count } }"""
COPY_PAGE_Q = """query($after: Int!) { findImages(filter: {per_page: 1000, sort: "id", direction: ASC}, image_filter: {
    studios: {modifier: IS_NULL}, galleries_filter: {studios: {modifier: NOT_NULL}},
    id: {value: $after, modifier: GREATER_THAN}}) { images { id galleries { studio { id } } } } }"""

_copy = {"running": False, "stop": False, "done": 0, "total": 0, "skipped": 0, "run_id": None, "error": None}
_copy_lock = threading.Lock()


def copy_status(client: StashClient | None = None) -> dict:
    with _copy_lock:
        out = dict(_copy)
    if client is not None and not out["running"]:
        out["waiting"] = client.gql(COPY_COUNT_Q)["findImages"]["count"]
    last = db.conn().execute("SELECT id, at, undone, image_ids FROM studio_log WHERE kind = 'copy' ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        n = db.conn().execute("SELECT COUNT(*) FROM studio_copied WHERE run_id = ?", (last["id"],)).fetchone()[0]
        out["last"] = {"id": last["id"], "at": last["at"], "undone": bool(last["undone"]), "images": n}
    return out


def start_copy(client_factory) -> dict:
    with _copy_lock:
        if _copy["running"]:
            return dict(_copy)
        run_id = db.conn().execute(
            "INSERT INTO studio_log (at, kind, studio_id, created, gallery_ids, image_ids) VALUES (?, 'copy', NULL, 0, '[]', '[]')",
            (time.time(),)).lastrowid
        _copy.update(running=True, stop=False, done=0, skipped=0, total=0, run_id=run_id, error=None)
    threading.Thread(target=_copy_run, args=(client_factory, run_id), name="studio-copy", daemon=True).start()
    return copy_status()


def stop_copy() -> None:
    with _copy_lock:
        _copy["stop"] = True


def _copy_run(client_factory, run_id: int) -> None:
    client = client_factory()
    try:
        with _copy_lock:
            _copy["total"] = client.gql(COPY_COUNT_Q)["findImages"]["count"]
        after = 0
        writer = ImageWriter(client)
        while True:
            with _copy_lock:
                if _copy["stop"]:
                    break
            images = client.gql(COPY_PAGE_Q, {"after": after})["findImages"]["images"]
            if not images:
                break
            after = int(images[-1]["id"])
            by_studio: dict[str, list[str]] = defaultdict(list)
            skipped = 0
            for img in images:
                studios = {g["studio"]["id"] for g in img.get("galleries") or [] if g.get("studio")}
                if len(studios) == 1:
                    by_studio[next(iter(studios))].append(img["id"])
                else:
                    skipped += 1  # galleries with different studios: left alone
            with _copy_lock:
                _copy["skipped"] += skipped
            for sid, ids in by_studio.items():
                def record(batch, sid=sid):  # (before it's sent: Undo has it even if Stash doesn't answer)
                    db.conn().executemany("INSERT INTO studio_copied (run_id, image_id, studio_id) VALUES (?, ?, ?)",
                                          [(run_id, i, sid) for i in batch])

                def progress(n):
                    with _copy_lock:
                        _copy["done"] += n
                writer.write(ids, sid, before=record, after=progress, stop=lambda: _copy["stop"])
    except Exception as e:  # noqa: BLE001 - shown on the page
        with _copy_lock:
            _copy["error"] = f"{type(e).__name__}: {e}"
    finally:
        with _copy_lock:
            _copy["running"] = False
        client.close()
