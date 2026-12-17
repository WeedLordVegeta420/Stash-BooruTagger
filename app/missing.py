"""Missing-tag manager: tags, series and performers the model is confident about that
don't exist in Stash yet, ranked by how many images waiting for review they hold up.

Each can be created (tags get their Danbooru description), aliased to an existing Stash
tag/performer (so it matches from then on), or hidden via the Never-suggest list."""
from __future__ import annotations

import heapq
import threading
import time
from collections import defaultdict

from . import danbooru, db, taggroups
from .config import get_settings, save_settings
from .matching import character_name, find_tag
from .stash import StashClient, StashError

KINDS = ("tag", "series", "performer")
SAMPLES = 4  # example images per entry
CACHE_SECONDS = 60  # the list is rebuilt after this long at most
STALE_OK_SECONDS = 15  # after routine changes (a running job's pages, reviews) a list this fresh is reused
PER_PAGE = (25, 50, 100)

_cache: dict = {}  # job id (None = all jobs) -> (built at, queue version, data)
_cache_lock = threading.Lock()
# "Create all missing", in the background: one at a time, with progress and Stop.
_job: dict = {"running": False, "done": 0, "total": 0, "created": 0, "failed": 0, "error": None, "last": None,
              "stopping": False, "finished": None, "scope": None}
_job_lock = threading.Lock()


def booru_for(entry: dict) -> str:
    """The Danbooru tag behind a missing entry (older jobs only recorded the display name)."""
    return entry.get("booru") or danbooru.booru_source(entry["name"], get_settings().tag_prefix)


def collect_cached(job_id: int | None = None) -> dict:
    """collect(), reused while it is fresh enough. Rebuilding scans every waiting image's plan
    (seconds for a queue of hundreds of thousands), so routine changes, which come every few
    seconds while a job runs, only trigger it once the list is STALE_OK_SECONDS old; a job
    deleted or undone rebuilds at once. Entry states (created / aliased / hidden) are always
    worked out live, so actions on this page show immediately either way."""
    version, major = db.queue_version()
    with _cache_lock:
        hit = _cache.get(job_id)
    if hit:
        age = time.time() - hit[0]
        (old_version, old_major) = hit[1]
        if age < CACHE_SECONDS and old_major == major and (old_version == version or age < STALE_OK_SECONDS):
            return hit[2]
    version = (version, major)
    data = collect(job_id)
    with _cache_lock:
        if len(_cache) > 20:
            _cache.clear()
        _cache[job_id] = (time.time(), version, data)
    return data


