"""Copying image tags (and performers) up to galleries.

A tag goes on a gallery when it's on at least `tag_pct` % of the gallery's tagged images (an image
with any tag besides the marker tag), and only once at least `tagged_pct` % of its images, and
`min_tagged` of them, are tagged: a gallery with 3 of 200 images tagged would get tags from too
small a sample. Performers follow the same rule. Never copied: the marker tag, the Library's
Favorite tag (which marks favorite galleries) and the tags listed in Settings (gallery_never_copy).
Only ever adds; a job records what it added to each gallery, so it can be undone.

Jobs share the batch jobs' table, list, runner and controls (app/batch.py), with kind 'galleries':
their job_items hold gallery ids.
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields

from . import db, library, pending
from .config import Settings, get_settings
from .matching import perf_label
from .stash import StashClient, StashError

KIND = "galleries"
MODES = ("dry_run", "apply")
SCOPES = ("tagged", "job")  # galleries holding tagged images | the galleries of one image job's images
PAGE_SIZE = 50
WORKERS = 8          # galleries read (and written) at once
MAX_PAGE_FAILURES = 2  # pages in a row where every gallery failed before the job pauses

GALLERY_Q = """query($id: ID!, $g: [ID!]) {
  findGallery(id: $id) { id title image_count files { path } folder { path } cover { id }
    tags { id name } performers { id name disambiguation } }
  findImages(filter: {per_page: -1}, image_filter: {galleries: {value: $g, modifier: INCLUDES}}) {
    images { tags { id name } performers { id name disambiguation } } } }"""
UPDATE_Q = "mutation($i: BulkGalleryUpdateInput!) { bulkGalleryUpdate(input: $i) { id } }"
LIST_Q = """query($f: FindFilterType, $g: GalleryFilterType) {
  findGalleries(filter: $f, gallery_filter: $g) { count galleries { id } } }"""


@dataclass
class GalleryRules:
    tag_pct: int = 50       # copy a tag on at least this % of a gallery's tagged images
    tagged_pct: int = 50    # only galleries with at least this % of their images tagged...
    min_tagged: int = 5     # ...and at least this many
    performers: bool = True  # performers too, by the same rule

    @classmethod
    def defaults(cls, s: Settings | None = None) -> "GalleryRules":
        s = s or get_settings()
        return cls(s.gallery_tag_pct, s.gallery_tagged_pct, s.gallery_min_tagged, True)

    @classmethod
    def from_dict(cls, data: dict, base: "GalleryRules | None" = None) -> "GalleryRules":
        r = base or cls.defaults()
        for f in fields(cls):
            if f.name not in data or data[f.name] in (None, ""):
                continue
            if f.name == "performers":
                r.performers = bool(data[f.name])
                continue
            try:
                v = int(float(data[f.name]))
            except (TypeError, ValueError):
                raise ValueError(f"{f.name} must be a whole number")
            setattr(r, f.name, v)
        if not (1 <= r.tag_pct <= 100 and 1 <= r.tagged_pct <= 100 and r.min_tagged >= 1):
            raise ValueError("The percentages must be 1 to 100, and the number of tagged images at least 1")
        return r


def key(name: str) -> str:
    """Names compare without case, with underscores as spaces (long_hair = Long Hair)."""
    return " ".join(name.replace("_", " ").casefold().split())


def never_keys(s: Settings) -> set[str]:
    return {key(n) for n in s.gallery_never_copy}


def plan(g: dict, images: list[dict], rules: GalleryRules, marker: str, never: set[str]) -> dict:
    """What the rule adds to one gallery, from its images (each with tags and performers)."""
    skip = {key(marker)} if marker else set()
    tagged = [i for i in images if any(key(t["name"]) not in skip for t in i.get("tags") or [])]
    n = len(tagged)
    need = max(rules.min_tagged, math.ceil(len(images) * rules.tagged_pct / 100))
    out = {"images": len(images), "tagged": n, "needed": need, "tags": [], "performers": [],
           "already": [], "left_out": [], "added": 0}
    if n < need:
        out["few"] = True
        return out

    def passing(lists) -> list[tuple[dict, int]]:
        counts, items = Counter(), {}
        for its in lists:
            for it in {x["id"]: x for x in its}.values():  # each image counts once
                counts[it["id"]] += 1
                items[it["id"]] = it
        hits = [(items[i], k) for i, k in counts.items() if k * 100 >= rules.tag_pct * n]
        return sorted(hits, key=lambda h: (-h[1], h[0]["name"].casefold()))

    on_tags = {t["id"] for t in g.get("tags") or []}
    out_of = skip | {key(library.FAVORITE_TAG)}
    for t, k in passing(i.get("tags") or [] for i in tagged):
        item = {"id": t["id"], "name": t["name"], "share": round(k / n, 3)}
        if key(t["name"]) in out_of:
            continue
        if t["id"] in on_tags:
            out["already"].append(item)
        elif key(t["name"]) in never:
            out["left_out"].append(item)
        else:
            out["tags"].append(item)
    if rules.performers:
        on_perfs = {p["id"] for p in g.get("performers") or []}
        for p, k in passing(i.get("performers") or [] for i in tagged):
            item = {"id": p["id"], "name": perf_label(p), "share": round(k / n, 3), "performer": True}
            (out["already"] if p["id"] in on_perfs else out["performers"]).append(item)
    out["added"] = len(out["tags"]) + len(out["performers"])
    return out


def read_gallery(client: StashClient, gallery_id: str) -> tuple[dict | None, list[dict]]:
    data = client.gql(GALLERY_Q, {"id": gallery_id, "g": [gallery_id]})
    return data["findGallery"], data["findImages"]["images"]


def preview(client: StashClient, gallery_id: str) -> dict | None:
    """The rule's answer for one gallery with the default settings (its page shows it)."""
    g, images = read_gallery(client, gallery_id)
    if g is None:
        return None
    s = get_settings()
    rules = GalleryRules.defaults(s)
    p = plan(g, images, rules, s.marker_tag, never_keys(s))
    pending.record_tags([(gallery_id, p["added"])])
    return {**p, "rules": asdict(rules)}


