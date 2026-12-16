"""Tag hierarchy from Danbooru's tag groups: categories such as Hair styles > Tied hair > Ponytails.

A tag group is a wiki page (tag_group:hair_styles) listing tags under headings. Each group, and
each heading in it, can become a parent tag in Stash, with the user's tags from that part of the
page under it. Which Stash tag a group or heading maps to is kept in Stash itself, as an alias on
that tag ("tag group:hair styles", "tag group:hair styles/tied hair/ponytails"): visible and
editable there, and found again by any copy of the app. The prefix keeps these aliases from ever
matching a model tag.

Group pages are fetched once (the index of groups, then each group) and saved; they're refreshed
after a month. Nested bullets (crown > diadem) are not used as links: every tag on a bullet just
belongs to the heading it's under.
"""
from __future__ import annotations

import re
import threading
import time

import httpx

from . import danbooru, db
from .config import Settings, get_settings
from .stash import StashClient, StashError

INDEX_PAGE = "tag_groups"
ALIAS_PREFIX = "tag group:"
SKIP_SECTIONS = re.compile(r"^(see also|related|about|table of contents|notes?|external links?|how to|when to|what|why)\b", re.I)

_HEADING = re.compile(r"^h([1-6])(?:#[\w-]+)?\.\s*(.*?)\s*$")
_LINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
_NOT_A_TAG = re.compile(r"^\s*(tag[ _]groups?|help|howto|about|api|list[ _]of|pool|forum|user|wiki)\s*:", re.I)
_GROUP_LINK = re.compile(r"\[\[\s*tag[ _]groups?:([^\]|]+?)\s*(?:\|[^\]]*)?\]\]", re.I)


def page_name(title: str) -> str:
    """"Tag group:Hair styles" or "hair styles" -> tag_group:hair_styles."""
    title = re.sub(r"^\s*tag[ _]groups?:", "", title.strip(), flags=re.I)
    return "tag_group:" + danbooru.booru_name(title)


def title_of(page: str) -> str:
    """tag_group:hair_styles -> "hair styles"."""
    return page.split(":", 1)[1].replace("_", " ")


def alias_for(page: str, path: list[str] | tuple[str, ...] = ()) -> str:
    """The alias that marks a Stash tag as this group's (or this heading's) parent tag."""
    return ALIAS_PREFIX + "/".join([title_of(page)] + [p.lower() for p in path])


def _clean_heading(text: str) -> str:
    text = _LINK.sub(lambda m: m.group(1), text)
    text = re.sub(r"\[/?[a-z]+[^\]]*\]", "", text)           # [b], [expand=...]
    text = re.sub(r'"([^"]+)":\S+', r"\1", text)             # "text":link
    return re.sub(r"\s+", " ", text).strip(" :.-").strip()


def parse_index(body: str) -> list[dict]:
    """The groups listed on the tag groups page, in order: [{'page', 'title', 'category'}]."""
    out, seen, category = [], set(), ""
    for line in body.replace("\r", "").split("\n"):
        m = _HEADING.match(line)
        if m:
            category = _clean_heading(m.group(2))
            continue
        for g in _GROUP_LINK.finditer(line):
            page = page_name(g.group(1))
            if page not in seen and page != "tag_group:" and not page.endswith("tag_groups"):
                seen.add(page)
                out.append({"page": page, "title": title_of(page), "category": category})
    return out


