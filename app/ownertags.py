"""Copying image tags to studios and performers.

A tag goes on a studio (or performer) when it's on at least `tag_pct` % of its tagged images (an
image with any tag besides the marker tag). It qualifies once it has `min_tagged` tagged images, or
`small_pct` % of its images tagged when that's fewer (and at least MIN_FLOOR): a studio with
500,000 images can't wait for half of them to be tagged, but one with 6 shouldn't go by 1. Its
tagged images are counted when there are up to SAMPLE of them, else a random SAMPLE.

Never copied: the marker tag, Favorite and two never-copy lists (the second one's tags with their
descendants): studios share the galleries' lists, performers have their own.
Only ever adds; jobs record what they added, so they can be undone. They run on the gallery jobs'
loop (gallerytags.run_copy), with kind 'studios' or 'performers': job_items hold their ids.
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter
from dataclasses import asdict, dataclass, fields

from . import db, library
from .config import Settings, get_settings
from .gallerytags import (MODES, Target, _source_images, _source_job, frozen_never, key, never_keys, never_of,
                          run_copy, to_remove, undo_copy)
from .matching import perf_label
from .stash import StashClient

KINDS = ("studios", "performers")
SCOPES = ("tagged", "job")   # every one with tagged images | those of one image job's images
MIN_FLOOR = 5                # never fewer tagged images than this
SAMPLE = 2000                # tagged images counted (a random sample of this many when there are more)
LIST_PAGE = 5000             # tagged images read at a time when listing who has some

ONE = {"studios": "studio", "performers": "performer"}
ENTITY_Q = {
    "studios": "findStudio(id: $id) { id name image_count(depth: 0) image_path tags { id name } }",
    "performers": "findPerformer(id: $id) { id name disambiguation image_count image_path tags { id name } }",
}
UPDATE_Q = {
    "studios": "mutation($i: BulkStudioUpdateInput!) { bulkStudioUpdate(input: $i) { id } }",
    "performers": "mutation($i: BulkPerformerUpdateInput!) { bulkPerformerUpdate(input: $i) { id } }",
}


def owner_filter(kind: str, item_id: str) -> dict:
    if kind == "studios":
        return {"studios": {"value": [item_id], "modifier": "INCLUDES", "depth": 0}}
    return {"performers": {"value": [item_id], "modifier": "INCLUDES"}}


TAGGED = {"tag_count": {"value": 0, "modifier": "GREATER_THAN"}}


@dataclass
class OwnerRules:
    tag_pct: int = 50      # copy a tag on at least this % of its tagged images
    min_tagged: int = 50   # qualifies with this many tagged images...
    small_pct: int = 50    # ...or this % of its images tagged, when that's fewer

    @classmethod
    def defaults(cls, s: Settings | None = None) -> "OwnerRules":
        s = s or get_settings()
        return cls(s.owner_tag_pct, s.owner_min_tagged, s.owner_small_pct)

    @classmethod
    def from_dict(cls, data: dict, base: "OwnerRules | None" = None) -> "OwnerRules":
        r = base or cls.defaults()
        for f in fields(cls):
            if data.get(f.name) in (None, ""):
                continue
            try:
                setattr(r, f.name, int(float(data[f.name])))
            except (TypeError, ValueError):
                raise ValueError(f"{f.name} must be a whole number")
        if not (1 <= r.tag_pct <= 100 and 1 <= r.small_pct <= 100 and r.min_tagged >= 1):
            raise ValueError("The percentages must be 1 to 100, and the number of tagged images at least 1")
        return r

    def needed(self, images: int) -> int:
        """Tagged images it needs: min_tagged, or small_pct % of its images when that's fewer."""
        return min(self.min_tagged, max(MIN_FLOOR, math.ceil(images * self.small_pct / 100)))


# ---- one studio or performer ----------------------------------------------------------------------
def read(client: StashClient, kind: str, item_id: str, sample: int = SAMPLE) -> tuple[dict | None, int, list[dict]]:
    """It, how many of its images have tags, and those images' tags (all, or a random sample)."""
    own = owner_filter(kind, item_id)
    data = client.gql(f"""query($id: ID!, $f: ImageFilterType, $n: Int) {{ {ENTITY_Q[kind]}
        tagged: findImages(filter: {{per_page: $n, sort: "random_{int(time.time()) % 100000}"}}, image_filter: $f) {{
          count images {{ tags {{ id name }} }} }} }}""", {"id": item_id, "f": {**own, **TAGGED}, "n": sample})
    entity = data.get("findStudio" if kind == "studios" else "findPerformer")
    return entity, data["tagged"]["count"], data["tagged"]["images"]


