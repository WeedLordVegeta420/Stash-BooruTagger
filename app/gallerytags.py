"""Copying image tags (and performers) up to galleries.

A tag goes on a gallery when it's on at least `tag_pct` % of the gallery's tagged images (an image
with any tag besides the marker tag), and only once at least `tagged_pct` % of its images, and
`min_tagged` of them, are tagged: a gallery with 3 of 200 images tagged would get tags from too
small a sample. Performers are copied by jobs of their own, by the same rule with their own
defaults (gallery_performer_*: usually a much lower share); jobs from before 0.10 copied both. Never copied: the marker tag, the Library's
Favorite tag (which marks favorite galleries) and the tags in Settings' two never-copy lists for
galleries and studios: just those tags (gallery_never_copy), or those with their child tags and
theirs in turn, from Stash's tag hierarchy (gallery_never_copy_tree). Performers have their own two
lists (performer_never_copy, performer_never_copy_tree).
It adds; with the remove option (gallery_remove_never) a job also takes off never-copy tags that
earlier copy jobs added (never ones put on another way). A job records what it added and took off
on each gallery, so it can be undone.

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
    performers: bool = False  # copy performers (a performers job)
    tags: bool = True         # copy tags (a tags job; old jobs did both)

    @classmethod
    def defaults(cls, s: Settings | None = None) -> "GalleryRules":
        """Copying tags."""
        s = s or get_settings()
        return cls(s.gallery_tag_pct, s.gallery_tagged_pct, s.gallery_min_tagged, False, True)

    @classmethod
    def performer_defaults(cls, s: Settings | None = None) -> "GalleryRules":
        """Copying performers."""
        s = s or get_settings()
        return cls(s.gallery_performer_pct, s.gallery_performer_tagged_pct, s.gallery_performer_min_tagged, True, False)

    @classmethod
    def from_dict(cls, data: dict, base: "GalleryRules | None" = None) -> "GalleryRules":
        r = base or cls.defaults()
        for f in fields(cls):
            if f.name not in data or data[f.name] in (None, ""):
                continue
            if f.name in ("performers", "tags"):
                setattr(r, f.name, bool(data[f.name]))
                continue
            try:
                v = int(float(data[f.name]))
            except (TypeError, ValueError):
                raise ValueError(f"{f.name} must be a whole number")
            setattr(r, f.name, v)
        if not (1 <= r.tag_pct <= 100 and 1 <= r.tagged_pct <= 100 and r.min_tagged >= 1):
            raise ValueError("The percentages must be 1 to 100, and the number of tagged images at least 1")
        if not (r.tags or r.performers):
            raise ValueError("Copy tags or performers")
        return r


def key(name: str) -> str:
    """Names compare without case, with underscores as spaces (long_hair = Long Hair)."""
    return " ".join(name.replace("_", " ").casefold().split())


def never_keys(s: Settings, client: StashClient | None = None, kind: str = "galleries") -> set[str]:
    """The never-copy names (keyed) for galleries, studios or performers: the first list's, and the
    second list's with every descendant of those tags (which takes a client)."""
    return never_of(frozen_never(s, kind), client)


def frozen_never(s: Settings, kind: str = "galleries") -> dict:
    """The two never-copy lists for this kind (performers have their own; galleries and studios share
    theirs) and the remove option, as a job keeps them."""
    if kind == "performers":
        lists = (s.performer_never_copy, s.performer_never_copy_tree)
    else:
        lists = (s.gallery_never_copy, s.gallery_never_copy_tree)
    return {"never": list(lists[0]), "never_tree": list(lists[1]), "remove": s.gallery_remove_never}


def not_listed(client: StashClient, kind: str, names: list[str]) -> list[str]:
    """Of these tag names, those the never-copy lists for this kind (galleries, studios or
    performers) don't already cover: listed, or a child of a tag on the second list."""
    covered = never_keys(get_settings(), client, kind)
    return [n for n in dict.fromkeys(names) if key(n) not in covered]


