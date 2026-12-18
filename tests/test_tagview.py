"""The library's tags (app/tagview.py): which tags are listed, the parent filter, search, reading
and 💦 per tag, stand-in pictures from a gallery or an image, a tag's page, and its favorite."""
import pytest
from fastapi.testclient import TestClient

from app import library, people, tagview
from app.main import app
from app.stash import StashError


@pytest.fixture(autouse=True)
def fresh_caches():
    for cache in (people._owners, people._stand_ins):
        cache.clear()
    tagview.forget()
    tagview.forget_o()
    yield
    tagview.forget()
    tagview.forget_o()


class Tags:
    """Answers the queries app/tagview.py (and the reading it borrows from app/people.py) makes."""

    def __init__(self):
        self.tags = {  # id: (name, aliases, parents, picture of its own, favorite)
            "t1": ("Fantasy", ["fantasy setting"], [], True, False),
            "t2": ("Elf", [], ["t1"], False, True),
            "t3": ("Dragon", [], ["t1"], False, False),
            "t4": ("Sketch", [], [], False, False),   # on loose images only
            "t5": ("Unused", [], ["t1"], False, False),  # on nothing
        }
        self.galleries = [  # id, tags, created, cover
            {"id": "g1", "tags": ["t1", "t2"], "created": 2, "cover": "c1"},
            {"id": "g2", "tags": ["t1"], "created": 1, "cover": "c2"},
            {"id": "g3", "tags": ["t3"], "created": 3, "cover": "c3"},
        ]
        self.images = [  # id, tags, o, created
            {"id": "i1", "tags": ["t1", "t2"], "o": 2, "created": 1},
            {"id": "i2", "tags": ["t2"], "o": 1, "created": 2},
            {"id": "i3", "tags": ["t4"], "o": 0, "created": 4},
            {"id": "i4", "tags": ["t4"], "o": 3, "created": 3},  # Sketch's first image
        ]
        self.updates = []
        self.list_queries = 0

    def galleries_o_totals(self, gallery_ids):  # (a gallery card's 💦: not what's tested here)
        return {}

    def _count(self, tid, items):
        return sum(1 for x in items if tid in x["tags"])

    def _tag(self, tid, detail=False):
        name, aliases, parents, own, fav = self.tags[tid]
        children = [c for c, v in self.tags.items() if tid in v[2]]
        t = {"id": tid, "name": name, "aliases": aliases, "favorite": fav, "created_at": f"2026-01-0{tid[1]}",
             "image_path": f"http://stash/tag/{tid}/image?t=9" + ("" if own else "&default=true"),
             "parent_count": len(parents), "child_count": len(children),
             "gallery_count": self._count(tid, self.galleries), "image_count": self._count(tid, self.images)}
        if detail:
            t["description"] = f"About {name}"
            t["parents"] = [{"id": p, "name": self.tags[p][0]} for p in parents]
            t["children"] = [{"id": c, "name": self.tags[c][0], "gallery_count": self._count(c, self.galleries),
                              "image_count": self._count(c, self.images)} for c in children]
        else:
            t["parents"] = [{"id": p} for p in parents]
        return t

    def _gallery(self, g):
        return {"id": g["id"], "title": f"Gallery {g['id']}", "image_count": 5, "cover": {"id": g["cover"]},
                "studio": None, "performers": [], "tags": [{"id": t, "name": self.tags[t][0]} for t in g["tags"]]}

    def gql(self, query, variables=None):
        v = variables or {}
        if "tagUpdate" in query:
            self.updates.append(v["i"])
            name, aliases, parents, own, _ = self.tags[v["i"]["id"]]
            self.tags[v["i"]["id"]] = (name, aliases, parents, own, v["i"]["favorite"])
            return {"tagUpdate": {"id": v["i"]["id"]}}
        if "findTags(ids:" in query:
            if v["i"][0] not in self.tags:
                raise StashError(f"tag with id {v['i'][0]} not found")
            if "description" in query:
                return {"findTags": {"tags": [self._tag(v["i"][0], detail=True)]}}
            return {"findTags": {"tags": [{"image_path": self._tag(v["i"][0])["image_path"]}]}}
        if "findTags(" in query:  # every tag (in two parts)
            self.list_queries += 1
            if "parent_count" in query:
                return {"findTags": {"tags": [self._tag(t) for t in self.tags]}}
            return {"findTags": {"tags": [{"id": t, "image_count": self._tag(t)["image_count"]} for t in self.tags]}}
        if "o_counter: {value: 0" in query:  # images with an O, for 💦 per tag
            return {"findImages": {"images": [{"o_counter": i["o"], "tags": [{"id": t} for t in i["tags"]]}
                                              for i in self.images if i["o"]]}}
        if "e0:" in query:  # stand-ins: a first gallery's cover, or a first image
            out = {}
            for key, f in v.items():
                tid = f["tags"]["value"][0]
                if key.startswith("g"):
                    first = sorted((g for g in self.galleries if tid in g["tags"]), key=lambda g: g["created"])[:1]
                    out[f"e{key[1:]}"] = {"galleries": [{"cover": {"id": g["cover"]}} for g in first]}
                else:
                    first = sorted((i for i in self.images if tid in i["tags"]), key=lambda i: i["created"])[:1]
                    out[f"e{key[1:]}"] = {"images": [{"id": i["id"]} for i in first]}
            return out
        if "findGallery(" in query:  # saving a reading position looks the gallery up
            return {"findGallery": next((self._gallery(g) for g in self.galleries if g["id"] == v["id"]), None)}
        if "findGalleries(ids:" in query:
            return {"findGalleries": {"galleries": [self._gallery(g) for g in self.galleries if g["id"] in v["i"]]}}
        raise AssertionError(query)


