"""Rating galleries, series, performers and studios from their rated images (like Stash's Auto Rater
plugin, for a library of images and galleries).

A gallery's rating is the average of its rated pages, pulled towards the library's average rating
(that of every rated image) as if it had `gallery_weight` more pages rated at the average: a few
ratings can't move it far, many can. A performer's or studio's is worked out the same way from its
galleries, one vote per gallery (the plain average of its rated pages: pulled towards the library's
only once, here), with `owner_weight`; a rated
image of its in no gallery votes on its own. A series (app/lists.py: kept in the app, not in Stash) is
rated like them from its parts, and its boosts are its parts' added up. Nothing is rated with fewer than `min_pages` rated pages
(galleries) or `min_galleries` votes (performers and studios).

Small boosts go on top, each `boost × ln(1 + count)` rating points (0-10): favorite pages (the
Favorite tag), O counts, and times finished in the reader; and a flat `self_favorite_boost` for a
gallery, performer or studio that is itself a favorite (the gallery's Favorite tag, Stash's favorite
for performers and studios).

The app remembers each rating it writes (auto_ratings). A rating is only ever written where there's
none, or where it's still the one the app last wrote: change it (here or in Stash) and it's yours,
left alone from then on. A job can be told to replace the ratings already there once ("replace").

Jobs (kind 'ratings') run on the batch runner: job_items hold "galleries:12"-style ids, each with its
plan (old and new rating, votes, boosts), and Undo puts the old ratings back. Once an apply job has
run, `Keeper` keeps them up to date: shortly after a rating changes in the app, and every
`rating_check_every` minutes for ratings made in Stash.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, fields

from . import db, library
from .config import Settings, get_settings
from .matching import perf_label
from .stash import StashClient, StashError

log = logging.getLogger(__name__)

KIND = "ratings"
TARGETS = ("galleries", "series", "performers", "studios")
MODES = ("dry_run", "apply")
PAGE = 5000          # images read from Stash at a time
CHUNK = 50           # entries written between saves of the job's progress
STARTED = "ratings.started"   # app_state: an apply job has run, so ratings are kept up to date
LAST = "ratings.last"         # app_state: the last automatic update ({at, changed, why} or {at, error})
QUIET_SECONDS = 20            # after a rating changes in the app, wait this long for more before updating
UNFINISHED = ("pending", "running", "paused", "undo_pending", "undoing")

SINGULAR = {"galleries": "gallery", "series": "series", "performers": "performer", "studios": "studio"}
PLURAL = {v: k for k, v in SINGULAR.items()}


@dataclass
class RateRules:
    gallery_weight: float = 3.0
    owner_weight: float = 5.0
    min_pages: int = 3
    min_galleries: int = 2
    favorite_boost: float = 0.1
    o_boost: float = 0.1
    read_boost: float = 0.1
    self_favorite_boost: float = 0.3

    @classmethod
    def defaults(cls, s: Settings | None = None) -> "RateRules":
        s = s or get_settings()
        return cls(**{f.name: getattr(s, "rating_" + f.name) for f in fields(cls)})

    @classmethod
    def from_dict(cls, d: dict | None) -> "RateRules":
        base = cls.defaults()
        for f in fields(cls):
            if d and d.get(f.name) is not None:
                setattr(base, f.name, type(getattr(base, f.name))(d[f.name]))
        return base


def plural(kind: str) -> str:
    return kind if kind in TARGETS else PLURAL[kind]


# ---- what the app wrote -------------------------------------------------------------------------
def owned() -> dict[tuple[str, str], int]:
    return {(r[0], r[1]): r[2] for r in db.conn().execute("SELECT kind, entity_id, rating100 FROM auto_ratings")}


def _own(kind: str, entity_id: str, rating: int, detail: dict) -> None:
    db.conn().execute(
        """INSERT INTO auto_ratings (kind, entity_id, rating100, detail, at) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(kind, entity_id) DO UPDATE SET rating100 = excluded.rating100, detail = excluded.detail,
           at = excluded.at""", (kind, entity_id, rating, json.dumps(detail), time.time()))


def forget(kind: str, entity_id: str) -> None:
    """A rating set by hand: from now on it's yours."""
    db.conn().execute("DELETE FROM auto_ratings WHERE kind = ? AND entity_id = ?", (plural(kind), str(entity_id)))