def plan(entity: dict, tagged_count: int, images: list[dict], rules: OwnerRules, marker: str, never: set[str]) -> dict:
    """What the rule adds to one studio or performer, from (a sample of) its tagged images."""
    skip = {key(marker)} if marker else set()
    real = [i for i in images if any(key(t["name"]) not in skip for t in i.get("tags") or [])]
    # (Stash counts images with any tag; some may carry only the marker tag. Scale by the sample.)
    tagged = len(real) if len(images) >= tagged_count else round(tagged_count * len(real) / max(1, len(images)))
    total = entity.get("image_count") or 0
    need = rules.needed(total)
    out = {"images": total, "tagged": tagged, "counted": len(real), "sampled": len(images) < tagged_count,
           "needed": need, "tags": [], "already": [], "left_out": [], "added": 0}
    if tagged < need or not real:
        out["few"] = True
        return out
    counts, names = Counter(), {}
    for img in real:
        for t in {t["id"]: t for t in img.get("tags") or []}.values():
            counts[t["id"]] += 1
            names[t["id"]] = t["name"]
    on = {t["id"] for t in entity.get("tags") or []}
    out_of = skip | {key(library.FAVORITE_TAG)}
    n = len(real)
    for tid, k in sorted(counts.items(), key=lambda x: (-x[1], names[x[0]].casefold())):
        if k * 100 < rules.tag_pct * n or key(names[tid]) in out_of:
            continue
        item = {"id": tid, "name": names[tid], "share": round(k / n, 3)}
        (out["already"] if tid in on else out["left_out"] if key(names[tid]) in never else out["tags"]).append(item)
    out["added"] = len(out["tags"])
    return out


def change(client: StashClient, kind: str, item_id: str, tag_ids: list[str], add: bool) -> None:
    """Add (or take off) tags on one studio or performer; nothing else on it changes."""
    if tag_ids:
        client.gql(UPDATE_Q[kind], {"i": {"ids": [item_id], "tag_ids": {"ids": tag_ids, "mode": "ADD" if add else "REMOVE"}}})


def preview(client: StashClient, kind: str, item_id: str) -> dict | None:
    """The rule's answer for one studio or performer with the default settings (its page shows it)."""
    entity, count, images = read(client, kind, item_id)
    if entity is None:
        return None
    s = get_settings()
    rules = OwnerRules.defaults(s)
    return {**plan(entity, count, images, rules, s.marker_tag, never_keys(s, client, kind)), "rules": asdict(rules)}


# ---- which ones ------------------------------------------------------------------------------------
def with_tagged(client: StashClient, kind: str, say=None) -> dict[str, int]:
    """Every studio (or performer) with tagged images, and how many: from the tagged images, a page
    at a time (each image has one studio but may have several performers)."""
    field = "studio { id }" if kind == "studios" else "performers { id }"
    found: Counter = Counter()
    after, seen = 0, 0
    while True:
        data = client.gql(f"""query($f: ImageFilterType) {{ findImages(filter: {{per_page: {LIST_PAGE}, sort: "id", direction: ASC}},
            image_filter: $f) {{ images {{ id {field} }} }} }}""",
                          {"f": {**TAGGED, "id": {"value": after, "modifier": "GREATER_THAN"}}})["findImages"]["images"]
        if not data:
            return dict(found)
        for img in data:
            owners = [img["studio"]] if kind == "studios" and img.get("studio") else img.get("performers") or []
            found.update(o["id"] for o in owners)
        after = int(data[-1]["id"])
        seen += len(data)
        if say:
            say(f"listing {kind} ({seen:,} tagged images read)")