def parse_group(body: str) -> dict:
    """A group page as sections: {'sections': [{'path': [...], 'tags': [...]}]}, in page order.
    path is the headings above the tags ([] for tags before the first heading). Each bullet or
    table cell contributes its first tag link; links to other tag groups are kept apart."""
    sections: list[dict] = []
    by_path: dict[tuple, dict] = {}
    stack: list[tuple[int, str]] = []  # (heading level, title)
    skipping = False
    in_toc = False
    groups: list[str] = []

    def section(path: tuple) -> dict:
        if path not in by_path:
            by_path[path] = {"path": list(path), "tags": []}
            sections.append(by_path[path])
        return by_path[path]

    for raw in body.replace("\r", "").split("\n"):
        line = raw.strip()
        if line.lower().startswith("[expand=table of contents") or line.lower() == "[expand]table of contents":
            in_toc = True
        if in_toc:
            if "[/expand]" in line.lower():
                in_toc = False
            continue
        m = _HEADING.match(line)
        if m:
            level, title = int(m.group(1)), _clean_heading(m.group(2))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            skipping = any(SKIP_SECTIONS.match(t) for _, t in stack)
            continue
        for g in _GROUP_LINK.finditer(line):
            groups.append(page_name(g.group(1)))
        if skipping:
            continue
        cells = []
        if line.startswith("*"):
            cells = [line.lstrip("*")]
        elif re.search(r"\[t[dh]\]", line, re.I):
            cells = re.split(r"\[/?t[dh]\]", line, flags=re.I)
        for cell in cells:
            cell = re.sub(r"!(?:post|asset)\s*#\d+:?", "", cell).strip()
            cell = re.sub(r"^(?:\[/?[bius]\]|\(|\s)+", "", cell)  # [b], an opening bracket
            if not cell.startswith("[["):
                continue  # a sentence that mentions tags, not a listed tag
            if re.match(r"\[\[[^\]]*\]\]\s*(->|→|\+|=)", cell):
                continue  # an example ([[penis]] -> [[1boy]], [[1girl]] + [[solo]]), not a listed tag
            for link in _LINK.finditer(cell):
                target = link.group(1).strip()
                if _NOT_A_TAG.match(target):
                    continue  # another group, or a help page (tags like :d and re:zero are fine)
                name = danbooru.booru_name(target)
                if name:
                    sec = section(tuple(t for _, t in stack))
                    if name not in sec["tags"]:
                        sec["tags"].append(name)
                break  # one tag per bullet / cell
    return {"sections": [s for s in sections if s["tags"]], "see_also": list(dict.fromkeys(groups))}


# ---- saved pages ---------------------------------------------------------------------------------
# Saved with the other Danbooru answers (danbooru_links): the index as a list of groups, each group
# page as its parsed sections. A page Danbooru doesn't have is saved as None.
INDEX_KIND, GROUP_KIND = "taggroup_index", "taggroup"


def saved_index() -> list[dict]:
    return danbooru.links(INDEX_KIND, [INDEX_PAGE]).get(INDEX_PAGE) or []


def saved_groups(pages: list[str]) -> dict[str, dict]:
    return {p: g for p, g in danbooru.links(GROUP_KIND, pages).items() if g}


def _to_fetch(force: bool = False) -> tuple[bool, list[str]]:
    """Whether the index needs fetching, and which group pages do (of the saved index)."""
    index_due = bool(danbooru.links_to_fetch(INDEX_KIND, [INDEX_PAGE], force))
    pages = [g["page"] for g in saved_index()]
    return index_due, danbooru.links_to_fetch(GROUP_KIND, pages, force)


# ---- fetching in the background ---------------------------------------------------------------
_job = {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0}
_job_lock = threading.Lock()
RETRY_AFTER_ERROR = 60


def _step(total: int | None = None) -> None:
    with _job_lock:
        if total is not None:
            _job["total"] = max(_job["total"], total)
        else:
            _job["done"] += 1