def about(kind: str, entity_id: str) -> dict | None:
    """How the app worked out an entry's rating, if it set it: {rating100, detail, at}."""
    r = db.conn().execute("SELECT rating100, detail, at FROM auto_ratings WHERE kind = ? AND entity_id = ?",
                          (plural(kind), str(entity_id))).fetchone()
    return {"rating100": r[0], "detail": json.loads(r[1] or "{}"), "at": r[2]} if r else None


def _state(key: str, default=None):
    r = db.conn().execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def _set_state(key: str, value) -> None:
    db.conn().execute("INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (key, json.dumps(value)))


# ---- reading Stash ------------------------------------------------------------------------------
def _images(client: StashClient, flt: dict, fields_: str):
    page = 1
    while True:
        got = client.gql(
            "query($f: ImageFilterType, $p: Int) { findImages(filter: {per_page: %d, page: $p, sort: \"id\", direction: ASC},"
            " image_filter: $f) { images { %s } } }" % (PAGE, fields_), {"f": flt, "p": page})["findImages"]["images"]
        yield from got
        if len(got) < PAGE:
            return
        page += 1


OWNERS = "galleries { id } performers { id } studio { id }"


def _keys(img: dict) -> list[tuple[str, str]]:
    return ([("galleries", g["id"]) for g in img.get("galleries") or []]
            + [("performers", p["id"]) for p in img.get("performers") or []]
            + ([("studios", img["studio"]["id"])] if img.get("studio") else []))


@dataclass
class Data:
    mean: float                                   # the library's average rating (0-100)
    pages: dict[str, list[int]]                   # gallery id -> its rated pages' ratings
    owner_galleries: dict[tuple, set[str]]        # ("performers", id) -> galleries with its rated pages
    owner_loose: dict[tuple, list[int]]           # ...-> ratings of its rated images in no gallery
    favorites: Counter                            # (kind, id) -> favorite pages
    o: Counter                                    # (kind, id) -> O counts of its images
    reads: Counter                                # (kind, id) -> times its galleries were finished
    marked: set = field(default_factory=set)      # (kind, id) of favorite galleries, performers, studios


def gather(client: StashClient, rules: RateRules, say=None) -> Data:
    say = say or (lambda _m: None)
    say("reading rated images")
    pages, owner_g, owner_l, every = defaultdict(list), defaultdict(set), defaultdict(list), []
    for img in _images(client, {"rating100": {"value": 0, "modifier": "GREATER_THAN"}}, "id rating100 " + OWNERS):
        r = img["rating100"]
        every.append(r)
        gals = [g["id"] for g in img.get("galleries") or []]
        for g in gals:
            pages[g].append(r)
        for k in _keys(img):
            if k[0] != "galleries":
                if gals:
                    owner_g[k].update(gals)
                else:
                    owner_l[k].append(r)
    favorites, o, reads = Counter(), Counter(), Counter()
    if rules.favorite_boost:
        say("reading favorite pages")
        fav = library.favorite_tag_id(client)
        if fav:
            for img in _images(client, {"tags": {"value": [fav], "modifier": "INCLUDES"}}, "id " + OWNERS):
                favorites.update(_keys(img))
    if rules.o_boost:
        say("reading O counts")
        for img in _images(client, {"o_counter": {"value": 0, "modifier": "GREATER_THAN"}}, "id o_counter " + OWNERS):
            for k in _keys(img):
                o[k] += img.get("o_counter") or 0
    if rules.read_boost:
        finished = {r[0]: r[1] for r in db.conn().execute(
            "SELECT gallery_id, reads FROM reading_progress WHERE reads > 0")}
        ids = list(finished)
        for i in range(0, len(ids), 200):
            for g in client.gql("query($ids: [ID!]) { findGalleries(ids: $ids, filter: {per_page: -1}) "
                                "{ galleries { id performers { id } studio { id } } } }",
                                {"ids": ids[i:i + 200]})["findGalleries"]["galleries"]:
                n = finished[g["id"]]
                reads[("galleries", g["id"])] += n
                for p in g.get("performers") or []:
                    reads[("performers", p["id"])] += n
                if g.get("studio"):
                    reads[("studios", g["studio"]["id"])] += n
    # A series: one vote per part with rated pages, and its parts' boosts added up.
    from . import lists
    for gid, (sid, _part) in lists.series_ids().items():
        key = ("series", str(sid))
        if gid in pages:
            owner_g.setdefault(key, set()).add(gid)
        for counter in (favorites, o, reads):
            if counter.get(("galleries", gid)):
                counter[key] += counter[("galleries", gid)]
    marked = set()
    if rules.self_favorite_boost:
        marked |= {("series", str(r[0])) for r in db.conn().execute("SELECT id FROM lists WHERE kind = 'series' AND favorite = 1")}
        say("reading favorites")
        fav = library.favorite_tag_id(client)
        if fav:
            got = client.gql("query($t: [ID!]) { findGalleries(filter: {per_page: -1}, gallery_filter: {tags: {value: $t, "
                             "modifier: INCLUDES}}) { galleries { id } } }", {"t": [fav]})["findGalleries"]["galleries"]
            marked |= {("galleries", g["id"]) for g in got}
        got = client.gql("{ findPerformers(filter: {per_page: -1}, performer_filter: {filter_favorites: true}) "
                         "{ performers { id } } findStudios(filter: {per_page: -1}, studio_filter: {favorite: true}) "
                         "{ studios { id } } }")
        marked |= {("performers", p["id"]) for p in got["findPerformers"]["performers"]}
        marked |= {("studios", s["id"]) for s in got["findStudios"]["studios"]}
    return Data(sum(every) / len(every) if every else 0.0, dict(pages), dict(owner_g), dict(owner_l), favorites, o, reads, marked)


def current(client: StashClient, kind: str) -> dict[str, int]:
    """Every rated gallery (series, performer, studio) and its rating."""
    if kind == "series":
        return {str(r[0]): r[1] for r in db.conn().execute(
            "SELECT id, rating100 FROM lists WHERE kind = 'series' AND rating100 IS NOT NULL")}
    op, flt = {"galleries": ("findGalleries", "GalleryFilterType"), "performers": ("findPerformers", "PerformerFilterType"),
               "studios": ("findStudios", "StudioFilterType")}[kind]
    key = {"galleries": "gallery_filter", "performers": "performer_filter", "studios": "studio_filter"}[kind]
    got = client.gql(f"query($f: {flt}) {{ {op}(filter: {{per_page: -1}}, {key}: $f) {{ {kind} {{ id rating100 }} }} }}",
                     {"f": {"rating100": {"value": 0, "modifier": "GREATER_THAN"}}})[op][kind]
    return {x["id"]: x["rating100"] for x in got}


def names(client: StashClient, kind: str, ids: list[str]) -> dict[str, tuple[str, str | None]]:
    """id -> (name, cover image id: galleries and series only)."""
    out = {}
    if kind == "series":
        from . import lists
        found = {i: lists.get(int(i)) for i in ids}
        cover_of = {}
        for i, s in found.items():
            if s:
                members = lists.item_ids(s["id"])
                cover_of[i] = s["cover_id"] if s["cover_id"] in members else (members[0] if members else None)
        cards = {c["id"]: c for c in library.cards_of(client, [g for g in cover_of.values() if g])}
        return {i: (s["name"], (cards.get(cover_of.get(i) or "") or {}).get("cover_id")) for i, s in found.items() if s}
    for i in range(0, len(ids), 500):
        if kind == "galleries":
            got = client.gql("query($ids: [ID!]) { findGalleries(ids: $ids, filter: {per_page: -1}) "
                             "{ galleries { id title files { path } folder { path } cover { id } } } }", {"ids": ids[i:i + 500]})
            out.update((g["id"], (library.display_name(g)["name"], (g.get("cover") or {}).get("id")))
                       for g in got["findGalleries"]["galleries"])
        elif kind == "performers":
            got = client.gql("query($ids: [ID!]) { findPerformers(ids: $ids, filter: {per_page: -1}) "
                             "{ performers { id name disambiguation } } }", {"ids": ids[i:i + 500]})
            out.update((p["id"], (perf_label(p), None)) for p in got["findPerformers"]["performers"])
        else:
            got = client.gql("query($ids: [ID!]) { findStudios(ids: $ids, filter: {per_page: -1}) "
                             "{ studios { id name } } }", {"ids": ids[i:i + 500]})
            out.update((s["id"], (s["name"], None)) for s in got["findStudios"]["studios"])
    return out


def write(client: StashClient, kind: str, entity_id: str, rating: int | None) -> None:
    if kind == "series":  # (kept in the app)
        db.conn().execute("UPDATE lists SET rating100 = ? WHERE id = ? AND kind = 'series'", (rating, int(entity_id)))
        return
    op, itype = {"galleries": ("galleryUpdate", "GalleryUpdateInput"), "performers": ("performerUpdate", "PerformerUpdateInput"),
                 "studios": ("studioUpdate", "StudioUpdateInput")}[kind]
    client.gql(f"mutation($i: {itype}!) {{ {op}(input: $i) {{ id }} }}", {"i": {"id": entity_id, "rating100": rating}})


# ---- the ratings --------------------------------------------------------------------------------
def _boosts(key: tuple, data: Data, rules: RateRules) -> dict:
    """Each boost in rating points (0-10), with what it came from."""
    out = {}
    for name, count, weight in (("favorites", data.favorites[key], rules.favorite_boost),
                                ("o", data.o[key], rules.o_boost), ("reading", data.reads[key], rules.read_boost)):
        if count and weight:
            out[name] = {"count": count, "points": round(weight * math.log(1 + count), 2)}
    if key in data.marked and rules.self_favorite_boost:
        out["favorite"] = {"count": 1, "points": round(rules.self_favorite_boost, 2)}  # flat
    return out


def compute(data: Data, rules: RateRules, kinds=TARGETS) -> dict[tuple[str, str], dict]:
    """(kind, id) -> {rating (0-100), votes, average (0-10, before boosts), boosts}, for every entry
    with enough ratings."""
    out, mean = {}, data.mean
    base = {g: (rules.gallery_weight * mean + sum(r)) / (rules.gallery_weight + len(r)) for g, r in data.pages.items()}
    plain = {g: sum(r) / len(r) for g, r in data.pages.items()}

    def done(key, votes, avg, unit):
        boosts = _boosts(key, data, rules)
        rating = avg + 10 * sum(b["points"] for b in boosts.values())
        out[key] = {"rating": max(1, min(100, round(rating))), "votes": votes, "unit": unit,
                    "average": round(avg / 10, 2), "mean": round(mean / 10, 2), "boosts": boosts}

    if "galleries" in kinds:
        for g, r in data.pages.items():
            if len(r) >= rules.min_pages:
                done(("galleries", g), len(r), base[g], "rated pages")
    for key in set(data.owner_galleries) | set(data.owner_loose):
        if key[0] not in kinds:
            continue
        votes = [plain[g] for g in data.owner_galleries.get(key, ())] + data.owner_loose.get(key, [])
        if len(votes) >= rules.min_galleries:
            avg = (rules.owner_weight * mean + sum(votes)) / (rules.owner_weight + len(votes))
            loose = len(data.owner_loose.get(key, []))
            done(key, len(votes), avg, "rated galleries" if not loose else "rated galleries and loose images")
    return out


def plan(computed: dict, now: dict[str, dict[str, int]], mine: dict, replace: bool) -> list[dict]:
    """What to do with each computed entry: status applied (write it) or skipped, with the reason."""
    out = []
    for (kind, eid), c in sorted(computed.items(), key=lambda kv: (TARGETS.index(kv[0][0]), int(kv[0][1]))):
        old, new, was = now.get(kind, {}).get(eid), c["rating"], mine.get((kind, eid))
        p = {"kind": kind, "id": eid, "old": old, "new": new, "mine_before": was, **c}
        if old == new:
            p["status"], p["reason"] = "skipped", "same"
            p["claim"] = replace and was != new  # (the rating's the same: it's the app's now)
        elif old is None or old == was or replace:
            p["status"] = "applied"
        else:
            p["status"], p["reason"] = "skipped", "yours"
        out.append(p)
    return out


def _detail(p: dict) -> dict:
    return {k: p[k] for k in ("votes", "unit", "average", "mean", "boosts")}


def _reasons(p: dict) -> list[str]:
    if p.get("reason") == "yours":
        return [f"Rated by you: {p['old'] / 10:.1f} (worked out: {p['new'] / 10:.1f})"]
    if p.get("reason") == "same":
        return [f"Already {p['new'] / 10:.1f}"]
    return []


# ---- jobs ---------------------------------------------------------------------------------------
def create_job(mode: str, kinds: list[str], replace: bool) -> int:
    from . import batch
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}")
    kinds = [k for k in TARGETS if k in kinds]
    if not kinds:
        raise ValueError("Pick galleries, series, performers or studios to rate")
    now = time.time()
    cur = db.conn().execute(
        """INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json, max_images,
           total_estimate) VALUES (?, ?, ?, 'pending', ?, '', ?, ?, NULL, NULL)""",
        (KIND, now, now, mode, json.dumps({"kinds": kinds, "replace": bool(replace)}),
         json.dumps({"rules": asdict(RateRules.defaults())})))
    batch.runner.wake()
    return cur.lastrowid