def of_images(client: StashClient, kind: str, image_ids: list[str]) -> list[str]:
    field = "studio { id }" if kind == "studios" else "performers { id }"
    found: set[str] = set()
    for i in range(0, len(image_ids), 500):
        for img in client.get_images(image_ids[i:i + 500], fields=f"id {field}"):
            owners = [img["studio"]] if kind == "studios" and img.get("studio") else img.get("performers") or []
            found.update(o["id"] for o in owners)
    return sorted(found, key=int)


def candidates(client: StashClient, kind: str, rules: OwnerRules, say=None) -> list[str]:
    """Those with enough tagged images that they might qualify (whatever their size, they need at
    least min(min_tagged, MIN_FLOOR))."""
    least = min(rules.min_tagged, MIN_FLOOR)
    return sorted((i for i, n in with_tagged(client, kind, say).items() if n >= least), key=int)


# ---- jobs ---------------------------------------------------------------------------------------
class OwnerTarget(Target):
    def __init__(self, kind: str):
        self.kind, self.noun, self.title = kind, kind, f"copy image tags to {kind}"

    def work(self, client, item_id, frozen, dry):
        rules = OwnerRules.from_dict(frozen["rules"], OwnerRules())
        marker = frozen["settings"]["marker_tag"]
        never = never_of(frozen["settings"], client)
        entity, count, images = read(client, self.kind, item_id)
        if entity is None:
            return {"id": item_id, "status": "skipped", "error": "No longer in Stash", "plan": None}
        p = plan(entity, count, images, rules, marker, never)
        p["name"] = perf_label(entity) if self.kind == "performers" else entity["name"]
        p["removed"] = to_remove(self.kind, item_id, entity.get("tags") or [], never, frozen["settings"])
        res = {"id": item_id, "status": "applied" if p["added"] or p["removed"] else "skipped", "plan": p}
        if not dry:
            if p["added"]:
                tags = [x["id"] for x in p["tags"]]
                change(client, self.kind, item_id, tags, add=True)
                res["added_tags"] = tags
            if p["removed"]:
                res["removed_tags"] = [x["id"] for x in p["removed"]]
                change(client, self.kind, item_id, res["removed_tags"], add=False)
        return res

    def targets(self, runner, client, job_id, filt, cursor):
        from . import batch
        if filt["scope"] == "job":
            runner._set_phase(f"finding the images' {self.kind}")
            every = of_images(client, self.kind, _source_images(filt["job"]))
            runner._say(f"Job #{filt['job']}'s images have {len(every)} {self.kind}")
        else:
            rules = OwnerRules.from_dict(json.loads(db.conn().execute(
                "SELECT rules_json FROM jobs WHERE id = ?", (job_id,)).fetchone()[0])["rules"], OwnerRules())
            every = candidates(client, self.kind, rules, runner._set_phase)
            runner._say(f"{len(every)} {self.kind} have enough tagged images to check")
        batch._update(job_id, total_estimate=len(every))
        return [x for x in every if int(x) > cursor]

    def record(self, results):
        pass

    def record_undone(self, item_id, tags, perfs):
        pass

    def change(self, client, item_id, tags, perfs, add):
        change(client, self.kind, item_id, tags, add)


TARGETS = {k: OwnerTarget(k) for k in KINDS}


def run(runner, job_id: int, kind: str) -> None:
    run_copy(runner, job_id, TARGETS[kind])


def undo(runner, job_id: int, kind: str) -> None:
    undo_copy(runner, job_id, TARGETS[kind])


def create_job(kind: str, mode: str, scope: str, filt: dict, rules: dict, limit: int | None) -> int:
    from . import batch
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}")
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}")
    if scope not in SCOPES:
        raise ValueError(f"Unknown choice {scope!r}")
    s = get_settings()
    r = OwnerRules.from_dict(rules, OwnerRules.defaults(s))
    f = {"scope": scope}
    if scope == "job":
        f["job"] = _source_job(filt.get("job"))["id"]
    now = time.time()
    frozen = {"rules": asdict(r), "settings": {"marker_tag": s.marker_tag, **frozen_never(s, kind)}}
    cur = db.conn().execute(
        """INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json, max_images,
           total_estimate) VALUES (?, ?, ?, 'pending', ?, '', ?, ?, ?, NULL)""",
        (kind, now, now, mode, json.dumps(f), json.dumps(frozen), limit or None))
    batch.runner.wake()
    return cur.lastrowid
