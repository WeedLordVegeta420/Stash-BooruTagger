"""The Library's Images view and an image's own page."""
from collections import OrderedDict

import pytest
from fastapi.testclient import TestClient

from app import config, images, library
from app.main import app

FAV = "900"


def img(i, tags=(), o=0, path=None):
    return {"id": i, "title": "", "rating100": None, "o_counter": o, "paths": {"thumbnail": ""},
            "tags": [{"id": t, "name": "Favorite" if t == FAV else f"T{t}"} for t in tags],
            "visual_files": [{"__typename": "ImageFile", "path": path or f"/g/{i}.jpg", "width": 10, "height": 20}]}


class Images:
    """Stash's images, answering the queries the Images view sends (filters by tags as Stash does)."""

    def __init__(self, items):
        self.items = items
        self.asked = []

    def gql(self, query, v=None):
        v = v or {}
        if "findTags(" in query:  # the Favorite tag
            return {"findTags": {"tags": [{"id": FAV}]}}
        if "findImage(" in query:
            found = next((dict(i, galleries=[{"id": "g1", "title": "Book", "files": [], "folder": None}], studio=None,
                               performers=[], date=None, created_at=None, organized=False)
                          for i in self.items if i["id"] == v["id"]), None)
            return {"findImage": found}
        if "findImages(" in query and "galleries: {value: $g" in query:  # a gallery's pages
            return {"findImages": {"images": [{"id": i["id"], "visual_files": i["visual_files"]} for i in self.items]}}
        self.asked.append(v.get("i"))
        f = v.get("i") or {}
        out = [i for i in self.items if self._match(i, f)]
        if "count" in query and "images" not in query:
            return {"findImages": {"count": len(out)}}
        per = v["f"].get("per_page", 60)
        page = v["f"].get("page", 1)
        return {"findImages": {"images": out if per == -1 else out[(page - 1) * per: page * per]}}

    @staticmethod
    def _match(i, f):
        have = {t["id"] for t in i["tags"]}
        t = f.get("tags")
        if t:
            if t["value"]:
                ok = (have & set(t["value"])) if t["modifier"] == "INCLUDES" else set(t["value"]) <= have
                if not ok:
                    return False
            if have & set(t.get("excludes") or []):
                return False
        if "o_counter" in f and not i["o_counter"]:
            return False
        return True


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(library, "_favorite", [0.0, None])
    monkeypatch.setattr(library, "_pages_cache", OrderedDict())


LIB = [img("1", ["a", FAV]), img("2", ["b"], o=3), img("3", ["a", "b"]), img("4", ["b", FAV]), img("5", [])]


def ids(q):
    return [i["id"] for i in images.listing(Images(LIB), q)["items"]]


def test_tag_chips_must_have_and_must_not_have(stash):
    assert ids({"tag": ["a:A"]}) == ["1", "3"]
    assert ids({"tag": ["a:A", "b:B"]}) == ["3"]                     # all of
    assert ids({"tag": ["a:A", "b:B"], "any": "1"}) == ["1", "2", "3", "4"]
    assert ids({"not": ["b:B"]}) == ["1", "5"]
    assert ids({"tag": ["a:A"], "not": ["b:B"]}) == ["1"]
    assert ids({"o": "1"}) == ["2"]


def test_favorites_combine_with_any_of_tags(stash):
    assert ids({"favorites": "1"}) == ["1", "4"]
    assert ids({"favorites": "1", "tag": ["b:B"]}) == ["4"]
    # Stash can't AND these (it ignores nested filters on images): the app checks the "any of" tags itself.
    client = Images(LIB)
    q = {"favorites": "1", "tag": ["a:A", "b:B"], "any": "1"}
    assert [i["id"] for i in images.listing(client, q)["items"]] == ["1", "4"]
    assert images.count(client, q) == 2
    assert all("AND" not in (f or {}) for f in client.asked)
    assert ids({"favorites": "1", "not": [f"{FAV}:x"]}) == []


def test_cards_and_the_o_counter_setting(stash):
    card = images.listing(Images(LIB), {"tag": ["b:B"]})["items"][0]
    assert card == {"id": "2", "title": "2.jpg", "rating100": None, "favorite": False, "clip": False, "w": 10, "h": 20, "o_counter": 3}
    config.save_settings({**config.get_settings().__dict__, "o_counter": False})
    assert "o_counter" not in images.listing(Images(LIB), {})["items"][0]
    assert ids({"o": "1"}) == ["1", "2", "3", "4", "5"]  # (the 💦 filter does nothing then)
    assert images.find_filter({"sort": "o"}, 1, 60)["sort"].startswith("random_")


def test_an_images_page_knows_its_place_in_its_galleries(stash):
    pages = [img("1", path="/g/1.jpg"), img("2", path="/g/10.jpg"), img("3", path="/g/2.jpg")]
    d = images.detail(Images(pages), "2")
    assert d["places"] == [{"id": "g1", "name": "Book", "pages": 3, "page": 3}]  # (2.jpg before 10.jpg)
    assert images.detail(Images(pages), "nope") is None


def test_routes(stash, monkeypatch):
    client = Images(LIB)
    monkeypatch.setattr("app.main.stash", lambda: client)
    api = TestClient(app)
    for path in ("/library/images", "/library/image/1", "/static/images.js", "/static/image.js", "/static/image-viewer.js"):
        assert api.get(path).status_code == 200, path
    r = api.get("/api/library/images?tag=a:A&tag=b:B&any=1&sort=added")
    assert [i["id"] for i in r.json()["items"]] == ["1", "2", "3", "4"]
    assert api.get("/api/library/images/count?not=b:B").json() == {"count": 2}
    assert api.get("/api/library/images?sort=nonsense").status_code == 400
    assert api.get("/api/library/image/3").json()["places"][0]["page"] == 3
    assert api.get("/api/library/image/nope").status_code == 404
