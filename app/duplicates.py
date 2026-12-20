"""Duplicates: tags and performers that are probably the same thing, and merging them.

Candidates come from several signals, strongest first:
- tags: Danbooru says both names are the same tag (one was renamed to the other); the names differ
  only in singular/plural; or only in case, spaces and underscores. A pair is left out when
  Danbooru has both as separate tags with posts (arm_up and arms_up are both real).
- performers: the same name with the words in the other order (Yazawa Nico / Nico Yazawa); the
  same name where one has no series (Cissia / Cissia (Zenless Zone Zero)); an alias of one is the
  name of another. Same name, different series (Amber of two games) is never suggested.

Merging uses Stash's own merge, which moves every image, scene and gallery. It doesn't keep
everything, though (checked on Stash v0.32): a merged tag's parents and children, and a merged
performer's name and aliases, are lost, and so are descriptions. So everything is read first,
written to the merge log, and put back on the kept entry after the merge.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time

import httpx

from . import danbooru, db
from .config import Settings, get_settings
from .details import has_image
from .stash import StashClient, StashError

RENAMES, TAGS = "renames", "tags"
RETRY_AFTER_ERROR = 60

TAG_FIELDS = "id name aliases description image_path image_count parents { id name } children { id name }"
PERF_FIELDS = "id name disambiguation alias_list details image_path image_count tags { id }"


# ---- names ----------------------------------------------------------------------------------------
def norm(name: str, prefix: str = "") -> str:
    """Case, spaces, underscores and hyphens don't count; other punctuation does (:3 isn't ;3)."""
    n = name.strip()
    if prefix and n.lower().startswith(prefix.lower()):
        n = n[len(prefix):]
    return re.sub(r"[\s_\-]+", " ", n.lower()).strip()


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def stem(n: str) -> str:
    return " ".join(_singular(w) for w in n.split())


def _symbolic(name: str) -> bool:
    """Mostly punctuation (:3, ^_^, \\o/): only an exact match counts."""
    return sum(ch.isalnum() for ch in name) < max(2, len(name.strip()) // 2)


class _Groups:
    """Union-find over ids, remembering why each pair was joined."""

    def __init__(self):
        self.up: dict[str, str] = {}
        self.why: dict[str, set[str]] = {}

    def find(self, x: str) -> str:
        while self.up.setdefault(x, x) != x:
            self.up[x] = self.up[self.up[x]]
            x = self.up[x]
        return x

    def join(self, ids: list[str], reason: str) -> None:
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2:
            return
        roots = {self.find(i) for i in ids}
        root = min(roots)
        reasons = {reason}
        for r in roots:
            reasons |= self.why.pop(r, set())
            self.up[r] = root
        self.why[root] = reasons

    def groups(self) -> list[tuple[list[str], set[str]]]:
        out: dict[str, list[str]] = {}
        for x in list(self.up):
            out.setdefault(self.find(x), []).append(x)
        return [(sorted(v, key=int), self.why.get(k, set())) for k, v in out.items() if len(v) > 1]


def group_key(ids: list[str]) -> str:
    return ",".join(sorted(ids, key=int))


# ---- reading Stash ------------------------------------------------------------------------------
def _all(client: StashClient, kind: str) -> list[dict]:
    if kind == "tag":
        return client.gql("{ findTags(filter: {per_page: -1}) { tags { " + TAG_FIELDS + " } } }")["findTags"]["tags"]
    return client.gql("{ findPerformers(filter: {per_page: -1}) { performers { " + PERF_FIELDS + " } } }")[
        "findPerformers"]["performers"]


def _one(client: StashClient, kind: str, entry_id: str) -> dict | None:
    if kind == "tag":
        return client.gql("query($id: ID!) { findTag(id: $id) { " + TAG_FIELDS + " } }", {"id": entry_id})["findTag"]
    return client.gql("query($id: ID!) { findPerformer(id: $id) { " + PERF_FIELDS + " } }",
                      {"id": entry_id})["findPerformer"]


# ---- candidates: tags ---------------------------------------------------------------------------
def _tag_key(t: dict, prefix: str) -> str:
    return danbooru.booru_source(t["name"], prefix)


def _plain(key: str) -> str:
    """A key without a namespace of the user's ("performer:fangs" -> "fangs"), for asking Danbooru
    whether it's a real tag. Short ones (re:zero) are part of the name."""
    m = re.match(r"^([a-z]{4,}):(.+)$", key)
    return m.group(2) if m else key