def names(client, **q):
    return [t["name"] for t in tagview.entities(client, q)["items"]]


def test_tags_in_use_are_listed_and_show_narrows_or_widens(stash):
    client = Tags()
    assert names(client) == ["Dragon", "Elf", "Fantasy", "Sketch"]   # on galleries or images; Unused isn't
    assert names(client, show="galleries") == ["Dragon", "Elf", "Fantasy"]
    assert names(client, show="images") == ["Elf", "Fantasy", "Sketch"]
    assert names(client, show="all") == ["Dragon", "Elf", "Fantasy", "Sketch", "Unused"]
    assert names(client, show="all", parent="t1") == ["Dragon", "Elf", "Unused"]  # Fantasy's children
    assert names(client, q="SETTING") == ["Fantasy"]                 # aliases are searched too
    assert names(client, favorites=True) == ["Elf"]
    assert names(client, sort="galleries", direction="desc") == ["Fantasy", "Dragon", "Elf", "Sketch"]
    assert names(client, sort="name", direction="desc") == ["Sketch", "Fantasy", "Elf", "Dragon"]
    assert client.list_queries == 2  # every tag read once, then kept for a minute

    fantasy = next(t for t in tagview.entities(client, {})["items"] if t["name"] == "Fantasy")
    assert fantasy["children"] == 3 and fantasy["galleries"] == 2 and fantasy["images"] == 1
    assert fantasy["picture"] == "/api/library/picture/tag/t1?t=9" and fantasy["stand_in"] is None

    page = tagview.entities(client, {"per_page": 30, "page": 9})
    assert page["page"] == 1 and page["pages"] == 1 and page["count"] == 4  # past the end: the last page


def test_stand_ins_come_from_the_first_gallery_or_else_the_first_image(stash):
    cards = {t["name"]: t for t in tagview.entities(Tags(), {})["items"]}
    assert cards["Elf"]["stand_in"] == "c1"     # its only gallery's cover
    assert cards["Dragon"]["stand_in"] == "c3"
    assert cards["Sketch"]["stand_in"] == "i4"  # on no gallery: its oldest image


def test_o_totals_add_up_each_tags_images(stash):
    client = Tags()
    cards = {t["name"]: t for t in tagview.entities(client, {})["items"]}
    assert (cards["Fantasy"]["o"], cards["Elf"]["o"], cards["Sketch"]["o"], cards["Dragon"]["o"]) == (2, 3, 3, 0)
    assert names(client, sort="o", direction="desc") == ["Elf", "Sketch", "Fantasy"]  # Dragon has none: left out


def test_o_is_left_out_when_the_o_counter_is_off(stash):
    from app import config
    config.save_settings({"o_counter": False})
    client = Tags()
    assert all("o" not in t for t in tagview.entities(client, {})["items"])
    assert "o" not in tagview.entity(client, "t1")


def test_reading_is_counted_per_gallery_tag(stash):
    client = Tags()
    library.save_position(client, "g1", "a", 4, 5, 1, True, now=100)   # finished (Fantasy, Elf)
    library.save_position(client, "g3", "b", 1, 5, 1, False, now=200)  # in progress (Dragon)
    library.save_position(client, "g3", "b", 2, 5, 1, False, now=290)  # 90 s more on g3
    assert names(client, reading="finished") == ["Elf", "Fantasy"]
    assert names(client, reading="reading") == ["Dragon"]
    assert names(client, reading="unread") == ["Sketch"]
    assert names(client, sort="read", direction="desc") == ["Dragon", "Elf", "Fantasy"]
    assert names(client, sort="time", direction="desc") == ["Dragon"]  # the only one read from for a while

    dragon = tagview.entity(client, "t3")
    assert dragon["continue"]["id"] == "g3" and dragon["continue"]["position"] == 2
    assert dragon["reading"]["read"] == 1 and dragon["reading"]["seconds"] == 90


def test_a_tags_page_and_favorite(stash):
    client = Tags()
    fantasy = tagview.entity(client, "t1")
    assert fantasy["description"] == "About Fantasy" and fantasy["aliases"] == ["fantasy setting"]
    assert [c["name"] for c in fantasy["child_tags"]] == ["Dragon", "Elf", "Unused"]
    assert fantasy["parents"] == [] and fantasy["continue"] is None
    elf = tagview.entity(client, "t2")
    assert elf["parents"] == [{"id": "t1", "name": "Fantasy"}] and elf["stand_in"] == "c1" and elf["favorite"]
    assert tagview.entity(client, "nope") is None

    assert names(client, favorites=True) == ["Elf"]
    tagview.update(client, "t3", favorite=True)
    tagview.update(client, "t3")  # nothing to change: nothing sent
    assert client.updates == [{"id": "t3", "favorite": True}]
    assert names(client, favorites=True) == ["Dragon", "Elf"]  # the list is read again after a change


def test_pages_and_api(stash, monkeypatch):
    client = Tags()
    monkeypatch.setattr("app.main.stash", lambda: client)
    api = TestClient(app)
    for path in ("/library/tags", "/library/tag/t1", "/static/tags.js", "/static/tag.js"):
        assert api.get(path).status_code == 200, path
    r = api.get("/api/library/tags?show=images&sort=images&direction=desc")
    assert r.status_code == 200 and [t["name"] for t in r.json()["items"]] == ["Elf", "Sketch", "Fantasy"]  # (ties by name)
    assert api.get("/api/library/tags?sort=rating").status_code == 400
    assert api.get("/api/library/tags?show=nonsense").status_code == 400
    assert api.get("/api/library/tag/t2").json()["name"] == "Elf"
    assert api.get("/api/library/tag/nope").status_code == 404
    r = api.post("/api/library/tag/t4", json={"favorite": True})
    assert r.status_code == 200 and r.json()["favorite"] is True