def change(client: StashClient, gallery_id: str, tag_ids: list[str], performer_ids: list[str], add: bool) -> None:
    """Add (or take off) tags and performers on one gallery; nothing else on it changes."""
    mode = "ADD" if add else "REMOVE"
    inp: dict = {"ids": [gallery_id]}
    if tag_ids:
        inp["tag_ids"] = {"ids": tag_ids, "mode": mode}
    if performer_ids:
        inp["performer_ids"] = {"ids": performer_ids, "mode": mode}
    if len(inp) > 1:
        client.gql(UPDATE_Q, {"i": inp})


# ---- which galleries ----------------------------------------------------------------------------
def _stash_filter(filt: dict, after: int = 0) -> dict:
    f = library._gallery_filter({"studio": filt.get("studio"), "performer": filt.get("performer")})
    f["images_filter"] = {"tag_count": {"value": 0, "modifier": "GREATER_THAN"}}
    if after:
        f["id"] = {"value": after, "modifier": "GREATER_THAN"}
    return f


def _find(filt: dict, per_page: int) -> dict:
    f = {"per_page": per_page, "sort": "id", "direction": "ASC"}
    if filt.get("q"):
        f["q"] = filt["q"]
    return f


def count_tagged(client: StashClient, filt: dict) -> int:
    return client.gql(LIST_Q, {"f": _find(filt, 1), "g": _stash_filter(filt)})["findGalleries"]["count"]


def _source_images(source_job: int) -> list[str]:
    return [r[0] for r in db.conn().execute(
        "SELECT image_id FROM job_items WHERE job_id = ? AND status = 'applied' ORDER BY CAST(image_id AS INTEGER)",
        (source_job,))]


def _source_job(source_job) -> dict:
    from . import batch
    job = batch.job_row(int(source_job)) if str(source_job or "").isdigit() else None
    if not job or job.get("kind", "images") != "images":
        raise ValueError("Pick an image job")
    if job["mode"] == "dry_run" or job["status"] == "undone":
        raise ValueError(f"Job #{job['id']} wrote no tags to Stash")
    return job