def _tag_candidates(tags: list[dict], s: Settings) -> list[tuple[list[str], set[str]]]:
    """Groups of tag ids, with why. Uses only saved Danbooru answers."""
    keys = {t["id"]: _tag_key(t, s.tag_prefix) for t in tags}
    by_id = {t["id"]: t for t in tags}
    renames = danbooru.links(RENAMES, list(set(keys.values())))
    current = {tid: renames.get(k) or k for tid, k in keys.items()}
    posts = danbooru.links(TAGS, list({k for v in keys.values() for k in (v, _plain(v))}))
    plain_renames = danbooru.links(RENAMES, [_plain(k) for k in keys.values()])
    g = _Groups()

    def by(fn, reason: str, check=None) -> None:
        buckets: dict[str, list[str]] = {}
        for t in tags:
            k = fn(t)
            if k:
                buckets.setdefault(k, []).append(t["id"])
        for ids in buckets.values():
            if len(ids) > 1:
                ids = check(ids) if check else ids
                g.join(ids, reason)

    def real(i: str) -> bool:
        return (posts.get(keys[i]) or 0) > 0 or (posts.get(_plain(keys[i])) or 0) > 0

    def not_both_real(ids: list[str]) -> list[str]:
        """Leave out names Danbooru has as separate tags with posts (arm_up, arms_up)."""
        real_ids = [i for i in ids if real(i)]
        def same_as(i: str) -> str:  # the Danbooru tag it is (by its name without a namespace)
            p = _plain(keys[i])
            return current[i] if p == keys[i] else plain_renames.get(p) or p
        if len({same_as(i) for i in real_ids}) <= 1:
            return ids
        keep = [i for i in ids if i not in real_ids] + real_ids[:1]  # the rest can still join one real one
        return keep if len(keep) > 1 else []

    by(lambda t: current[t["id"]] if keys[t["id"]] else None, "renamed",
       lambda ids: ids if len({keys[i] for i in ids}) > 1 else [])  # same name: that's "spelling"
    by(lambda t: None if _symbolic(t["name"]) else norm(t["name"], s.tag_prefix), "spelling", not_both_real)
    by(lambda t: None if _symbolic(t["name"]) else stem(norm(t["name"], s.tag_prefix)), "plural",
       lambda ids: not_both_real(ids) if len({norm(by_id[i]["name"], s.tag_prefix) for i in ids}) > 1 else [])
    return g.groups()


def names_to_check(tags: list[dict], s: Settings) -> list[str]:
    """Danbooru names whose existence decides whether a spelling/plural pair is a duplicate."""
    buckets: dict[str, list[str]] = {}
    for t in tags:
        if not _symbolic(t["name"]):
            buckets.setdefault(stem(norm(t["name"], s.tag_prefix)), []).append(_tag_key(t, s.tag_prefix))
    return sorted({x for ks in buckets.values() if len(set(ks)) > 1 for k in ks if k for x in (k, _plain(k))})


# ---- candidates: performers ---------------------------------------------------------------------
def _perf_candidates(perfs: list[dict]) -> list[tuple[list[str], set[str]]]:
    g = _Groups()
    dis = {p["id"]: norm(p.get("disambiguation") or "") for p in perfs}

    def compatible(ids: list[str]) -> list[list[str]]:
        """Split by series: entries with one series, plus the ones without any. Several different
        series means different characters (Amber, Amber): those aren't joined at all."""
        series = {dis[i] for i in ids if dis[i]}
        if len(series) > 1:
            out = []
            for sr in series:
                same = [i for i in ids if dis[i] == sr]
                if len(same) > 1:
                    out.append(same)
            return out
        return [ids]

    def by(fn, reason: str) -> None:
        buckets: dict[str, list[str]] = {}
        for p in perfs:
            for k in fn(p):
                if k:
                    buckets.setdefault(k, []).append(p["id"])
        for ids in buckets.values():
            ids = list(dict.fromkeys(ids))
            if len(ids) > 1:
                for part in compatible(ids):
                    g.join(part, reason)

    by(lambda p: [norm(p["name"])], "same name")
    by(lambda p: [" ".join(sorted(norm(p["name"]).split()))] if len(norm(p["name"]).split()) > 1 else [],
       "name order")
    # An alias of one is another's name ("rem_(re:zero)" -> "rem").
    names = {}
    for p in perfs:
        names.setdefault(norm(p["name"]), []).append(p["id"])
    pairs = []
    for p in perfs:
        for a in p.get("alias_list") or []:
            base = norm(re.sub(r"_\([^()]*\)$", "", a).replace("_", " "))
            for other in names.get(base, []):
                if other != p["id"]:
                    pairs.append([p["id"], other])
    for pair in pairs:
        for part in compatible(pair):
            g.join(part, "alias")
    return g.groups()


