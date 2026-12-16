"""Tag hierarchy: suggest parent tags in Stash from Danbooru's tag implications.

Danbooru says e.g. cat_ears implies animal_ears: every cat_ears post is also animal_ears. In Stash
that becomes "Cat Ears" under the parent tag "Animal Ears". Suggestions are grouped by parent;
the user accepts a group's children (all, or some), and the parent is created first if it doesn't
exist. Parent links are only ever added: existing ones are never removed or changed.

Danbooru is asked once per tag name (implications, and whether the name was renamed); the answers
are saved (see danbooru.links) and refreshed after a month. Fetching runs in the background with
progress; the list itself is built from the saved answers and the user's current Stash tags.
"""
from __future__ import annotations

import threading
import time

import httpx

from . import danbooru, db
from .config import Settings, get_settings
from .matching import display_name
from .stash import StashClient, StashError

IMPLICATIONS, RENAMES = "implications", "renames"
CHAIN_ROUNDS = 6        # how far up Danbooru's chains of implications to look (legwear -> ...)
RETRY_AFTER_ERROR = 60  # seconds before a failed fetch is started again by itself


def tag_keys(tag: dict, prefix: str) -> list[str]:
    """Danbooru names a Stash tag goes by: its name (without the prefix), then its aliases. Only the
    name says what the tag's parents are (an alias is often a narrower tag folded into it, e.g.
    cow_print_bikini into Bikini); the aliases help recognise a parent that already exists."""
    keys = [danbooru.booru_source(tag["name"], prefix)] + [
        danbooru.booru_name(a) for a in tag["aliases"] if not a.lower().startswith("tag group:")]
    return list(dict.fromkeys(k for k in keys if k))


def _ancestors(parents: dict[str, list[str]]):
    """ancestors(tag_id) -> every tag above it in Stash (memoised)."""
    memo: dict[str, set[str]] = {}

    def up(tag_id: str, path: frozenset = frozenset()) -> set[str]:
        if tag_id in memo:
            return memo[tag_id]
        found: set[str] = set()
        for p in parents.get(tag_id, []):
            if p in path:  # a loop already in Stash: don't follow it round
                continue
            found.add(p)
            found |= up(p, path | {tag_id})
        memo[tag_id] = found
        return found
    return up


# ---- the names to look up, and which are still missing ----------------------------------------
def _walk(tags: list[dict], prefix: str, fetch=None) -> bool:
    """Go through the lookups the list needs: renames of every tag's names, then implications of
    the (renamed) names and of their parents, up the chain. With fetch(kind, names), names not
    saved yet (or too old) are fetched on the way; without, returns whether any are missing."""
    keys = list(dict.fromkeys(k for t in tags for k in tag_keys(t, prefix)))
    todo = danbooru.links_to_fetch(RENAMES, keys)
    if todo:
        if not fetch:
            return True
        fetch(RENAMES, todo)
    renames = danbooru.links(RENAMES, keys)
    own_names = [ks[0] for ks in (tag_keys(t, prefix) for t in tags) if ks]
    names = {renames.get(k) or k for k in own_names}
    asked: set[str] = set()
    for _ in range(CHAIN_ROUNDS):
        names -= asked
        if not names:
            break
        todo = danbooru.links_to_fetch(IMPLICATIONS, sorted(names))
        if todo:
            if not fetch:
                return True
            fetch(IMPLICATIONS, todo)
        asked |= names
        found = danbooru.links(IMPLICATIONS, sorted(names))
        names = {p for parents in found.values() for p in parents or []}
    return False


# ---- fetching in the background ---------------------------------------------------------------
_job = {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0}
_job_lock = threading.Lock()