def page(job_id: int | None, client: StashClient, show: str = "missing", kind: str = "", q: str = "",
         page_no: int = 1, per_page: int = 50) -> dict:
    """One page of entries, filtered, with totals for the summary."""
    data = collect_cached(job_id)
    items = [dict(it) for it in data["items"]]  # the cached list itself stays state-free
    with_state(items, client)  # cheap: in-memory Stash indexes, and states change with every action
    open_ = sum(it["state"] == "missing" for it in items)
    filtered = _filtered(items, kind, q)
    matching = [it for it in filtered if show == "all" or (show == "missing") == (it["state"] == "missing")]
    per_page = per_page if per_page in PER_PAGE else 50
    pages = max(1, -(-len(matching) // per_page))
    page_no = min(max(1, page_no), pages)
    start = (page_no - 1) * per_page
    return {
        "waiting": data["waiting"], "total": len(items), "missing": open_, "handled": len(items) - open_,
        "matching": len(matching), "page": page_no, "pages": pages, "per_page": per_page,
        "missing_matching": sum(it["state"] == "missing" for it in filtered),  # (what "Create all" would create)
        "peak": max((it["images"] for it in matching), default=1),
        "items": matching[start:start + per_page],
    }


def _filtered(items: list[dict], kind: str = "", q: str = "") -> list[dict]:
    q = q.strip().lower()
    q_booru = q.replace(" ", "_")
    return [it for it in items if (not kind or it["kind"] == kind)
            and (not q or q in it["name"].lower() or q_booru in it["booru"])]


def collect(job_id: int | None = None) -> dict:
    """Missing entries over the images still waiting for review (one job, or every job
    that hasn't been undone). Each image counts once, however many jobs queued it."""
    where = "i.status = 'queued' AND i.reviewed IS NULL"
    args: list = []
    if job_id:
        where += " AND i.job_id = ?"
        args.append(job_id)
    else:
        where += " AND j.status != 'undone'"
    cur = db.conn().cursor()
    cur.row_factory = None  # plain tuples: hundreds of thousands of rows on a big queue
    rows = cur.execute(
        f"""SELECT m.kind, m.name, m.booru, m.image_id
            FROM {db.QUEUE_ITEMS} JOIN queue_missing m ON m.job_id = i.job_id AND m.image_id = i.image_id
            JOIN jobs j ON j.id = i.job_id WHERE {where}""", args).fetchall()
    waiting = db.conn().execute(
        f"SELECT COUNT(DISTINCT i.image_id) FROM {db.QUEUE_ITEMS} JOIN jobs j ON j.id = i.job_id WHERE {where}",
        args).fetchone()[0]
    groups: dict[tuple, dict] = {}
    images: dict[tuple, set] = defaultdict(set)
    for kind, name, booru, image_id in rows:
        key = (kind, name.lower())
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"kind": kind, "name": name, "booru": booru}
        elif booru and not g["booru"]:
            g["booru"] = booru
        images[key].add(image_id)
    out = []
    for key, g in groups.items():
        ids = images[key]
        g["booru"] = booru_for(g)
        g["images"] = len(ids)
        g["sample_ids"] = heapq.nsmallest(SAMPLES, ids, key=int)
        out.append(g)
    out.sort(key=lambda g: (-g["images"], g["name"].lower()))
    return {"waiting": waiting, "items": out}


def with_state(items: list[dict], client: StashClient) -> list[dict]:
    """Whether each entry still needs handling: missing, now in Stash, or hidden."""
    s = get_settings()
    hidden = {b.strip().lower().replace(" ", "_") for b in s.blacklist}
    for it in items:
        if it["booru"].lower() in hidden:
            it["state"], it["existing"] = "hidden", None
            continue
        found = _lookup(client, it)
        it["state"] = "exists" if found else "missing"
        it["existing"] = found
    return items


def _lookup(client: StashClient, it: dict, ask_danbooru: bool = False) -> dict | None:
    if it["kind"] == "performer":
        name, qualifier = character_name(it["booru"])
        p = client.lookup_performer(name, qualifier, it["booru"])
        return {"id": p["id"], "name": p["name"]} if p else None
    t = find_tag(client, it["booru"], it["name"], "general", get_settings(), ask_danbooru)
    return {"id": t["id"], "name": t["name"]} if t else None


def create(client: StashClient, items: list[dict]) -> list[dict]:
    """Create each entry in Stash (skipping ones that exist by now)."""
    s = get_settings()
    results = []
    parent_id = None
    for it in items:
        it = {**it, "booru": booru_for(it)}
        try:
            found = _lookup(client, it, ask_danbooru=True)
            if found:
                results.append({**it, "ok": True, "result": "already exists", "existing": found})
                continue
            if it["kind"] == "performer":
                name, qualifier = character_name(it["booru"])
                p = client.create_performer(name, qualifier, [it["booru"]])
                results.append({**it, "ok": True, "result": "created", "existing": {"id": p["id"], "name": p["name"]}})
                continue
            parents = None
            if it["kind"] == "series" and s.series_parent_tag:
                if parent_id is None:
                    parent = client.lookup_tag(s.series_parent_tag) or client.create_tag(s.series_parent_tag)
                    parent_id = parent["id"]
                parents = [parent_id]
            desc = danbooru.tag_description(it["booru"]) if s.danbooru_tag_descriptions else None
            parents = taggroups.with_group_parents(client, it["booru"], parents, s)
            t = client.create_tag(it["name"], parents, desc)
            results.append({**it, "ok": True, "result": "created" + (" with description" if desc else ""),
                            "existing": t})
        except StashError as e:
            results.append({**it, "ok": False, "result": str(e)})
    return results


def alias(client: StashClient, item: dict, target_id: str) -> dict:
    """Add the entry's name as an alias of an existing tag/performer, so it matches from now on.
    Tags are matched by their display name; performers by the model's character tag."""
    item = {**item, "booru": booru_for(item)}
    if item["kind"] == "performer":
        target = client.add_performer_alias(target_id, item["booru"])
    else:
        target = client.add_tag_alias(target_id, item["name"])
    return {**item, "ok": True, "result": f"alias of {target['name']}", "existing": target}


def hide(items: list[dict]) -> int:
    """Add the entries' Danbooru names to Never suggest."""
    s = get_settings()
    have = {b.strip().lower() for b in s.blacklist}
    new = [booru_for(it) for it in items]
    new = [b for b in dict.fromkeys(new) if b.lower() not in have]
    if new:
        save_settings({"blacklist": list(s.blacklist) + new})
    return len(new)


def unhide(items: list[dict]) -> int:
    s = get_settings()
    drop = {booru_for(it).lower() for it in items}
    keep = [b for b in s.blacklist if b.strip().lower().replace(" ", "_") not in drop]
    if len(keep) != len(s.blacklist):
        save_settings({"blacklist": keep})
    return len(s.blacklist) - len(keep)


# ---------------------------------------------------------------- create all missing
def create_all_status() -> dict:
    with _job_lock:
        return dict(_job)


def start_create_all(client: StashClient, job_id: int | None = None, kind: str = "", q: str = "") -> dict:
    """Create every entry still missing (in this scope, kind and name filter), in the background.
    What's hidden or aliased by then is left alone: each one is looked up again just before."""
    with _job_lock:
        if _job["running"]:
            raise ValueError("Already creating")
    items = [dict(it) for it in collect_cached(job_id)["items"]]
    todo = [it for it in with_state(_filtered(items, kind, q), client) if it["state"] == "missing"]
    if not todo:
        raise ValueError("Nothing is missing here")
    with _job_lock:
        _job.update(running=True, done=0, total=len(todo), created=0, failed=0, error=None, last=None, stopping=False,
                    finished=None, scope={"job": job_id, "kind": kind, "q": q})
    threading.Thread(target=_create_all, args=(client, todo), name="missing-create-all", daemon=True).start()
    return create_all_status()


def _create_all(client: StashClient, todo: list[dict]) -> None:
    hidden = lambda: {b.strip().lower().replace(" ", "_") for b in get_settings().blacklist}  # noqa: E731
    try:
        for it in todo:
            if _job["stopping"]:
                break
            if it["booru"].lower() not in hidden():  # (hidden meanwhile: left alone)
                r = create(client, [it])[0]
                with _job_lock:
                    if r["ok"] and r["result"] != "already exists":
                        _job["created"] += 1
                    elif not r["ok"]:
                        _job["failed"] += 1
                        _job["error"] = f'{it["name"]}: {r["result"]}'
                    _job["last"] = it["name"]
            with _job_lock:
                _job["done"] += 1
    except Exception as e:  # noqa: BLE001 - shown on the page
        with _job_lock:
            _job["error"] = str(e)
    finally:
        with _job_lock:
            _job.update(running=False, stopping=False, finished=time.time())


def stop_create_all() -> dict:
    with _job_lock:
        if _job["running"]:
            _job["stopping"] = True
    return create_all_status()