# ---- the list -----------------------------------------------------------------------------------
REASONS = {
    "renamed": "Danbooru treats these names as one tag",
    "spelling": "Same name apart from case, spaces or underscores",
    "plural": "Singular and plural of the same name",
    "same name": "Same name",
    "name order": "Same name, words in another order",
    "alias": "An alias of one is the other's name",
}


def _tag_member(t: dict, s: Settings, renames: dict, posts: dict) -> dict:
    key = _tag_key(t, s.tag_prefix)
    return {"id": t["id"], "name": t["name"], "aliases": t.get("aliases") or [], "images": t.get("image_count") or 0,
            "description": (t.get("description") or "").strip(), "has_image": has_image(t),
            "parents": [p["name"] for p in t.get("parents") or []],
            "children": [c["name"] for c in t.get("children") or []],
            "booru": key, "current": renames.get(key) or key, "danbooru_posts": posts.get(key)}


def _perf_member(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "disambiguation": p.get("disambiguation") or "",
            "aliases": p.get("alias_list") or [], "images": p.get("image_count") or 0,
            "description": (p.get("details") or "").strip(), "has_image": has_image(p)}


def suggested_keep(kind: str, members: list[dict]) -> str:
    """Tags: the one with Danbooru's current name, else the most used. Performers: one with a
    series, else the most used."""
    if kind == "tag":
        best = sorted(members, key=lambda m: (m["name"] != m["name"].strip(), m["booru"] != m["current"],
                                              -m["images"], int(m["id"])))
    else:
        best = sorted(members, key=lambda m: (not m["disambiguation"], -m["images"], int(m["id"])))
    return best[0]["id"]


def build(client: StashClient, kind: str, s: Settings | None = None) -> dict:
    s = s or get_settings()
    entries = _all(client, kind)
    by_id = {e["id"]: e for e in entries}
    dismissed = db.duplicate_dismissed(kind)
    if kind == "tag":
        keys = list({_tag_key(t, s.tag_prefix) for t in entries})
        renames, posts = danbooru.links(RENAMES, keys), danbooru.links(TAGS, keys)
        groups = _tag_candidates(entries, s)
        member = lambda e: _tag_member(e, s, renames, posts)  # noqa: E731
    else:
        groups = _perf_candidates(entries)
        member = _perf_member
    out = []
    for ids, why in groups:
        members = [member(by_id[i]) for i in ids]
        key = group_key(ids)
        out.append({"key": key, "kind": kind, "members": members, "keep": suggested_keep(kind, members),
                    "reasons": [REASONS[r] for r in ("renamed", "same name", "name order", "alias", "spelling", "plural")
                                if r in why],
                    "strong": bool(why & {"renamed", "name order", "same name", "alias"}),
                    "images": sum(m["images"] for m in members), "dismissed": key in dismissed})
    out.sort(key=lambda g: (g["dismissed"], not g["strong"], -g["images"]))
    return {"groups": out, "stash_url": s.stash_public_url or s.stash_url,
            "todo": sum(1 for g in out if not g["dismissed"]),
            "dismissed": sum(1 for g in out if g["dismissed"])}


# ---- Danbooru answers, fetched in the background --------------------------------------------------
_job = {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0}
_job_lock = threading.Lock()


def _missing(client: StashClient, s: Settings) -> tuple[list[str], list[str]]:
    tags = client.tags_with_links()
    keys = [k for k in dict.fromkeys(_tag_key(t, s.tag_prefix) for t in tags) if k]
    check = names_to_check([{"name": t["name"]} for t in tags], s)
    return danbooru.links_to_fetch(RENAMES, keys), danbooru.links_to_fetch(TAGS, check)


