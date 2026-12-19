"""Shared fixtures.

Every test gets its own SQLite database and config.json (in tmp_path), no network access
(Danbooru lookups are stubbed), and a fresh batch runner. `stash` is an in-memory Stash:
a StashClient whose GraphQL calls are answered from dicts, so the client's own lookup and
caching code is what gets tested.
"""
from __future__ import annotations

import copy
import random
import re
import threading
from unittest import mock

import httpx
import pytest

from collections import OrderedDict

from app import batch, config, danbooru, dashboard, db, duplicates, gallerytags, hierarchy, library, missing, pending, taggers, taggroups
from app import stash as stash_module
from app.config import Settings
from app.stash import StashClient, StashError

REAL_SERIES_FOR = danbooru.series_for
REAL_WIKI = danbooru.wiki


# ---- isolation ------------------------------------------------------------------------
class _NoNetwork:
    def get(self, *a, **k):
        raise httpx.ConnectError("network disabled in tests")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("STASH_URL", raising=False)
    monkeypatch.delenv("STASH_API_KEY", raising=False)
    monkeypatch.delenv("STASH_PUBLIC_URL", raising=False)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_local", threading.local())
    monkeypatch.setattr(db, "_initialised", False)
    monkeypatch.setattr(danbooru, "_http", _NoNetwork())
    monkeypatch.setattr(danbooru, "_migrated", True)
    # Danbooru answers come from SERIES / WIKI, which tests fill in.
    monkeypatch.setattr(danbooru, "series_for", lambda c: SERIES.get(c, []))
    monkeypatch.setattr(danbooru, "wiki", lambda n: WIKI.get(n))
    SERIES.clear()
    WIKI.clear()
    monkeypatch.setattr(batch, "runner", batch.Runner())
    monkeypatch.setattr(missing, "_cache", {})
    monkeypatch.setattr(hierarchy, "_job", {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0})
    monkeypatch.setattr(danbooru, "_renames_cache", {"at": 0.0, "new": {}, "old": {}})
    monkeypatch.setattr(gallerytags, "_tree", None)
    monkeypatch.setattr(duplicates, "_job", {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0})
    monkeypatch.setattr(taggroups, "_job", {"running": False, "done": 0, "total": 0, "error": None, "failed_at": 0.0})
    monkeypatch.setattr(dashboard, "_cache", {})
    # Nothing shared or kept between calls (tests change the fake Stash directly), unless a test
    # turns it on.
    monkeypatch.setattr(dashboard, "_cards", {})
    monkeypatch.setattr(dashboard, "CARD_SECONDS", 0)
    monkeypatch.setattr(stash_module, "_links", {})
    monkeypatch.setattr(stash_module, "TAGS_SECONDS", 0)
    monkeypatch.setattr(library, "_ids_cache", OrderedDict())
    monkeypatch.setattr(library, "_o_totals", None)
    monkeypatch.setattr(pending, "_cache", {"version": None, "by_gallery": {}})
    yield
    c = getattr(db._local, "conn", None)
    if c is not None:
        c.close()


SERIES: dict[str, list[dict]] = {}
WIKI: dict[str, dict] = {}


@pytest.fixture
def settings():
    """Change settings for one test: settings(threshold=0.5, marker_tag="AI")."""
    def apply(**changes) -> Settings:
        return config.save_settings(changes)
    return apply


# ---- fake Stash -------------------------------------------------------------------------
def make_image(image_id, tags=(), performers=(), md5=None, clip=False, rating100=None, galleries=()) -> dict:
    """An image as the fake Stash stores it (tags/performers by id)."""
    return {
        "id": str(image_id), "title": "", "organized": False, "rating100": rating100,
        "tag_ids": list(tags), "performer_ids": list(performers), "gallery_ids": [str(g) for g in galleries],
        "file": {"__typename": "VideoFile" if clip else "ImageFile", "path": f"/lib/{image_id}.png",
                 "width": 100, "height": 100, "size": 1000, "mod_time": "2026-01-01",
                 "fingerprints": [{"type": "md5", "value": md5 or f"md5-{image_id}"}]},
    }