def add_never(kind: str, names: list[str]) -> list[str]:
    """Add these tag names to the first never-copy list for this kind (galleries and studios share
    one); returns those added."""
    from .config import save_settings
    s = get_settings()
    field = "performer_never_copy" if kind == "performers" else "gallery_never_copy"
    have = {key(n) for n in getattr(s, field)}
    new = [n for n in dict.fromkeys(" ".join(str(n).split()) for n in names) if n and key(n) not in have]
    if new:
        save_settings({field: list(getattr(s, field)) + new})
    return new


def added_by_jobs(kind: str, item_id: str) -> set[str]:
    """The tags copy jobs of this kind put on this item and are still theirs: added by a job that
    wrote (not a dry run, not undone), and not taken off by a later one."""
    have: set[str] = set()
    for added, removed in db.conn().execute(
            """SELECT i.added_tag_ids, i.removed_tag_ids FROM job_items i JOIN jobs j ON j.id = i.job_id
               WHERE i.image_id = ? AND j.kind = ? AND j.mode = 'apply' AND i.status = 'applied'
               ORDER BY i.job_id""", (item_id, kind)):
        have |= set(json.loads(added or "[]"))
        have -= set(json.loads(removed or "[]"))
    return have


def to_remove(kind: str, item_id: str, on_it: list[dict], never: set[str], settings: dict) -> list[dict]:
    """With the remove option: the never-copy tags on it that copy jobs added ({id, name})."""
    if not settings.get("remove"):
        return []
    listed = [t for t in on_it if key(t["name"]) in never]
    ours = added_by_jobs(kind, item_id) if listed else set()
    return [{"id": t["id"], "name": t["name"]} for t in listed if t["id"] in ours]


def never_of(settings: dict, client: StashClient | None) -> set[str]:
    """The never-copy names (keyed) from a job's settings (jobs from before the second list have none)."""
    keys = {key(n) for n in settings.get("never") or []}
    tree = {key(n) for n in settings.get("never_tree") or []}
    if tree and client is not None:
        tree = with_descendants(client, tree)
    return keys | tree


TREE_SECONDS = 60
_tree_lock = threading.Lock()
_tree: tuple[float, dict[str, str], dict[str, list[str]]] | None = None  # (at, names by id, child ids by id)


def forget_tag_tree() -> None:
    global _tree
    with _tree_lock:
        _tree = None


def _tag_tree(client: StashClient) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Every tag's name and child tags (one query, kept a minute: a job asks for every item)."""
    global _tree
    with _tree_lock:
        hit = _tree
    if hit and time.time() - hit[0] < TREE_SECONDS:
        return hit[1], hit[2]
    found = client.gql("{ findTags(filter: {per_page: -1}) { tags { id name children { id } } } }")["findTags"]["tags"]
    names = {t["id"]: t["name"] for t in found}
    children = {t["id"]: [c["id"] for c in t.get("children") or []] for t in found}
    with _tree_lock:
        _tree = (time.time(), names, children)
    return names, children


def with_descendants(client: StashClient, keys: set[str]) -> set[str]:
    """These names (keyed) plus the names of every child tag of theirs, and children's children."""
    if not keys:
        return keys
    names, children = _tag_tree(client)
    todo = [i for i, n in names.items() if key(n) in keys]
    seen = set(todo)
    while todo:
        for c in children.get(todo.pop(), []):
            if c not in seen:  # (a loop in the hierarchy stops here)
                seen.add(c)
                todo.append(c)
    return keys | {key(names[i]) for i in seen if i in names}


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
    for t, k in passing(i.get("tags") or [] for i in tagged) if rules.tags else ():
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
    rules, prules = GalleryRules.defaults(s), GalleryRules.performer_defaults(s)
    p = plan(g, images, rules, s.marker_tag, never_keys(s, client))
    pp = plan(g, images, prules, s.marker_tag, set())  # performers, by their own rule
    p["performers"], p["already"] = pp["performers"], p["already"] + pp["already"]
    p["performers_needed"], p["performers_few"] = pp["needed"], bool(pp.get("few"))
    p["added"] = len(p["tags"]) + len(p["performers"])
    pending.record_tags([(gallery_id, p["added"])])
    return {**p, "rules": asdict(rules), "performer_rules": asdict(prules)}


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
    performers = bool(rules.get("performers")) and rules.get("tags") is False
    r = GalleryRules.from_dict(rules, (GalleryRules.performer_defaults if performers else GalleryRules.defaults)(s))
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
    frozen = {"rules": asdict(r), "settings": {"marker_tag": s.marker_tag, **frozen_never(s)}}
    cur = db.conn().execute(
        """INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json, max_images,
           total_estimate) VALUES (?, ?, ?, 'pending', ?, '', ?, ?, ?, ?)""",
        (KIND, now, now, mode, json.dumps(f), json.dumps(frozen), max_galleries or None, total))
    batch.runner.wake()
    return cur.lastrowid