def _run(client: StashClient, force: bool) -> None:
    from . import hierarchy  # (imports this module)
    try:
        if force:
            db.age_links(INDEX_KIND)
            db.age_links(GROUP_KIND)
        index_due, pages = _to_fetch()
        _step(int(index_due) + len(pages))
        if index_due:
            body = danbooru.wiki_source(INDEX_PAGE)
            db.put_links(INDEX_KIND, {INDEX_PAGE: parse_index(body) if body else []})
            _step()
            index_due, pages = _to_fetch()
            _step(_job["done"] + len(pages))
        for page in pages:
            body = danbooru.wiki_source(page)
            db.put_links(GROUP_KIND, {page: parse_group(body) if body is not None else None})
            _step()
        # Old names of the user's tags, so a tag still called by one is found (shared with implications).
        prefix = get_settings().tag_prefix
        keys = list(dict.fromkeys(k for t in client.tags_with_links() for k in hierarchy.tag_keys(t, prefix)))
        todo = danbooru.links_to_fetch(hierarchy.RENAMES, keys)
        if todo:
            _step(_job["done"] + -(-len(todo) // danbooru.LINKS_BATCH))
            danbooru.fetch_links(hierarchy.RENAMES, todo, _step)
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
    """Whether every tag group page is saved ("ready"), and the progress of fetching the rest,
    which is started here when needed."""
    with _job_lock:
        if _job["running"]:
            return {"ready": False, **_public()}
    index_due, pages = _to_fetch()
    missing = force or index_due or bool(pages)
    with _job_lock:
        if missing and start and not _job["running"] and (
                force or time.time() - _job["failed_at"] > RETRY_AFTER_ERROR):
            _job.update(running=True, done=0, total=0, error=None)
            threading.Thread(target=_run, args=(client, force), daemon=True, name="taggroups-fetch").start()
        return {"ready": not missing, **_public()}


def _public() -> dict:
    return {k: _job[k] for k in ("running", "done", "total", "error")}


# ---- the suggestions ---------------------------------------------------------------------------
def _alias_owners(tags: list[dict]) -> dict[str, dict]:
    """"tag group:..." alias (lower-cased) -> the Stash tag holding it."""
    return {a.lower(): t for t in tags for a in t["aliases"] if a.lower().startswith(ALIAS_PREFIX)}


def _match_title(title: str, index: dict[str, dict]) -> dict | None:
    """A user's tag named like a group or heading: "Hair styles" finds Hair Style, "Ponytails" Ponytail."""
    key = danbooru.booru_name(title)
    for k in (key, key[:-1] if key.endswith("s") else None, key[:-2] if key.endswith("es") else None):
        if k and k in index:
            return index[k]
    return None


def _ref(t: dict | None) -> dict | None:
    return {"id": t["id"], "name": t["name"]} if t else None


def build(client: StashClient, s: Settings | None = None) -> dict:
    """The tag groups holding any of the user's tags, each as a tree of its headings (nodes), most
    images still to place first. A node's parent tag is the one holding its alias ("mapped"), else
    one named like it ("suggested"); "own" says whether it gets a parent tag by default, or its tags
    go to the node above."""
    from .hierarchy import _ancestors, name_index
    s = s or get_settings()
    tags = client.tags_with_links()
    by_id = {t["id"]: t for t in tags}
    index = name_index(tags, s)
    owners = _alias_owners(tags)
    ancestors = _ancestors({t["id"]: t["parents"] for t in tags})
    skips = db.hierarchy_skips()
    unticked = db.hierarchy_unticked()
    listed = saved_index()
    pages = saved_groups([g["page"] for g in listed])

    # Which groups each of the user's tags is listed in (for "also in").
    in_groups: dict[str, list[str]] = {}
    for g in listed:
        for sec in (pages.get(g["page"]) or {}).get("sections", []):
            for key in sec["tags"]:
                t = index.get(key)
                if t and g["title"] not in in_groups.setdefault(t["id"], []):
                    in_groups[t["id"]].append(g["title"])

    out = []
    for g in listed:
        page = pages.get(g["page"])
        if not page:
            continue
        alias = alias_for(g["page"])
        mapped = owners.get(alias.lower())
        target = mapped or _match_title(g["title"], index)
        nodes: dict[tuple, dict] = {}
        placed: set[str] = set()
        for sec in page["sections"]:
            path = tuple(sec["path"])
            for depth in range(len(path) + 1):
                sub = path[:depth]
                if sub not in nodes:
                    a = alias_for(g["page"], sub)
                    m = owners.get(a.lower()) if sub else None
                    nodes[sub] = {"path": list(sub), "title": sub[-1] if sub else g["title"], "depth": depth,
                                  "alias": a, "mapped": _ref(m),
                                  "suggested": None if (m or not sub) else _ref(_match_title(sub[-1], index)),
                                  "tags": [], "count": 0}
            node = nodes[path]
            own_parent = (node["mapped"] or node["suggested"] or {}).get("id")
            for key in sec["tags"]:
                t = index.get(key)
                if not t or t["id"] in placed or (target and t["id"] == target["id"]) or t["id"] == own_parent:
                    continue
                placed.add(t["id"])
                node["tags"].append({
                    "id": t["id"], "name": t["name"], "images": t["images"], "from": key,
                    "linked": bool(target) and target["id"] in ancestors(t["id"]),
                    "under": [by_id[p]["name"] for p in t["parents"] if p in by_id],
                    "also_in": [x for x in in_groups.get(t["id"], []) if x != g["title"]],
                    "unticked": (g["page"], t["id"]) in unticked})
                for depth in range(len(path) + 1):
                    nodes[path[:depth]]["count"] += 1
        if not placed:
            continue
        tree = [n for p, n in nodes.items() if p and n["count"]]
        for n in tree:
            n["tags"].sort(key=lambda c: (c["linked"], -c["images"], c["name"].lower()))
            # A heading gets a parent tag of its own when it's already mapped or named like one of
            # the user's tags, or holds at least two of them directly; otherwise its tags go up.
            n["own"] = bool(n["mapped"] or n["suggested"] or len(n["tags"]) >= 2)
        kids = [c for n in [nodes[()]] + tree for c in n["tags"]]
        todo = [c for c in kids if not c["linked"] and not c["unticked"]]
        out.append({
            "key": g["page"], "page": g["page"], "title": g["title"], "category": g["category"],
            "name": g["title"][:1].upper() + g["title"][1:],
            "alias": alias, "mapped": _ref(mapped), "suggested": None if mapped else _ref(target),
            "skipped": g["page"] in skips, "top": nodes[()]["tags"], "nodes": tree,
            "total": len(kids), "todo": len(todo), "score": sum(c["images"] for c in todo), "done": not todo})
    out.sort(key=lambda g: (g["skipped"] or g["done"], -g["score"], g["title"]))
    return {"groups": out,
            "todo": sum(1 for g in out if not g["done"] and not g["skipped"]),
            "skipped": sum(1 for g in out if g["skipped"]),
            "done": sum(1 for g in out if g["done"] and not g["skipped"]),
            "groups_listed": len(listed)}


# ---- applying ---------------------------------------------------------------------------------
def _claim(client: StashClient, tags: dict[str, dict], alias: str, target: dict) -> dict:
    """Make target ({id} or {name} of a new tag) the one holding alias, moving it from any other
    tag. Returns {id, name, created}."""
    created = False
    if target.get("id"):
        if target["id"] not in tags:
            raise StashError(f"Tag {target['id']} no longer exists")
        tag = tags[target["id"]]
    else:
        name = (target.get("name") or "").strip()
        if not name:
            raise StashError("A new parent tag needs a name")
        found = client.lookup_tag(name)
        if found and found["id"] in tags:
            tag = tags[found["id"]]
        else:
            new = client.create_tag(name)
            tag = tags[new["id"]] = {"id": new["id"], "name": new["name"], "aliases": [], "parents": [], "children": []}
            created = True
    for other in tags.values():
        if other["id"] != tag["id"] and alias.lower() in (a.lower() for a in other["aliases"]):
            client.remove_tag_alias(other["id"], alias)
            other["aliases"] = [a for a in other["aliases"] if a.lower() != alias.lower()]
    if alias.lower() not in (a.lower() for a in tag["aliases"]):
        client.add_tag_alias(tag["id"], alias)
        tag["aliases"] = tag["aliases"] + [alias]
    return {"id": tag["id"], "name": tag["name"], "created": created}


def apply(client: StashClient, page: str, group: dict, nodes: list[dict], placements: list[dict],
          unticked_ids: list[str]) -> dict:
    """Map the group (and the headings given their own parent) onto Stash tags through their
    aliases, put each heading's parent under the one above it, and each ticked tag under its
    heading's parent. group / nodes[i] are {id} or {name}; nodes[i] also has path. placements are
    [{id, path}]: the ticked tags and the heading each is listed under. Links that would make a
    loop are left out."""
    from .hierarchy import _ancestors
    db.set_hierarchy_unticked(page, [p["id"] for p in placements], unticked_ids)
    if not placements:
        return {"parent": None, "created": [], "added": 0, "left_out": []}
    tags = {t["id"]: t for t in client.tags_with_links()}
    parents = {tid: list(t["parents"]) for tid, t in tags.items()}
    created: list[str] = []
    added, left_out = 0, []

    def link(child: str, parent: str) -> None:
        nonlocal added
        if child == parent or child in _ancestors(parents)(parent):
            left_out.append({"id": child, "name": tags[child]["name"], "reason": f"is above {tags[parent]['name']}"})
            return
        if parent in parents.get(child, []):
            return
        client.add_tag_parent(child, parent)
        parents.setdefault(child, []).append(parent)
        added += 1

    top = _claim(client, tags, alias_for(page), group)
    parents.setdefault(top["id"], [])
    if top["created"]:
        created.append(top["name"])
    own = {tuple(n["path"]): n for n in nodes if n.get("path")}
    used = {tuple(p["path"][:d]) for p in placements for d in range(1, len(p["path"]) + 1)}
    tag_of: dict[tuple, str] = {(): top["id"]}

    def parent_of(path: tuple) -> str:
        """The parent tag for tags listed under path: its own, or the nearest one above."""
        while path not in tag_of:
            path = path[:-1]
        return tag_of[path]

    for path in sorted(own, key=len):  # outer headings first, so each goes under the one above
        if path not in used:
            continue
        above = parent_of(path[:-1])
        n = _claim(client, tags, alias_for(page, path), own[path])
        parents.setdefault(n["id"], [])
        if n["created"]:
            created.append(n["name"])
        tag_of[path] = n["id"]
        if n["id"] != above:
            link(n["id"], above)
    for p in placements:
        if p["id"] not in tags:
            left_out.append({"id": p["id"], "reason": "no longer exists"})
            continue
        target = parent_of(tuple(p["path"]))
        if p["id"] != target:
            link(p["id"], target)
    return {"parent": {"id": top["id"], "name": top["name"]}, "created": created, "added": added,
            "left_out": left_out}


# ---- new tags: under their group's parent ------------------------------------------------------
def with_group_parents(client: StashClient, key: str, parents: list[str] | None,
                       s: Settings | None = None) -> list[str] | None:
    """parents for a tag about to be created, plus its tag groups' parent tags when the setting is
    on. Never fails the creation: if the lookup goes wrong, the tag is created without them."""
    s = s or get_settings()
    if not s.place_new_tags_in_groups or not key:
        return parents
    try:
        extra = parents_for_new(client, key)
    except Exception:  # noqa: BLE001 - placing is a nicety; creating the tag matters
        return parents
    return list(dict.fromkeys((parents or []) + extra)) or None


def parents_for_new(client: StashClient, key: str) -> list[str]:
    """For a tag about to be created (Danbooru name key): the parent tags of the groups listing it,
    as mapped by their aliases: the deepest heading with a parent tag, else the group's."""
    owners = {k: v for k, v in client.tag_index().items() if k.startswith(ALIAS_PREFIX)}
    if not owners:
        return []
    listed = saved_index()
    out: list[str] = []
    for page, group in saved_groups([g["page"] for g in listed]).items():
        for sec in group["sections"]:
            if key not in sec["tags"]:
                continue
            path = list(sec["path"])
            while True:
                t = owners.get(alias_for(page, path).lower())
                if t:
                    if t["id"] not in out:
                        out.append(t["id"])
                    break
                if not path:
                    break
                path.pop()
            break
    return out