class FakeStash(StashClient):
    def __init__(self, s: Settings | None = None):
        # No HTTP: every call is answered by gql() below (and building a real client's SSL
        # context costs ~0.2 s per test).
        with mock.patch.object(stash_module.httpx, "Client", lambda **kw: None):
            super().__init__(s or Settings())
        self.tags: dict[str, dict] = {}
        self.performers: dict[str, dict] = {}
        self.images: dict[str, dict] = {}
        self._next = 1000
        self.calls: list[str] = []          # mutation names, in order
        self.fail_writes = 0                 # fail the next N bulkImageUpdate calls
        self.counted = 0                     # findImages queries that asked for the total
        self.libraries: list[dict] = []      # [{"path", "excludeImage"}] as in Stash's settings
        self.folders: dict[str, list[str]] = {}  # folder -> subfolders, for the directory query
        self.lock = threading.Lock()

    def close(self):  # shared by every client the app opens in a test
        pass

    # -- seeding --
    def _id(self) -> str:
        self._next += 1
        return str(self._next)

    def _changed_outside_the_app(self):
        """Seeding stands in for edits made in Stash itself: drop the client's cached indexes
        (each real job opens its own client, so it would see them)."""
        self._tag_index = self._perf_index = None

    def add_tag(self, name, aliases=(), tag_id=None, _seed=True) -> str:
        if _seed:
            self._changed_outside_the_app()
        tag_id = tag_id or self._id()
        self.tags[tag_id] = {"id": tag_id, "name": name, "aliases": list(aliases), "parent_ids": [], "description": None,
                             "image": None}
        return tag_id

    def add_performer(self, name, disambiguation="", aliases=(), perf_id=None, _seed=True) -> str:
        if _seed:
            self._changed_outside_the_app()
        perf_id = perf_id or self._id()
        self.performers[perf_id] = {"id": perf_id, "name": name, "disambiguation": disambiguation,
                                    "alias_list": list(aliases), "details": None, "image": None}
        return perf_id

    def add_image(self, image_id, **kw) -> str:
        img = make_image(image_id, **kw)
        self.images[img["id"]] = img
        return img["id"]

    def tag_names(self, image_id) -> set[str]:
        return {self.tags[t]["name"] for t in self.images[str(image_id)]["tag_ids"]}

    def performer_names(self, image_id) -> set[str]:
        return {self.performers[p]["name"] for p in self.images[str(image_id)]["performer_ids"]}

    def tag_id(self, name) -> str | None:
        return next((t["id"] for t in self.tags.values() if t["name"].lower() == name.lower()), None)

    # -- rendering --
    def _details(self, kind: str, e: dict) -> dict:
        """A tag or performer as the Tag details page reads it."""
        field = "tag_ids" if kind == "tag" else "performer_ids"
        out = {k: v for k, v in e.items() if k not in ("image", "parent_ids", "tag_ids")}
        out["image_count"] = sum(e["id"] in im[field] for im in self.images.values())
        out["image_path"] = f"http://stash/{kind}/{e['id']}/image?t=7" + ("" if e["image"] else "&default=true")
        if kind == "tag":
            out["parents"] = [{"id": p, "name": self.tags[p]["name"]} for p in e["parent_ids"] if p in self.tags]
            out["children"] = [{"id": o["id"], "name": o["name"]} for o in self.tags.values() if e["id"] in o["parent_ids"]]
        else:
            out["tags"] = [{"id": t} for t in e.get("tag_ids") or []]
        return out

    def _render(self, img: dict) -> dict:
        return {
            "id": img["id"], "title": img["title"], "organized": img["organized"], "rating100": img["rating100"],
            "paths": {"thumbnail": f"http://stash/image/{img['id']}/thumbnail", "image": f"http://stash/image/{img['id']}"},
            "tags": [{"id": t, "name": self.tags[t]["name"]} for t in img["tag_ids"]],
            "performers": [{"id": p, "name": self.performers[p]["name"],
                            "disambiguation": self.performers[p]["disambiguation"]} for p in img["performer_ids"]],
            "visual_files": [copy.deepcopy(img["file"])],
            "galleries": [{"id": g} for g in img.get("gallery_ids") or []],
        }

    def _filtered(self, f: dict, i: dict) -> list[dict]:
        out = sorted(self.images.values(), key=lambda im: int(im["id"]))
        if "tag_count" in i:
            out = [im for im in out if len(im["tag_ids"]) == i["tag_count"]["value"]]
        if "organized" in i:
            out = [im for im in out if im["organized"] == i["organized"]]
        if "performer_count" in i:
            out = [im for im in out if len(im["performer_ids"]) == i["performer_count"]["value"]]
        if "galleries" in i:
            out = [im for im in out if set(i["galleries"]["value"]) & set(im.get("gallery_ids") or [])]
        for key, field in (("tags", "tag_ids"), ("performers", "performer_ids")):
            if key in i:
                wanted = set(i[key]["value"])
                keep = i[key].get("modifier") == "INCLUDES"  # else EXCLUDES
                out = [im for im in out if bool(wanted & set(im[field])) == keep]
        if "id" in i:
            if i["id"]["modifier"] == "BETWEEN":
                out = [im for im in out if i["id"]["value"] <= int(im["id"]) <= i["id"]["value2"]]
            else:
                out = [im for im in out if int(im["id"]) > i["id"]["value"]]
        if f.get("direction") == "DESC":
            out.reverse()
        if str(f.get("sort", "")).startswith("random_"):  # Stash's seeded random order
            random.Random(f["sort"]).shuffle(out)
        return out

    # -- GraphQL --
    def gql(self, query: str, variables: dict | None = None) -> dict:  # noqa: C901 - a dispatcher
        v = variables or {}
        if stash_module._STRUCTURE_CHANGE.match(query):  # (as the real client does)
            stash_module._generation[0] += 1
        with self.lock:
            if "bulkImageUpdate" in query:
                self.calls.append("bulkImageUpdate")
                if self.fail_writes:
                    self.fail_writes -= 1
                    raise StashError("database is locked")
                inp = v["i"]
                for image_id in inp["ids"]:
                    img = self.images.get(image_id)
                    if img is None:
                        raise StashError(f"image {image_id} not found")
                    for field, key in (("tag_ids", "tag_ids"), ("performer_ids", "performer_ids")):
                        if key in inp:
                            ids, mode = inp[key]["ids"], inp[key]["mode"]
                            if mode == "ADD":
                                img[field] += [x for x in ids if x not in img[field]]
                            elif mode == "REMOVE":
                                img[field] = [x for x in img[field] if x not in ids]
                    if "organized" in inp:
                        img["organized"] = inp["organized"]
                    if "rating100" in inp:
                        img["rating100"] = inp["rating100"]
                return {"bulkImageUpdate": [self._render(self.images[x]) for x in inp["ids"]]}
            if "imageUpdate" in query:
                self.calls.append("imageUpdate")
                self.images[v["i"]["id"]]["rating100"] = v["i"]["rating100"]
                return {"imageUpdate": {"id": v["i"]["id"]}}
            if "tagsMerge" in query or "performerMerge" in query:
                # As Stash v0.32 does it: uses move to the destination and the sources are deleted.
                # A merged tag's names become aliases, but its parents and children are lost; a
                # merged performer's name and aliases are lost too.
                op = "tagsMerge" if "tagsMerge" in query else "performerMerge"
                self.calls.append(op)
                inp = v["i"]
                store, field = (self.tags, "tag_ids") if op == "tagsMerge" else (self.performers, "performer_ids")
                dest = store[inp["destination"]]
                for src_id in inp["source"]:
                    src = store.pop(src_id)
                    if op == "tagsMerge":
                        dest["aliases"] = list(dict.fromkeys(dest["aliases"] + [src["name"]] + src["aliases"]))
                        for o in self.tags.values():
                            o["parent_ids"] = [p for p in o["parent_ids"] if p != src_id]
                    for im in self.images.values():
                        if src_id in im[field]:
                            im[field] = list(dict.fromkeys(dest["id"] if x == src_id else x for x in im[field]))
                return {op: {"id": dest["id"]}}
            if "tagCreate" in query:
                self.calls.append("tagCreate")
                inp = v["i"]
                if self.tag_id(inp["name"]):
                    raise StashError(f"tag with name '{inp['name']}' already exists")
                tag_id = self.add_tag(inp["name"], _seed=False)
                self.tags[tag_id]["parent_ids"] = inp.get("parent_ids") or []
                self.tags[tag_id]["description"] = inp.get("description")
                return {"tagCreate": {"id": tag_id, "name": inp["name"]}}
            if "performerCreate" in query:
                self.calls.append("performerCreate")
                inp = v["i"]
                pid = self.add_performer(inp["name"], inp.get("disambiguation", ""), inp.get("alias_list") or [],
                                         _seed=False)
                return {"performerCreate": dict(self.performers[pid])}
            if "tagUpdate" in query or "performerUpdate" in query:
                op = "tagUpdate" if "tagUpdate" in query else "performerUpdate"
                self.calls.append(op)
                inp = v["i"]
                entry = (self.tags if op == "tagUpdate" else self.performers)[inp["id"]]
                for key in ("name", "disambiguation", "aliases", "alias_list", "description", "details", "image",
                            "parent_ids", "tag_ids"):
                    if key in inp:
                        entry[key] = list(inp[key]) if key == "parent_ids" else inp[key]
                return {op: {"id": inp["id"]}}
            if "tag_filter:" in query or "performer_filter:" in query:  # the Tag details list
                kind = "tag" if "tag_filter:" in query else "performer"
                text = "description" if kind == "tag" else "details"
                f, w = v["f"], v["w"]
                rows = [self._details(kind, e) for e in (self.tags if kind == "tag" else self.performers).values()]
                no_text = lambda e: not e[text]  # noqa: E731
                no_image = lambda e: "default=true" in e["image_path"]  # noqa: E731
                if "OR" in w:
                    rows = [e for e in rows if no_text(e) or no_image(e)]
                elif "is_missing" in w:
                    rows = [e for e in rows if no_image(e)]
                else:
                    rows = [e for e in rows if no_text(e)]
                if f.get("q"):
                    rows = [e for e in rows if f["q"].lower() in e["name"].lower()]
                rows.sort(key=lambda e: -e["image_count"])
                many, one = ("findTags", "tags") if kind == "tag" else ("findPerformers", "performers")
                if f["per_page"] >= 0:  # -1: all of them
                    start = (f["page"] - 1) * f["per_page"]
                    rows_shown = rows[start:start + f["per_page"]]
                else:
                    rows_shown = rows
                return {many: {"count": len(rows), one: rows_shown}}
            if ("findTag(" in query or "findPerformer(" in query) and "image_path" in query:
                kind = "tag" if "findTag(" in query else "performer"
                e = (self.tags if kind == "tag" else self.performers).get(v["id"])
                return {"findTag" if kind == "tag" else "findPerformer": self._details(kind, e) if e else None}
            if "tagDestroy" in query:
                self.calls.append("tagDestroy")
                self.tags.pop(v["id"], None)
                return {"tagDestroy": True}
            if "performerDestroy" in query:
                self.calls.append("performerDestroy")
                self.performers.pop(v["id"], None)
                return {"performerDestroy": True}
            if "findTags" in query and "children {" in query:  # every tag with its links (Tag hierarchy)
                return {"findTags": {"tags": [self._details("tag", t) for t in self.tags.values()]}}
            if "findTag(" in query and "parents {" in query:
                t = self.tags.get(v["id"])
                return {"findTag": {"id": t["id"], "parents": [{"id": p} for p in t["parent_ids"]]} if t else None}
            if "findTags" in query:
                return {"findTags": {"tags": [{"id": t["id"], "name": t["name"], "aliases": t["aliases"]}
                                              for t in self.tags.values()]}}
            if "findPerformers" in query and "image_path" in query:
                return {"findPerformers": {"performers": [self._details("performer", p) for p in self.performers.values()]}}
            if "findPerformers" in query:
                return {"findPerformers": {"performers": [dict(p) for p in self.performers.values()]}}
            if "findTag(" in query:
                t = self.tags.get(v["id"])
                if t is None:
                    return {"findTag": None}
                if "image_count" in query:
                    used = sum(t["id"] in im["tag_ids"] for im in self.images.values())
                    children = sum(t["id"] in o["parent_ids"] for o in self.tags.values())
                    return {"findTag": {"scene_count": 0, "scene_marker_count": 0, "image_count": used,
                                        "gallery_count": 0, "performer_count": 0, "studio_count": 0,
                                        "group_count": 0, "child_count": children}}
                return {"findTag": {**t, "image_path": None}}
            if "findPerformer(" in query:
                p = self.performers.get(v["id"])
                if p is None:
                    return {"findPerformer": None}
                if "image_count" in query:
                    used = sum(p["id"] in im["performer_ids"] for im in self.images.values())
                    return {"findPerformer": {"scene_count": 0, "image_count": used, "gallery_count": 0,
                                              "group_count": 0}}
                return {"findPerformer": {**p, "details": None, "image_path": None}}
            if re.match(r"query\(\$i0: ID!", query):  # existing_images: findImage per id, null if gone
                return {f"a{n}": ({"id": v[f"i{n}"]} if v[f"i{n}"] in self.images else None)
                        for n in range(len(v))}
            if "findImage(" in query:
                img = self.images.get(v["id"])
                return {"findImage": self._render(img) if img else None}
            if "findImages(ids:" in query:
                for x in v["ids"]:  # (as Stash: one missing id fails the whole request)
                    if x not in self.images:
                        raise StashError(f"image with id {x} not found")
                return {"findImages": {"images": [self._render(self.images[x]) for x in v["ids"]]}}
            if "findImages(filter:" in query:
                f, i = v.get("f") or {}, v.get("i") or {}
                found = self._filtered(f, i)
                per_page, page = f.get("per_page", 25), f.get("page", 1)
                chunk = found if per_page == -1 else found[(page - 1) * per_page: page * per_page]
                out = {"images": [self._render(im) for im in chunk]}
                if re.search(r"\bcount\b", query):  # only when asked: counting is what's slow in Stash
                    self.counted += 1
                    out["count"] = len(found)
                return {"findImages": out}
            if "configuration" in query:
                return {"configuration": {"general": {"stashes": [dict(x) for x in self.libraries]}}}
            if "directory(" in query:
                path = v["p"]
                if path not in self.folders:
                    raise StashError(f"open {path}: The system cannot find the file specified.")
                return {"directory": {"path": path, "parent": path.rsplit("\\", 1)[0] if "\\" in path else None,
                                      "directories": list(self.folders[path])}}
            if "version" in query:
                return {"version": {"version": "v0.0.0-fake"}}
        raise AssertionError(f"FakeStash does not understand: {query[:120]}")