class _Paused(Exception):
    pass


class Target:
    """What a copy-tags job copies to. Galleries here; studios and performers in app/ownertags.py.
    The job's loop, its records and undo are shared (run_copy, undo_copy)."""
    noun = "galleries"
    title = "copy image tags to galleries"

    def work(self, client: StashClient, item_id: str, frozen: dict, dry: bool) -> dict:
        """One item's result: {id, status (applied|skipped|failed), plan, added_tags, added_performers, error}."""
        rules = GalleryRules.from_dict(frozen["rules"], GalleryRules())
        marker = frozen["settings"]["marker_tag"]
        never = never_of(frozen["settings"], client)
        g, images = read_gallery(client, item_id)
        if g is None:
            return {"id": item_id, "status": "skipped", "error": "No longer in Stash", "plan": None}
        p = plan(g, images, rules, marker, never)
        p["name"], p["cover"] = library.display_name(g)["name"], (g.get("cover") or {}).get("id")
        p["removed"] = to_remove(self.noun, item_id, g.get("tags") or [], never, frozen["settings"])
        res = {"id": item_id, "status": "applied" if p["added"] or p["removed"] else "skipped", "plan": p}
        if not dry:
            tags, perfs = [x["id"] for x in p["tags"]], [x["id"] for x in p["performers"]]
            if p["added"]:
                change(client, item_id, tags, perfs, add=True)
                res["added_tags"], res["added_performers"] = tags, perfs
            if p["removed"]:
                res["removed_tags"] = [x["id"] for x in p["removed"]]
                change(client, item_id, res["removed_tags"], [], add=False)
        return res

    def targets(self, runner, client: StashClient, job_id: int, filt: dict, cursor: int) -> list[str] | None:
        """Every item to do, worked out up front (None: listed a page at a time with page())."""
        from . import batch
        if filt["scope"] != "job":
            return None
        runner._set_phase("finding the images' galleries")
        every = galleries_of_images(client, _source_images(filt["job"]))
        batch._update(job_id, total_estimate=len(every))
        runner._say(f"Job #{filt['job']}'s images are in {len(every)} galleries")
        return [x for x in every if int(x) > cursor]

    def page(self, client: StashClient, filt: dict, cursor: int, room: int) -> list[str]:
        data = client.gql(LIST_Q, {"f": _find(filt, room), "g": _stash_filter(filt, cursor)})
        return [g["id"] for g in data["findGalleries"]["galleries"]]

    def record(self, results: list[dict]) -> None:
        """What each gallery still lacks (the Library's "waiting tags" filter): a dry run's additions,
        nothing once written."""
        pending.record_tags([(r["id"], None if r.get("error") == "No longer in Stash" else
                              0 if r.get("added_tags") or r.get("added_performers") else r["plan"]["added"])
                             for r in results if r["status"] != "failed"])

    def record_undone(self, item_id: str, tags: list[str], perfs: list[str]) -> None:
        pending.record_tags([(item_id, len(tags) + len(perfs))])  # taken off again, so waiting again

    def change(self, client: StashClient, item_id: str, tags: list[str], perfs: list[str], add: bool) -> None:
        change(client, item_id, tags, perfs, add)


GALLERIES = Target()


