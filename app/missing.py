"""Missing-tag manager: tags, series and performers the model is confident about that
don't exist in Stash yet, ranked by how many images waiting for review they hold up.

Each can be created (tags get their Danbooru description), aliased to an existing Stash
tag/performer (so it matches from then on), or hidden via the Never-suggest list."""
from __future__ import annotations

from collections import defaultdict

from . import danbooru, db
from .config import get_settings, save_settings
from .matching import character_name
from .stash import StashClient, StashError

KINDS = ("tag", "series", "performer")
SAMPLES = 4  # example images per entry


def booru_for(entry: dict) -> str:
    """The Danbooru tag behind a missing entry (older jobs only recorded the display name)."""
    return entry.get("booru") or danbooru.booru_source(entry["name"], get_settings().tag_prefix)


def collect(job_id: int | None = None) -> dict:
    """Missing entries over the images still waiting for review (one job, or every job
    that hasn't been undone). Each image counts once, however many jobs queued it."""
    where = "i.status = 'queued' AND i.reviewed IS NULL AND i.plan IS NOT NULL"
    args: list = []
    if job_id:
        where += " AND i.job_id = ?"
        args.append(job_id)
    else:
        where += " AND j.status != 'undone'"
    rows = db.conn().execute(
        f"""SELECT json_extract(m.value, '$.kind') AS kind, json_extract(m.value, '$.name') AS name,
                   json_extract(m.value, '$.booru') AS booru, i.image_id
            FROM job_items i JOIN jobs j ON j.id = i.job_id, json_each(i.plan, '$.missing') m
            WHERE {where}""", args).fetchall()
    waiting = db.conn().execute(
        f"SELECT COUNT(DISTINCT i.image_id) FROM job_items i JOIN jobs j ON j.id = i.job_id WHERE {where}",
        args).fetchone()[0]
    groups: dict[tuple, dict] = {}
    images: dict[tuple, set] = defaultdict(set)
    for r in rows:
        key = (r["kind"], r["name"].lower())
        g = groups.setdefault(key, {"kind": r["kind"], "name": r["name"], "booru": r["booru"]})
        g["booru"] = g["booru"] or r["booru"]
        images[key].add(r["image_id"])
    out = []
    for key, g in groups.items():
        ids = sorted(images[key], key=int)
        g["booru"] = booru_for(g)
        g["images"] = len(ids)
        g["sample_ids"] = ids[:SAMPLES]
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


def _lookup(client: StashClient, it: dict) -> dict | None:
    if it["kind"] == "performer":
        name, qualifier = character_name(it["booru"])
        p = client.lookup_performer(name, qualifier, it["booru"])
        return {"id": p["id"], "name": p["name"]} if p else None
    return client.lookup_tag(it["name"])


def create(client: StashClient, items: list[dict]) -> list[dict]:
    """Create each entry in Stash (skipping ones that exist by now)."""
    s = get_settings()
    results = []
    parent_id = None
    for it in items:
        it = {**it, "booru": booru_for(it)}
        try:
            found = _lookup(client, it)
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