@pytest.fixture
def stash(monkeypatch) -> FakeStash:
    """A fake Stash that every part of the app talks to."""
    fake = FakeStash()
    monkeypatch.setattr(batch, "StashClient", lambda s: fake)
    monkeypatch.setattr("app.main.stash", lambda: fake)
    return fake


# ---- fake tagger ------------------------------------------------------------------------
class FakeTagger:
    device = "CPU (fake)"


@pytest.fixture
def model(monkeypatch):
    """Predictions per image id: model.preds["5"] = [pred("long_hair", 0.9)].
    "Downloads" read the image id; ids in model.broken fail to download."""
    class Model:
        preds: dict[str, list[dict]] = {}
        broken: set[str] = set()
        downloads: list[str] = []

    m = Model()
    m.preds, m.broken, m.downloads = {}, set(), []

    def fetch_still(client, img):
        m.downloads.append(img["id"])
        if img["id"] in m.broken:
            raise OSError("cannot identify image file")
        return img["id"].encode()

    monkeypatch.setattr(taggers, "get_tagger", lambda key: FakeTagger())
    monkeypatch.setattr(taggers, "predict_bytes", lambda key, data: m.preds.get(data.decode(), []))
    monkeypatch.setattr(taggers, "preprocess_bytes", lambda tagger, data: data.decode())
    monkeypatch.setattr(taggers, "predict_arrays", lambda tagger, arrays: [m.preds.get(a, []) for a in arrays])
    monkeypatch.setattr(batch.media, "fetch_still", fetch_still)
    return m


def pred(name: str, score: float, category: str = "general") -> dict:
    return {"name": name, "category": category, "score": score}