def work_out(client: StashClient, rules: RateRules, kinds, replace: bool, say=None) -> tuple[Data, list[dict]]:
    data = gather(client, rules, say)
    (say or (lambda _m: None))("reading current ratings")
    now = {k: current(client, k) for k in kinds}
    return data, plan(compute(data, rules, kinds), now, owned(), replace)


def run(runner, job_id: int) -> None:
    from . import batch
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    filt = json.loads(row["filter_json"])
    rules = RateRules.from_dict(json.loads(row["rules_json"])["rules"])
    dry = row["mode"] == "dry_run"
    stats = json.loads(row["stats_json"] or "{}")
    counts = {k: row[k] for k in ("processed", "applied", "skipped", "failed")}
    run_seconds, last = row["run_seconds"], time.time()
    client = StashClient(get_settings())
    runner._begin(job_id, counts["processed"])
    batch._update(job_id, status="running", error=None)
    runner._say(f"Started: job #{job_id} (rating {', '.join(filt['kinds'])}{', dry run' if dry else ''})")
    try:
        try:
            data, plans = work_out(client, rules, filt["kinds"], filt.get("replace", False), runner._set_phase)
        except StashError as e:
            batch._update(job_id, status="paused", error=f"Couldn't read Stash: {e}. Resume to carry on.")
            runner._say(f"Paused: couldn't read Stash: {e}")
            return
        stats["mean"] = round(data.mean / 10, 2)
        # Entries already done are kept; failed ones are tried again (resuming, or Retry failed).
        items = dict(db.conn().execute("SELECT image_id, status FROM job_items WHERE job_id = ?", (job_id,)).fetchall())
        again = [i for i, st in items.items() if st == "failed"]
        done = set(items) - set(again)
        counts["processed"] -= len(again)
        counts["failed"] -= len(again)
        todo = [p for p in plans if f"{p['kind']}:{p['id']}" not in done]
        batch._update(job_id, total_estimate=len(plans) if not done else counts["processed"] + len(todo))
        runner._say(f"Average rating {data.mean / 10:.2f}; {len(plans)} entries have enough ratings")
        runner._set_phase("reading names")
        label = {}
        for k in TARGETS:
            ids = [p["id"] for p in todo if p["kind"] == k]
            if ids:
                label.update({(k, i): n for i, n in names(client, k, ids).items()})
        by = stats.setdefault("by_kind", {})
        for i in range(0, len(todo), CHUNK):
            with runner._lock:
                req = runner._request
            if req:
                batch._update(job_id, status="paused" if req == "pause" else "cancelled", retry_failed=0)
                runner._say("Paused" if req == "pause" else "Cancelled")
                return
            chunk = todo[i:i + CHUNK]
            runner._set_phase(f"{'checking' if dry else 'writing'} ratings ({counts['processed'] + len(chunk)}/{len(plans)})")
            for p in chunk:
                p["name"], p["cover"] = label.get((p["kind"], p["id"]), (f"#{p['id']}", None))
                if p["status"] == "applied" and not dry:
                    try:
                        write(client, p["kind"], p["id"], p["new"])
                    except StashError as e:
                        p["status"], p["error"] = "failed", str(e)
                        continue
                    _own(p["kind"], p["id"], p["new"], _detail(p))
                elif p.get("claim") and not dry:
                    _own(p["kind"], p["id"], p["new"], _detail(p))
            c = db.conn()
            c.execute("BEGIN")
            try:
                c.executemany(
                    """INSERT OR REPLACE INTO job_items (job_id, image_id, status, reasons, plan, error, processed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [(job_id, f"{p['kind']}:{p['id']}", p["status"], json.dumps(_reasons(p)), db.dump_plan(p),
                      p.get("error"), time.time()) for p in chunk])
                for p in chunk:
                    counts["processed"] += 1
                    counts[p["status"]] += 1
                    k = by.setdefault(p["kind"], {"applied": 0, "yours": 0, "same": 0, "up": 0, "down": 0, "new": 0})
                    if p["status"] == "applied":
                        k["applied"] += 1
                        k["new" if p["old"] is None else "up" if p["new"] > p["old"] else "down"] += 1
                    elif p.get("reason") in ("yours", "same"):
                        k[p["reason"]] += 1
                now = time.time()
                run_seconds += now - last
                last = now
                c.execute("""UPDATE jobs SET processed = ?, applied = ?, skipped = ?, failed = ?, run_seconds = ?,
                             stats_json = ?, updated = ? WHERE id = ?""",
                          (counts["processed"], counts["applied"], counts["skipped"], counts["failed"], run_seconds,
                           json.dumps(stats), now, job_id))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            with runner._lock:
                runner._window.append((time.time(), counts["processed"]))
        stats["finished"] = True
        batch._update(job_id, status="done", stats_json=json.dumps(stats), retry_failed=0)
        if not dry:
            _set_state(STARTED, time.time())
        runner._say(f"Finished: {counts['applied']} {'would get' if dry else 'got'} a new rating, "
                    f"{counts['skipped']} left as they are" + (f", {counts['failed']} failed" if counts["failed"] else ""))
    finally:
        client.close()


def undo(runner, job_id: int) -> None:
    """Put back each rating the job changed, unless it has been changed again since."""
    from . import batch
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    stats = json.loads(row["stats_json"] or "{}")
    runner._begin(job_id, 0)
    batch._update(job_id, status="undoing", error=None)
    runner._say(f"Undoing job #{job_id}")
    client = StashClient(get_settings())
    try:
        rows = db.conn().execute("SELECT image_id, plan FROM job_items WHERE job_id = ? AND status = 'applied'",
                                 (job_id,)).fetchall()
        plans = [db.load_plan(r["plan"]) for r in rows]
        now = {k: current(client, k) for k in {p["kind"] for p in plans}}
        put, kept = 0, 0
        for n, p in enumerate(plans, 1):
            if now[p["kind"]].get(p["id"]) == p["new"]:
                write(client, p["kind"], p["id"], p["old"])
                if p.get("mine_before") is None:
                    forget(p["kind"], p["id"])
                else:
                    _own(p["kind"], p["id"], p["mine_before"], {})
                put += 1
            else:
                kept += 1
            db.conn().execute("UPDATE job_items SET status = 'undone' WHERE job_id = ? AND image_id = ?",
                              (job_id, f"{p['kind']}:{p['id']}"))
            if n % 25 == 0:
                runner._set_phase(f"putting ratings back ({n}/{len(plans)})")
        runner._say(f"Put back {put} ratings" + (f"; {kept} changed since were left as they are" if kept else ""))
        stats["undo"] = {"put_back": put, "kept": kept, "at": time.time()}
        batch._update(job_id, status="undone", stats_json=json.dumps(stats))
    except Exception as e:  # noqa: BLE001 - give the job back as it was, with the reason
        batch._update(job_id, status=stats.get("undo_return_status", "done"), error=f"Undo failed: {type(e).__name__}: {e}")
        runner._say(f"Undo failed: {e}")
    finally:
        client.close()


# ---- keeping them up to date --------------------------------------------------------------------
def active(s: Settings | None = None) -> bool:
    return bool((s or get_settings()).rating_keep_updated and _state(STARTED))


def busy() -> bool:
    return db.conn().execute(f"SELECT 1 FROM jobs WHERE kind = ? AND status IN ({','.join('?' * len(UNFINISHED))})",
                             (KIND, *UNFINISHED)).fetchone() is not None


def update(why: str, client_factory=StashClient) -> dict | None:
    """Write the ratings the rules give, where allowed (never over yours). None: not now."""
    if not active() or busy():
        return None
    client = client_factory(get_settings())
    try:
        _, plans = work_out(client, RateRules.defaults(), TARGETS, False)
        changed = 0
        for p in plans:
            if p["status"] == "applied":
                write(client, p["kind"], p["id"], p["new"])
                _own(p["kind"], p["id"], p["new"], _detail(p))
                changed += 1
        result = {"at": time.time(), "changed": changed, "why": why}
    except StashError as e:
        result = {"at": time.time(), "error": str(e), "why": why}
    finally:
        client.close()
    _set_state(LAST, result)
    if changed := result.get("changed"):
        log.info("Ratings kept up to date (%s): %d changed", why, changed)
    return result


class Keeper:
    """Updates ratings a little after one changes in the app (touch), and every rating_check_every
    minutes for ratings made in Stash."""

    def __init__(self):
        self._wake = threading.Event()
        self._due: float | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="ratings", daemon=True).start()

    def touch(self) -> None:
        self._due = time.time() + QUIET_SECONDS

    def _loop(self) -> None:
        while True:
            self._wake.wait(10)
            self._wake.clear()
            try:
                now, s = time.time(), get_settings()
                last = (_state(LAST) or {}).get("at") or 0
                if self._due and now >= self._due:
                    self._due = None
                    update("ratings changed in the app")
                elif s.rating_check_every and now - last >= s.rating_check_every * 60 and active(s):
                    update("regular check")
            except Exception:  # noqa: BLE001 - never let it die
                log.exception("Keeping ratings up to date failed")


keeper = Keeper()


def status() -> dict:
    return {"started": _state(STARTED), "active": active(), "last": _state(LAST), "busy": busy()}