def _run(client: StashClient) -> None:
    s = get_settings()
    try:
        renames, exists = _missing(client, s)
        batches = lambda n: -(-len(n) // danbooru.LINKS_BATCH)  # noqa: E731
        with _job_lock:
            _job["total"] = batches(renames) + batches(exists)

        def step() -> None:
            with _job_lock:
                _job["done"] += 1
        danbooru.fetch_links(RENAMES, renames, step)
        danbooru.fetch_links(TAGS, exists, step)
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


def status(client: StashClient, start: bool = True) -> dict:
    """Whether Danbooru's renames (and, for close spellings, whether both names are real tags) are
    saved for every tag; starts fetching the rest."""
    with _job_lock:
        if _job["running"]:
            return {"ready": False, **_public()}
    renames, exists = _missing(client, get_settings())
    missing = bool(renames or exists)
    with _job_lock:
        if missing and start and not _job["running"] and time.time() - _job["failed_at"] > RETRY_AFTER_ERROR:
            _job.update(running=True, done=0, total=0, error=None)
            threading.Thread(target=_run, args=(client,), daemon=True, name="duplicates-fetch").start()
        return {"ready": not missing, **_public()}


def _public() -> dict:
    return {k: _job[k] for k in ("running", "done", "total", "error")}


# ---- merging --------------------------------------------------------------------------------------
def _image_data(client: StashClient, entry: dict) -> str | None:
    if not has_image(entry):
        return None
    data, ctype = client.fetch_bytes(entry["image_path"])
    return f"data:{ctype};base64," + base64.b64encode(data).decode()


def _dedupe(names: list[str], but: str) -> list[str]:
    seen, out = {but.strip().lower()}, []
    for n in names:
        k = n.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(n.strip())
    return out


def plan_tags(client: StashClient, keep_id: str, merge_ids: list[str]) -> dict:
    """What merging these tags would give: the kept tag's parents and children (all of the
    group's, except links inside the group and ones that would make a loop), and aliases."""
    from .hierarchy import _ancestors
    ids = [keep_id] + [i for i in merge_ids if i != keep_id]
    every = {t["id"]: t for t in client.tags_with_links()}
    missing = [i for i in ids if i not in every]
    if missing:
        raise StashError(f"Tag {missing[0]} no longer exists")
    members = set(ids)
    names = {tid: t["name"] for tid, t in every.items()}
    parents = list(dict.fromkeys(p for i in ids for p in every[i]["parents"] if p not in members))
    children = list(dict.fromkeys(c for i in ids for c in every[i]["children"] if c not in members))
    # The graph after the merge: every member is the kept tag.
    collapsed = {tid: [keep_id if p in members else p for p in t["parents"]]
                 for tid, t in every.items() if tid not in members}
    collapsed[keep_id] = parents
    up = _ancestors(collapsed)
    dropped = []
    for p in list(parents):
        if keep_id in up(p):  # p is below the kept tag: keeping both links would be a loop
            parents.remove(p)
            dropped.append(f"{names[p]} (above and below)")
    collapsed[keep_id] = parents
    up = _ancestors(collapsed)
    for c in list(children):
        if c in up(keep_id):
            children.remove(c)
            dropped.append(f"{names[c]} (above and below)")
    aliases = _dedupe([a for i in ids for a in every[i]["aliases"]] + [every[i]["name"] for i in ids[1:]],
                      every[keep_id]["name"])
    return {"parents": [{"id": p, "name": names[p]} for p in parents],
            "children": [{"id": c, "name": names[c]} for c in children],
            "aliases": aliases, "dropped": dropped,
            "images": sum(every[i]["images"] for i in ids)}


def entries(client: StashClient, kind: str, ids: list[str]) -> list[dict]:
    """These tags or performers as a merge shows them (a tag's or performer's page merges any others
    into it, or it into another): name, aliases, image count. Missing ones are left out."""
    out = []
    for i in dict.fromkeys(ids):
        e = _one(client, kind, i)
        if e:
            out.append({"id": e["id"], "name": e["name"], "disambiguation": e.get("disambiguation") or "",
                        "aliases": list(e.get("aliases") or e.get("alias_list") or []),
                        "images": e.get("image_count") or 0})
    return out


def merge_tags(client: StashClient, keep_id: str, merge_ids: list[str], name: str,
               description_from: str | None, image_from: str | None) -> dict:
    merge_ids = [i for i in dict.fromkeys(merge_ids) if i != keep_id]
    if not merge_ids:
        raise StashError("Choose at least one tag to merge into the kept one")
    ids = [keep_id] + merge_ids
    before = [_one(client, "tag", i) for i in ids]
    if any(b is None for b in before):
        raise StashError("One of these tags no longer exists: reload the list")
    by_id = {b["id"]: b for b in before}
    plan = plan_tags(client, keep_id, merge_ids)
    name = (name or "").strip() or by_id[keep_id]["name"]
    clash = client.lookup_tag(name)
    if clash and clash["id"] not in by_id:
        raise StashError(f"Another tag is already called or aliased {clash['name']}")
    image = _image_data(client, by_id[image_from]) if image_from and image_from != keep_id else None
    description = None
    if description_from is not None:
        description = (by_id[description_from].get("description") or "") if description_from in by_id else ""
    log_id = db.add_merge_log("tag", keep_id, name, {"before": before, "plan": plan})

    client.gql("mutation($i: TagsMergeInput!) { tagsMerge(input: $i) { id } }",
               {"i": {"source": merge_ids, "destination": keep_id}})
    aliases = _dedupe(plan["aliases"] + [by_id[keep_id]["name"]], name)
    update: dict = {"id": keep_id, "name": name, "aliases": aliases, "parent_ids": [p["id"] for p in plan["parents"]]}
    if description is not None:
        update["description"] = description
    if image:
        update["image"] = image
    client.gql("mutation($i: TagUpdateInput!) { tagUpdate(input: $i) { id } }", {"i": update})
    for c in plan["children"]:
        client.add_tag_parent(c["id"], keep_id)
    client.tag_index(refresh=True)
    db.remap_merged("tag", keep_id, merge_ids)
    return {"kept": {"id": keep_id, "name": name}, "merged": [by_id[i]["name"] for i in merge_ids],
            "aliases": aliases, "parents": len(plan["parents"]), "children": len(plan["children"]),
            "dropped": plan["dropped"], "log": log_id}


def merge_performers(client: StashClient, keep_id: str, merge_ids: list[str], name: str, disambiguation: str,
                     description_from: str | None, image_from: str | None) -> dict:
    from .matching import perf_label
    merge_ids = [i for i in dict.fromkeys(merge_ids) if i != keep_id]
    if not merge_ids:
        raise StashError("Choose at least one performer to merge into the kept one")
    ids = [keep_id] + merge_ids
    before = [_one(client, "performer", i) for i in ids]
    if any(b is None for b in before):
        raise StashError("One of these performers no longer exists: reload the list")
    by_id = {b["id"]: b for b in before}
    name = (name or "").strip() or by_id[keep_id]["name"]
    disambiguation = (disambiguation or "").strip()
    image = _image_data(client, by_id[image_from]) if image_from and image_from != keep_id else None
    description = None
    if description_from is not None:
        description = (by_id[description_from].get("details") or "") if description_from in by_id else ""
    # Stash drops the merged performers' names and aliases: keep them as aliases.
    aliases = _dedupe([a for b in before for a in b.get("alias_list") or []]
                      + [b["name"] for b in before], name)
    tag_ids = list(dict.fromkeys(t["id"] for b in before for t in b.get("tags") or []))
    log_id = db.add_merge_log("performer", keep_id, perf_label({"name": name, "disambiguation": disambiguation}),
                              {"before": before})

    client.gql("mutation($i: PerformerMergeInput!) { performerMerge(input: $i) { id } }",
               {"i": {"source": merge_ids, "destination": keep_id}})
    update: dict = {"id": keep_id, "name": name, "disambiguation": disambiguation, "alias_list": aliases,
                    "tag_ids": tag_ids}
    if description is not None:
        update["details"] = description
    if image:
        update["image"] = image
    client.gql("mutation($i: PerformerUpdateInput!) { performerUpdate(input: $i) { id } }", {"i": update})
    client.performer_index(refresh=True)
    db.remap_merged("performer", keep_id, merge_ids)
    return {"kept": {"id": keep_id, "name": perf_label({"name": name, "disambiguation": disambiguation})},
            "merged": [perf_label(by_id[i]) for i in merge_ids], "aliases": aliases, "log": log_id}


def merge_log(limit: int = 200) -> list[dict]:
    """Past merges, newest first, with what each entry looked like before."""
    return [{**r, "data": json.loads(r["data"])} for r in db.merge_log(limit)]
