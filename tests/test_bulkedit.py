"""Editing many galleries at once (app/bulkedit.py): add and take off tags and performers, set or
clear the studio and rating, favorite and organized, and Undo."""
import re

import pytest
from fastapi.testclient import TestClient

from app import autorate, bulkedit, db, library, main

TAGS = {"1": "Maid", "2": "Beach", "9": "Favorite"}
PERFORMERS = {"5": "Rem", "6": "Ram"}
STUDIOS = {"7": "Circle A", "8": "Circle B"}


class FakeStash:
    def __init__(self):
        self.g = {
            "10": {"tags": ["1"], "performers": ["5"], "studio": "7", "rating100": 80, "organized": False},
            "11": {"tags": ["1", "2"], "performers": [], "studio": None, "rating100": None, "organized": True},
            "12": {"tags": [], "performers": ["5", "6"], "studio": "8", "rating100": 40, "organized": False},
        }
        self.tags = dict(TAGS)
        self.calls = []

    def lookup_tag(self, name):
        return next(({"id": i, "name": n} for i, n in self.tags.items() if n.lower() == name.lower()), None)

    def create_tag(self, name):
        i = str(100 + len(self.tags))
        self.tags[i] = name
        return {"id": i, "name": name}

    def gql(self, q, v=None):
        v = v or {}
        if "findTags" in q:
            return {"findTags": {"tags": [{"id": i} for i, n in self.tags.items() if n == v["n"]]}}
        if "findGalleries" in q:
            return {"findGalleries": {"galleries": [{
                "id": i, "tags": [{"id": t, "name": self.tags[t]} for t in g["tags"]],
                "performers": [{"id": p, "name": PERFORMERS[p], "disambiguation": None} for p in g["performers"]],
                "studio": {"id": g["studio"], "name": STUDIOS[g["studio"]]} if g["studio"] else None,
                "rating100": g["rating100"], "organized": g["organized"]} for i, g in self.g.items() if i in v["ids"]]}}
        name = re.search(r"(\w+Update)\(", q).group(1)
        i = v["i"]
        self.calls.append((name, i))
        for gid in i["ids"] if name == "bulkGalleryUpdate" else [i["id"]]:
            g = self.g[gid]
            for field, key in (("tag_ids", "tags"), ("performer_ids", "performers")):
                if field in i:
                    x = i[field]
                    if isinstance(x, list):
                        g[key] = list(x)
                    elif x["mode"] == "ADD":
                        g[key] += [y for y in x["ids"] if y not in g[key]]
                    else:
                        g[key] = [y for y in g[key] if y not in x["ids"]]
            for field, key in (("studio_id", "studio"), ("rating100", "rating100"), ("organized", "organized")):
                if field in i:
                    g[key] = i[field]
        return {}


@pytest.fixture
def stash(monkeypatch):
    s = FakeStash()
    monkeypatch.setattr(main, "stash", lambda: s)
    monkeypatch.setattr(library, "_favorite", [0, None])
    db.conn().execute("DELETE FROM auto_ratings")
    return s


def test_summary_counts_what_they_have(stash):
    s = bulkedit.summary(stash, ["10", "11", "12"])
    assert s["count"] == 3
    assert [(t["name"], t["count"]) for t in s["tags"]] == [("Maid", 2), ("Beach", 1)]
    assert [(p["name"], p["count"]) for p in s["performers"]] == [("Rem", 2), ("Ram", 1)]
    assert (s["no_studio"], s["rated"], s["organized"], s["favorites"]) == (1, 2, 1, 0)


def test_add_take_off_set_and_undo(stash):
    autorate._own("galleries", "12", 40, {"votes": 3})          # 12's rating was the app's
    api = TestClient(main.app)
    r = api.post("/api/library/galleries/bulk/edit", json={"ids": ["10", "11", "12"], "changes": {
        "add_tags": [{"id": "2"}, {"name": "Kitchen"}], "remove_tags": ["1"], "remove_performers": ["5"],
        "studio": {"id": "7"}, "rating100": 90, "favorite": True, "organized": True}}).json()
    assert r["galleries"] == 3 and r["made"] == {"tags": [{"id": "103", "name": "Kitchen"}]}
    for g in stash.g.values():
        assert set(g["tags"]) == {"2", "103", "9"} and g["studio"] == "7" and g["rating100"] == 90 and g["organized"]
    assert stash.g["12"]["performers"] == ["6"] and stash.g["10"]["performers"] == []
    assert autorate.about("gallery", "12") is None                 # rated by hand now
    assert [c[0] for c in stash.calls] == ["bulkGalleryUpdate", "bulkGalleryUpdate"]   # (add, then take off)
    # Undo: each back as it was, and 12's rating the app's again.
    stash.calls.clear()
    assert api.post("/api/library/galleries/bulk/undo", json={"undo": r["undo"]}).json() == {"galleries": 3}
    assert stash.g["10"] == {"tags": ["1"], "performers": ["5"], "studio": "7", "rating100": 80, "organized": False}
    assert stash.g["11"] == {"tags": ["1", "2"], "performers": [], "studio": None, "rating100": None, "organized": True}
    assert stash.g["12"]["rating100"] == 40 and autorate.about("gallery", "12")["rating100"] == 40
    assert api.post("/api/library/galleries/bulk/undo", json={"undo": r["undo"]}).status_code == 410   # once


def test_clearing_goes_one_by_one_and_undo_touches_only_what_changed(stash):
    r = bulkedit.apply(stash, ["10", "11", "12"], {"studio": None, "rating100": None})
    assert all(g["studio"] is None and g["rating100"] is None for g in stash.g.values())
    assert [c[1]["id"] for c in stash.calls] == ["10", "12", "10", "12"]   # (only those that had one)
    stash.g["10"]["tags"] = ["2"]                                          # changed since, in another field
    bulkedit.undo(stash, r["undo"])
    assert stash.g["10"]["tags"] == ["2"] and stash.g["10"]["studio"] == "7" and stash.g["12"]["rating100"] == 40


def test_nothing_to_change_or_no_galleries(stash):
    with pytest.raises(ValueError):
        bulkedit.apply(stash, ["10"], {})
    with pytest.raises(ValueError):
        bulkedit.apply(stash, [], {"organized": True})
    assert TestClient(main.app).post("/api/library/galleries/bulk/edit", json={"ids": ["10"], "changes": {}}).status_code == 400
    assert stash.calls == []