def galleries_of_images(client: StashClient, image_ids: list[str]) -> list[str]:
    found: set[str] = set()
    for i in range(0, len(image_ids), 500):
        for img in client.get_images(image_ids[i:i + 500], fields="id galleries { id }"):
            found.update(g["id"] for g in img.get("galleries") or [])
    return sorted(found, key=int)


# ---- jobs ---------------------------------------------------------------------------------------
def create_job(mode: str, scope: str, filt: dict, rules: dict, max_galleries: int | None) -> int:
    from . import batch
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}")
    if scope not in SCOPES:
        raise ValueError(f"Unknown galleries choice {scope!r}")
    s = get_settings()
    r = GalleryRules.from_dict(rules, GalleryRules.defaults(s))
    if scope == "job":
        source = _source_job(filt.get("job"))
        f = {"scope": "job", "job": source["id"]}
        total = None  # known once the job has looked up the images' galleries
    else:
        f = {"scope": "tagged", **{k: str(filt[k]).strip() for k in ("q", "studio", "performer") if filt.get(k)}}
        for k in ("studio_name", "performer_name"):
            if filt.get(k):
                f[k] = str(filt[k])
        client = StashClient(s)
        try:
            total = count_tagged(client, f)
        finally:
            client.close()
    now = time.time()
    frozen = {"rules": asdict(r), "settings": {"marker_tag": s.marker_tag, "never": list(s.gallery_never_copy)}}
    cur = db.conn().execute(
        """INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json, max_images,
           total_estimate) VALUES (?, ?, ?, 'pending', ?, '', ?, ?, ?, ?)""",
        (KIND, now, now, mode, json.dumps(f), json.dumps(frozen), max_galleries or None, total))
    batch.runner.wake()
    return cur.lastrowid


class _Paused(Exception):
    pass


