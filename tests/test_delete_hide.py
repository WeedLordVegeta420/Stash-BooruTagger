"""Deleting a tag or performer from its page and keeping it out of tagging (app/entityedit.py), and
offering removed tags to the never-copy lists (app/gallerytags.py)."""
import pytest
from fastapi.testclient import TestClient

from app import entityedit, gallerytags, main
from app.config import get_settings


class FakeStash:
    def __init__(self):
        self.tags = {"5": {"id": "5", "name": "Blonde Hair", "aliases": ["blonde_hair", "Yellow Hair"],
                           "image_count": 120, "gallery_count": 4, "performer_count": 1, "children": [{"id": "9"}]}}
        self.performers = {"7": {"id": "7", "name": "Rem", "disambiguation": None,
                                 "alias_list": ["rem_(re:zero)"], "image_count": 30, "gallery_count": 2}}
        self.tree = [{"id": "1", "name": "multiple girls", "children": [{"id": "2"}]},
                     {"id": "2", "name": "2girls", "children": []}]
        self.destroyed = []

    def close(self):
        pass

    def gql(self, q, v=None):
        v = v or {}
        if "findTag(" in q:
            return {"findTag": self.tags.get(v["id"])}
        if "findPerformer(" in q:
            return {"findPerformer": self.performers.get(v["id"])}
        if "tagDestroy" in q:
            self.destroyed.append(("tag", v["id"]))
            self.tags.pop(v["id"])
            return {"tagDestroy": True}
        if "performerDestroy" in q:
            self.destroyed.append(("performer", v["id"]))
            self.performers.pop(v["id"])
            return {"performerDestroy": True}
        if "findTags(filter: {per_page: -1})" in q:
            return {"findTags": {"tags": self.tree}}
        raise AssertionError(q)


@pytest.fixture
def fake(monkeypatch):
    f = FakeStash()
    monkeypatch.setattr(main, "stash", lambda: f)
    gallerytags.forget_tag_tree()
    return f


def test_deleting_a_tag_hides_its_names_first(fake, settings):
    settings(blacklist=["yellow_hair"])
    api = TestClient(main.app)
    p = api.get("/api/delete-hide/tag/5").json()
    assert (p["name"], p["images"], p["galleries"], p["children"]) == ("Blonde Hair", 120, 4, 1)
    assert p["names"] == [{"name": "blonde_hair", "hidden": False}, {"name": "yellow_hair", "hidden": True}]
    r = api.post("/api/delete-hide/tag/5", json={"hide": ["Blonde Hair", "yellow_hair"]}).json()
    assert r["hidden"] == ["blonde_hair"] and fake.destroyed == [("tag", "5")]
    assert get_settings().blacklist == ["yellow_hair", "blonde_hair"]
    assert api.get("/api/delete-hide/tag/5").status_code == 404


def test_deleting_a_performer_can_leave_never_suggest_alone(fake):
    api = TestClient(main.app)
    assert [n["name"] for n in api.get("/api/delete-hide/performer/7").json()["names"]] == ["rem", "rem_(re:zero)"]
    r = api.post("/api/delete-hide/performer/7", json={"hide": ["rem_(re:zero)"]}).json()
    assert r["hidden"] == ["rem_(re:zero)"] and fake.destroyed == [("performer", "7")]
    assert api.post("/api/delete-hide/performer/7", json={}).status_code == 404
    assert api.get("/api/delete-hide/studio/1").status_code == 400


def test_removed_tags_not_on_a_never_copy_list_are_offered(fake, settings):
    settings(gallery_never_copy=["Solo"], gallery_never_copy_tree=["Multiple_Girls"], performer_never_copy=[])
    api = TestClient(main.app)
    check = lambda kind, names: api.post("/api/never-copy/check", json={"kind": kind, "names": names}).json()["missing"]
    # Solo is listed, 2girls is a child of a tree tag: only Blonde Hair is missing for galleries and studios.
    assert check("galleries", ["solo", "2girls", "Blonde Hair"]) == ["Blonde Hair"]
    assert check("studios", ["solo", "Blonde Hair"]) == ["Blonde Hair"]
    assert check("performers", ["solo"]) == ["solo"]               # performers have their own lists
    assert api.post("/api/never-copy/add", json={"kind": "studios", "names": ["Blonde Hair", "solo"]}).json() == {"added": ["Blonde Hair"]}
    assert get_settings().gallery_never_copy == ["Solo", "Blonde Hair"]   # (galleries and studios share it)
    assert api.post("/api/never-copy/add", json={"kind": "performers", "names": ["Solo"]}).json() == {"added": ["Solo"]}
    assert get_settings().performer_never_copy == ["Solo"]
    assert api.post("/api/never-copy/check", json={"kind": "images", "names": []}).status_code == 400


def test_merge_from_a_page_looks_up_the_entries(fake):
    api = TestClient(main.app)
    got = api.get("/api/duplicates/entries", params={"kind": "tag", "ids": "5,404,5"}).json()
    assert got == [{"id": "5", "name": "Blonde Hair", "disambiguation": "", "aliases": ["blonde_hair", "Yellow Hair"], "images": 120}]
    got = api.get("/api/duplicates/entries", params={"kind": "performer", "ids": "7"}).json()
    assert got[0]["aliases"] == ["rem_(re:zero)"] and got[0]["images"] == 30
    assert api.get("/api/duplicates/entries", params={"kind": "studio", "ids": "1"}).status_code == 400