def run(runner, job_id: int) -> None:
    run_copy(runner, job_id, GALLERIES)


def run_copy(runner, job_id: int, target: Target) -> None:
    """Run a copy-tags job (called by the batch runner's thread): go through the items in id order,
    work out each one's additions and, unless it's a dry run, write them."""
    from . import batch
    noun = target.noun
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    filt = json.loads(row["filter_json"])
    frozen = json.loads(row["rules_json"])
    dry = row["mode"] == "dry_run"
    retry = bool(row["retry_failed"])
    stats = json.loads(row["stats_json"] or "{}")
    top, top_perf = Counter(stats.get("top", {})), Counter(stats.get("top_performers", {}))
    top_removed = Counter(stats.get("top_removed", {}))
    counts = {k: row[k] for k in ("processed", "applied", "skipped", "failed")}
    cursor, run_seconds = row["cursor_last_id"], row["run_seconds"]
    client = StashClient(get_settings())
    runner._begin(job_id, counts["processed"])
    batch._update(job_id, status="running", error=None)
    runner._say((f"Retrying failed {noun}" if retry else "Started")
                + f": job #{job_id} ({target.title}{', dry run' if dry else ''})")
    last = time.time()

    def stopped() -> str | None:
        with runner._lock:
            return runner._request

    def one(item_id: str) -> dict:
        try:
            return target.work(client, item_id, frozen, dry)
        except StashError as e:
            return {"id": item_id, "status": "failed", "error": str(e), "plan": None}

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
            target.record(results)
            c.executemany(
                """INSERT OR REPLACE INTO job_items (job_id, image_id, status, reasons, plan, added_tag_ids,
                   added_performer_ids, removed_tag_ids, error, processed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(job_id, r["id"], r["status"], json.dumps(reasons(r["plan"])), db.dump_plan(r["plan"]),
                  json.dumps(r["added_tags"]) if r.get("added_tags") else None,
                  json.dumps(r["added_performers"]) if r.get("added_performers") else None,
                  json.dumps(r["removed_tags"]) if r.get("removed_tags") else None,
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
                    top_perf.update(x["name"] for x in p.get("performers") or [])
                    top_removed.update(x["name"] for x in p.get("removed") or [])
                if p.get("few"):
                    stats["few"] = stats.get("few", 0) + 1
            if page_last is not None:
                cursor = page_last
            now = time.time()
            run_seconds += now - last
            last = now
            stats.update(top=dict(top.most_common(40)), top_performers=dict(top_perf.most_common(40)))
            if top_removed:
                stats["top_removed"] = dict(top_removed.most_common(40))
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
        runner._say(f"{len(results)} {noun} {'retried' if retry else 'to #' + results[-1]['id']}: "
                    + ", ".join(f"{tally[k]} {w}" for k, w in (
                        ("applied", ("would change" if dry else "changed") if frozen["settings"].get("remove")
                         else "would get tags" if dry else "got tags"),
                        ("skipped", "with nothing to change" if frozen["settings"].get("remove") else "with nothing to add"),
                        ("failed", "failed")) if tally[k]))

    # The items to do: worked out up front, or a page at a time.
    targets: list[str] | None = None
    if retry:
        targets = [r[0] for r in db.conn().execute(
            "SELECT image_id FROM job_items WHERE job_id = ? AND status = 'failed' ORDER BY CAST(image_id AS INTEGER)",
            (job_id,))]
    limit = None if retry or not row["max_images"] else row["max_images"]

    def next_page() -> list[str]:
        room = PAGE_SIZE if limit is None else min(PAGE_SIZE, limit - counts["processed"])
        if room <= 0:
            return []
        if targets is not None:
            page, targets[:] = targets[:room], targets[room:]
            return page
        return target.page(client, filt, cursor, room)

    failing = 0
    try:
        if targets is None:
            try:
                targets = target.targets(runner, client, job_id, filt, cursor)
            except StashError as e:
                raise _Paused(f"Couldn't list {noun} in Stash: {e}. Resume to carry on.")
        with ThreadPoolExecutor(WORKERS, thread_name_prefix="copy-tags") as pool:
            while True:
                req = stopped()
                if req:
                    batch._update(job_id, status="paused" if req == "pause" else "cancelled",
                                  **({"retry_failed": 0} if retry and req == "cancel" else {}))
                    runner._say("Paused" if req == "pause" else "Cancelled")
                    return
                runner._set_phase(f"listing {noun}")
                try:
                    ids = next_page()
                except StashError as e:
                    raise _Paused(f"Couldn't list {noun} in Stash: {e}. Resume to carry on.")
                if not ids:
                    break
                runner._set_phase(f"reading {len(ids)} {noun}" + ("" if dry else " and adding tags"))
                results = list(pool.map(one, ids))
                commit(results, None if retry else max(int(x) for x in ids))
                failing = failing + 1 if all(r["status"] == "failed" for r in results) else 0
                if failing >= MAX_PAGE_FAILURES:
                    raise _Paused(f"Every one failed on {failing} pages in a row (last error: "
                                  f"{results[-1]['error']}). Once Stash is working again, use Retry failed, then Resume.")
        if retry:
            batch._update(job_id, status="done" if stats.get("finished") else "paused", retry_failed=0)
            runner._say(f"Retry finished; {counts['failed']} still failed")
        else:
            stats["finished"] = True
            batch._update(job_id, status="done", stats_json=json.dumps(stats))
            runner._say(f"Finished: {counts['processed']} {noun}, {counts['applied']} "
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
    undo_copy(runner, job_id, GALLERIES)


def undo_copy(runner, job_id: int, target: Target) -> None:
    """Take off exactly what the job added, and put back what it took off, item by item (tags you
    added since are kept)."""
    from . import batch
    noun = target.noun
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    stats = json.loads(row["stats_json"] or "{}")
    runner._begin(job_id, 0)
    batch._update(job_id, status="undoing", error=None)
    runner._say(f"Undoing job #{job_id}")
    client = StashClient(get_settings())
    try:
        rows = db.conn().execute(
            """SELECT image_id, added_tag_ids, added_performer_ids, removed_tag_ids FROM job_items
               WHERE job_id = ? AND (added_tag_ids IS NOT NULL OR added_performer_ids IS NOT NULL
                                     OR removed_tag_ids IS NOT NULL)
               AND status != 'undone'""", (job_id,)).fetchall()
        done, lock = 0, threading.Lock()

        def remove(r) -> None:
            nonlocal done
            tags, perfs = json.loads(r["added_tag_ids"] or "[]"), json.loads(r["added_performer_ids"] or "[]")
            removed = json.loads(r["removed_tag_ids"] or "[]")
            try:
                target.change(client, r["image_id"], tags, perfs, add=False)
                target.change(client, r["image_id"], removed, [], add=True)  # (the never-copy tags it took off)
            except StashError as e:
                if "not found" not in str(e).lower():  # deleted from Stash since: nothing to take off
                    raise
            db.conn().execute("UPDATE job_items SET status = 'undone' WHERE job_id = ? AND image_id = ?",
                              (job_id, r["image_id"]))
            target.record_undone(r["image_id"], tags, perfs)
            with lock:
                done += 1
                runner._set_phase(f"removing tags ({done}/{len(rows)} {noun})")

        with ThreadPoolExecutor(WORKERS, thread_name_prefix="gallery-undo") as pool:
            list(pool.map(remove, rows))  # re-raises the first failure
        runner._say(f"Removed this job's tags{' and performers' if noun == 'galleries' else ''} from {done} {noun}")
        stats["undo"] = {"images": done, "galleries": done, "deleted": {"tags": [], "performers": []}, "at": time.time()}
        batch._update(job_id, status="undone", stats_json=json.dumps(stats))
    except Exception as e:  # noqa: BLE001 - give the job back as it was, with the reason
        batch._update(job_id, status=stats.get("undo_return_status", "done"), error=f"Undo failed: {type(e).__name__}: {e}")
        runner._say(f"Undo failed: {e}")
    finally:
        client.close()