def run(runner, job_id: int) -> None:
    """Run a gallery job (called by the batch runner's thread): page through the galleries in id
    order, work out each one's additions and, unless it's a dry run, write them."""
    from . import batch
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    filt = json.loads(row["filter_json"])
    frozen = json.loads(row["rules_json"])
    rules = GalleryRules.from_dict(frozen["rules"], GalleryRules())
    marker, never = frozen["settings"]["marker_tag"], {key(n) for n in frozen["settings"]["never"]}
    dry = row["mode"] == "dry_run"
    retry = bool(row["retry_failed"])
    stats = json.loads(row["stats_json"] or "{}")
    top, top_perf = Counter(stats.get("top", {})), Counter(stats.get("top_performers", {}))
    counts = {k: row[k] for k in ("processed", "applied", "skipped", "failed")}
    cursor, run_seconds = row["cursor_last_id"], row["run_seconds"]
    client = StashClient(get_settings())
    runner._begin(job_id, counts["processed"])
    batch._update(job_id, status="running", error=None)
    runner._say(("Retrying failed galleries" if retry else "Started")
                + f": job #{job_id} (copy image tags to galleries{', dry run' if dry else ''})")
    last = time.time()

    def stopped() -> str | None:
        with runner._lock:
            return runner._request

    def one(gallery_id: str) -> dict:
        try:
            g, images = read_gallery(client, gallery_id)
            if g is None:
                return {"id": gallery_id, "status": "skipped", "error": "No longer in Stash", "plan": None}
            p = plan(g, images, rules, marker, never)
            p["name"], p["cover"] = library.display_name(g)["name"], (g.get("cover") or {}).get("id")
            res = {"id": gallery_id, "status": "applied" if p["added"] else "skipped", "plan": p}
            if p["added"] and not dry:
                tags, perfs = [t["id"] for t in p["tags"]], [x["id"] for x in p["performers"]]
                change(client, gallery_id, tags, perfs, add=True)
                res["added_tags"], res["added_performers"] = tags, perfs
            return res
        except StashError as e:
            return {"id": gallery_id, "status": "failed", "error": str(e), "plan": None}

    def commit(results: list[dict], page_last: int | None) -> None:
        nonlocal cursor, run_seconds, last
        c = db.conn()
        prev = {}
        if retry:
            prev = {r[0]: r[1] for r in c.execute(
                f"SELECT image_id, status FROM job_items WHERE job_id = ? AND image_id IN ({','.join('?' * len(results))})",
                (job_id, *[r["id"] for r in results]))}
        c.execute("BEGIN")
        try:
            # What each gallery still lacks: a dry run's additions, nothing once written.
            pending.record_tags([(r["id"], None if r.get("error") == "No longer in Stash" else
                                  0 if r.get("added_tags") or r.get("added_performers") else r["plan"]["added"])
                                 for r in results if r["status"] != "failed"])
            c.executemany(
                """INSERT OR REPLACE INTO job_items (job_id, image_id, status, reasons, plan, added_tag_ids,
                   added_performer_ids, error, processed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(job_id, r["id"], r["status"], json.dumps(reasons(r["plan"])), json.dumps(r["plan"]) if r["plan"] else None,
                  json.dumps(r["added_tags"]) if r.get("added_tags") else None,
                  json.dumps(r["added_performers"]) if r.get("added_performers") else None,
                  r.get("error"), time.time()) for r in results])
            for r in results:
                if r["id"] in prev:
                    counts[prev[r["id"]]] -= 1
                else:
                    counts["processed"] += 1
                counts[r["status"]] += 1
                p = r["plan"] or {}
                if r["status"] == "applied":
                    top.update(t["name"] for t in p["tags"])
                    top_perf.update(x["name"] for x in p["performers"])
                if p.get("few"):
                    stats["few"] = stats.get("few", 0) + 1
            if page_last is not None:
                cursor = page_last
            now = time.time()
            run_seconds += now - last
            last = now
            stats.update(top=dict(top.most_common(40)), top_performers=dict(top_perf.most_common(40)))
            c.execute(
                """UPDATE jobs SET cursor_last_id = ?, processed = ?, applied = ?, skipped = ?, failed = ?,
                   run_seconds = ?, stats_json = ?, updated = ? WHERE id = ?""",
                (cursor, counts["processed"], counts["applied"], counts["skipped"], counts["failed"],
                 run_seconds, json.dumps(stats), now, job_id))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        with runner._lock:
            runner._window.append((time.time(), counts["processed"]))
        tally = Counter(r["status"] for r in results)
        runner._say(f"{len(results)} galleries {'retried' if retry else 'to #' + results[-1]['id']}: "
                    + ", ".join(f"{tally[k]} {w}" for k, w in (
                        ("applied", "would get tags" if dry else "got tags"), ("skipped", "with nothing to add"),
                        ("failed", "failed")) if tally[k]))

    # The galleries to do, a page at a time.
    targets: list[str] | None = None
    if retry:
        targets = [r[0] for r in db.conn().execute(
            "SELECT image_id FROM job_items WHERE job_id = ? AND status = 'failed' ORDER BY CAST(image_id AS INTEGER)",
            (job_id,))]
    elif filt["scope"] == "job":
        runner._set_phase("finding the images' galleries")
        every = galleries_of_images(client, _source_images(filt["job"]))
        batch._update(job_id, total_estimate=len(every))
        targets = [x for x in every if int(x) > cursor]
        runner._say(f"Job #{filt['job']}'s images are in {len(every)} galleries")
    limit = None if retry or not row["max_images"] else row["max_images"]

    def next_page() -> list[str]:
        room = PAGE_SIZE if limit is None else min(PAGE_SIZE, limit - counts["processed"])
        if room <= 0:
            return []
        if targets is not None:
            page, targets[:] = targets[:room], targets[room:]
            return page
        data = client.gql(LIST_Q, {"f": _find(filt, room), "g": _stash_filter(filt, cursor)})
        return [g["id"] for g in data["findGalleries"]["galleries"]]

    failing = 0
    try:
        with ThreadPoolExecutor(WORKERS, thread_name_prefix="gallery-tags") as pool:
            while True:
                req = stopped()
                if req:
                    batch._update(job_id, status="paused" if req == "pause" else "cancelled",
                                  **({"retry_failed": 0} if retry and req == "cancel" else {}))
                    runner._say("Paused" if req == "pause" else "Cancelled")
                    return
                runner._set_phase("listing galleries")
                try:
                    ids = next_page()
                except StashError as e:
                    raise _Paused(f"Couldn't list galleries in Stash: {e}. Resume to carry on.")
                if not ids:
                    break
                runner._set_phase(f"reading {len(ids)} galleries" + ("" if dry else " and adding tags"))
                results = list(pool.map(one, ids))
                commit(results, None if retry else max(int(x) for x in ids))
                failing = failing + 1 if all(r["status"] == "failed" for r in results) else 0
                if failing >= MAX_PAGE_FAILURES:
                    raise _Paused(f"Every gallery failed on {failing} pages in a row (last error: "
                                  f"{results[-1]['error']}). Once Stash is working again, use Retry failed, then Resume.")
        if retry:
            batch._update(job_id, status="done" if stats.get("finished") else "paused", retry_failed=0)
            runner._say(f"Retry finished; {counts['failed']} still failed")
        else:
            stats["finished"] = True
            batch._update(job_id, status="done", stats_json=json.dumps(stats))
            runner._say(f"Finished: {counts['processed']} galleries, {counts['applied']} "
                        f"{'would get' if dry else 'got'} tags")
    except _Paused as e:
        batch._update(job_id, status="paused", error=str(e))
        runner._say(f"Paused: {e}")
    finally:
        client.close()


def reasons(p: dict | None) -> list[str]:
    if p and p.get("few"):
        return [f"Too few tagged images: {p['tagged']} of {p['images']} (needs {p['needed']})"]
    return []


def undo(runner, job_id: int) -> None:
    """Take off exactly what the job added, gallery by gallery (tags you added since are kept)."""
    from . import batch
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    stats = json.loads(row["stats_json"] or "{}")
    runner._begin(job_id, 0)
    batch._update(job_id, status="undoing", error=None)
    runner._say(f"Undoing job #{job_id}")
    client = StashClient(get_settings())
    try:
        rows = db.conn().execute(
            """SELECT image_id, added_tag_ids, added_performer_ids FROM job_items
               WHERE job_id = ? AND (added_tag_ids IS NOT NULL OR added_performer_ids IS NOT NULL)
               AND status != 'undone'""", (job_id,)).fetchall()
        done, lock = 0, threading.Lock()

        def remove(r) -> None:
            nonlocal done
            try:
                change(client, r["image_id"], json.loads(r["added_tag_ids"] or "[]"),
                       json.loads(r["added_performer_ids"] or "[]"), add=False)
            except StashError as e:
                if "not found" not in str(e).lower():  # a gallery deleted from Stash: nothing to take off
                    raise
            db.conn().execute("UPDATE job_items SET status = 'undone' WHERE job_id = ? AND image_id = ?",
                              (job_id, r["image_id"]))
            # Taken off again, so waiting again (until the next check says otherwise).
            pending.record_tags([(r["image_id"], len(json.loads(r["added_tag_ids"] or "[]"))
                                  + len(json.loads(r["added_performer_ids"] or "[]")))])
            with lock:
                done += 1
                runner._set_phase(f"removing tags ({done}/{len(rows)} galleries)")

        with ThreadPoolExecutor(WORKERS, thread_name_prefix="gallery-undo") as pool:
            list(pool.map(remove, rows))  # re-raises the first failure
        runner._say(f"Removed this job's tags and performers from {done} galleries")
        stats["undo"] = {"images": done, "galleries": done, "deleted": {"tags": [], "performers": []}, "at": time.time()}
        batch._update(job_id, status="undone", stats_json=json.dumps(stats))
    except Exception as e:  # noqa: BLE001 - give the job back as it was, with the reason
        batch._update(job_id, status=stats.get("undo_return_status", "done"), error=f"Undo failed: {type(e).__name__}: {e}")
        runner._say(f"Undo failed: {e}")
    finally:
        client.close()