def _run(client: StashClient, force: bool) -> None:
    prefix = get_settings().tag_prefix
    try:
        tags = client.tags_with_links()
        if force:  # look everything up again; the old answers stay usable until replaced
            db.age_links(IMPLICATIONS)
            db.age_links(RENAMES)
        # A first estimate, so progress doesn't jump back: about as many implication requests as
        # rename requests (fetch() raises it if more are needed).
        keys = list(dict.fromkeys(k for t in tags for k in tag_keys(t, prefix)))
        with _job_lock:
            _job["total"] = 2 * -(-len(danbooru.links_to_fetch(RENAMES, keys)) // danbooru.LINKS_BATCH)

        def fetch(kind: str, names: list[str]) -> None:
            batches = -(-len(names) // danbooru.LINKS_BATCH)
            with _job_lock:
                _job["total"] = max(_job["total"], _job["done"] + batches)

            def step() -> None:
                with _job_lock:
                    _job["done"] += 1
            danbooru.fetch_links(kind, names, step)

        _walk(tags, prefix, fetch)
    except danbooru.RateLimited:
        _job["error"] = "Danbooru asked to slow down. What was fetched is kept; it carries on in a minute."
    except (httpx.HTTPError, ValueError) as e:
        _job["error"] = f"Couldn't reach Danbooru: {e}. What was fetched is kept."
    except StashError as e:
        _job["error"] = str(e)
    finally:
        with _job_lock:
            _job["running"] = False
            if _job["error"]:
                _job["failed_at"] = time.time()


def status(client: StashClient, start: bool = True, force: bool = False) -> dict:
    """Whether the saved Danbooru answers cover every tag ("ready"), and the progress of fetching
    the rest, which is started here when needed."""
    with _job_lock:
        if _job["running"]:
            return {"ready": False, **_public()}
    missing = force or _walk(client.tags_with_links(), get_settings().tag_prefix)
    with _job_lock:
        if missing and start and not _job["running"] and (
                force or time.time() - _job["failed_at"] > RETRY_AFTER_ERROR):
            _job.update(running=True, done=0, total=0, error=None)
            threading.Thread(target=_run, args=(client, force), daemon=True, name="hierarchy-fetch").start()
        return {"ready": not missing, **_public()}


def _public() -> dict:
    return {k: _job[k] for k in ("running", "done", "total", "error")}


# ---- the suggestions ---------------------------------------------------------------------------
def name_index(tags: list[dict], s: Settings) -> dict[str, dict]:
    """Danbooru name -> Stash tag: names before aliases, and an old (renamed) name finds it too."""
    keys_of = {t["id"]: tag_keys(t, s.tag_prefix) for t in tags}
    renames = danbooru.links(RENAMES, list(dict.fromkeys(k for ks in keys_of.values() for k in ks)))
    index: dict[str, dict] = {}
    for t in tags:
        if keys_of[t["id"]]:
            index.setdefault(keys_of[t["id"]][0], t)
    for t in tags:
        for k in keys_of[t["id"]]:
            index.setdefault(k, t)
            index.setdefault(renames.get(k) or k, t)
    return index



def build(client: StashClient, s: Settings | None = None) -> dict:
    """Parent groups from the saved implications: [{key, name, parent, children, ...}], the ones
    with the most images still to place first."""
    s = s or get_settings()
    tags = client.tags_with_links()
    by_id = {t["id"]: t for t in tags}
    keys_of = {t["id"]: tag_keys(t, s.tag_prefix) for t in tags}
    all_keys = list(dict.fromkeys(k for ks in keys_of.values() for k in ks))
    renames = danbooru.links(RENAMES, all_keys)
    names_of = {tid: [renames.get(ks[0]) or ks[0]] if ks else [] for tid, ks in keys_of.items()}  # the name only
    index = name_index(tags, s)
    implications = danbooru.links(IMPLICATIONS, list(dict.fromkeys(n for ns in names_of.values() for n in ns)))
    parent_keys = list(dict.fromkeys(p for ps in implications.values() for p in ps or []))
    above = danbooru.links(IMPLICATIONS, parent_keys)  # where Danbooru puts the parents themselves
    ancestors = _ancestors({t["id"]: t["parents"] for t in tags})
    skips = db.hierarchy_skips()
    unticked = db.hierarchy_unticked()

    def named(key: str) -> dict:
        t = index.get(key)
        return {"key": key, "id": t["id"], "name": t["name"]} if t else \
            {"key": key, "id": None, "name": display_name(key, "general", s)}

    groups: dict[str, dict] = {}
    for t in tags:
        for name in names_of[t["id"]]:
            for key in implications.get(name) or []:
                parent = index.get(key)
                if parent and (parent["id"] == t["id"] or t["id"] in ancestors(parent["id"])):
                    continue  # itself, or would make a loop
                g = groups.get(key)
                if g is None:
                    g = groups[key] = {
                        "key": key, "name": parent["name"] if parent else display_name(key, "general", s),
                        "id": parent["id"] if parent else None, "images": parent["images"] if parent else 0,
                        "parents": [by_id[p]["name"] for p in (parent["parents"] if parent else []) if p in by_id],
                        "danbooru_parents": [named(k) for k in above.get(key) or []],
                        "skipped": key in skips, "children": {}}
                if t["id"] in g["children"]:
                    continue
                g["children"][t["id"]] = {
                    "id": t["id"], "name": t["name"], "images": t["images"], "from": name,
                    "linked": bool(parent) and parent["id"] in t["parents"],
                    "also_under": [by_id[p]["name"] for p in t["parents"] if p in by_id and (not parent or p != parent["id"])],
                    "unticked": (key, t["id"]) in unticked}
    out = []
    for g in groups.values():
        kids = sorted(g["children"].values(), key=lambda c: (c["linked"], -c["images"], c["name"].lower()))
        todo = [c for c in kids if not c["linked"] and not c["unticked"]]
        out.append({**g, "children": kids, "todo": len(todo), "score": sum(c["images"] for c in todo),
                    "done": not todo})
    out.sort(key=lambda g: (g["skipped"] or g["done"], -g["score"], g["name"].lower()))
    return {"groups": out,
            "todo": sum(1 for g in out if not g["done"] and not g["skipped"]),
            "skipped": sum(1 for g in out if g["skipped"]),
            "done": sum(1 for g in out if g["done"] and not g["skipped"])}


# ---- applying ---------------------------------------------------------------------------------
def apply(client: StashClient, key: str, parent_id: str | None, new_name: str, child_ids: list[str],
          unticked_ids: list[str], also_parent_id: str | None = None, s: Settings | None = None) -> dict:
    """Put the children under the parent (creating it first if parent_id is None), and optionally
    the parent under another tag of the user's. Links that would make a loop are left out."""
    s = s or get_settings()
    db.set_hierarchy_unticked(key, child_ids, unticked_ids)
    if not child_ids and not also_parent_id:  # only unticked some: nothing to change in Stash
        return {"parent": None, "created": False, "added": 0, "left_out": [], "placed_under": None}
    tags = {t["id"]: t for t in client.tags_with_links()}
    created = False
    if parent_id:
        if parent_id not in tags:
            raise StashError(f"Tag {parent_id} no longer exists")
        parent = {"id": parent_id, "name": tags[parent_id]["name"]}
    else:
        name = (new_name or "").strip() or display_name(key, "general", s)
        parent = client.lookup_tag(name)
        if parent is None:
            desc = danbooru.tag_description(key) if s.danbooru_tag_descriptions else None
            parent = client.create_tag(name, description=desc)
            created = True
            tags[parent["id"]] = {"id": parent["id"], "name": parent["name"], "parents": [], "children": []}
    ancestors = _ancestors({tid: t["parents"] for tid, t in tags.items()})
    added, left_out = [], []
    for cid in child_ids:
        if cid not in tags:
            left_out.append({"id": cid, "reason": "no longer exists"})
        elif cid == parent["id"] or cid in ancestors(parent["id"]):
            left_out.append({"id": cid, "name": tags[cid]["name"], "reason": f"is above {parent['name']}"})
        elif client.add_tag_parent(cid, parent["id"]):
            added.append(cid)
    placed = None
    if also_parent_id:
        if also_parent_id not in tags:
            raise StashError(f"Tag {also_parent_id} no longer exists")
        ancestors = _ancestors({tid: t["parents"] for tid, t in tags.items()})
        if also_parent_id == parent["id"] or parent["id"] in ancestors(also_parent_id):
            raise StashError(f"{tags[also_parent_id]['name']} is below {parent['name']}: it can't also be above it")
        client.add_tag_parent(parent["id"], also_parent_id)
        placed = tags[also_parent_id]["name"]
    return {"parent": parent, "created": created, "added": len(added), "left_out": left_out, "placed_under": placed}
