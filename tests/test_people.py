"""The library's studios and performers (app/people.py): stand-in pictures, reading per studio or
performer, listing with reading filters, the characters on a studio's page, and saving to Stash."""
import pytest
from fastapi.testclient import TestClient

from app import library, people
from app.main import app
from app.stash import StashError


@pytest.fixture(autouse=True)
def fresh_caches():
    for cache in (people._owners, people._stand_ins, people._characters):
        cache.clear()
    yield


class People:
    """Answers the queries app/people.py makes (a stand-in for Stash)."""

    def galleries_o_totals(self, gallery_ids):  # no image has an O count here
        return {}

    def __init__(self, studios, performers, galleries):
        self.entities = {"studio": studios, "performer": performers}
        self.galleries = galleries  # [{id, studio, performers, created, cover}]
        self.updates = []
        for kind, items in self.entities.items():
            for e in items:
                e["gallery_count"] = sum(1 for g in galleries if self._has(g, kind, e["id"]))
                e.setdefault("image_count", 10)
                e.setdefault("image_path", f"http://stash/{kind}/{e['id']}/image?t=7&default=true")
                e.setdefault("rating100", None)
                e.setdefault("favorite", False)

    @staticmethod
    def _has(g, kind, eid):
        return g["studio"] == eid if kind == "studio" else eid in g["performers"]

    def _gallery(self, g):
        return {"id": g["id"], "title": f"Gallery {g['id']}", "image_count": 5, "cover": {"id": g["cover"]},
                "studio": {"id": g["studio"]} if g["studio"] else None, "performers": [{"id": p} for p in g["performers"]]}

    def _of(self, f):
        kind, value = ("studio", f["studios"]["value"][0]) if "studios" in f else ("performer", f["performers"]["value"][0])
        return [g for g in self.galleries if self._has(g, kind, value)]

    def gql(self, query, variables=None):
        v = variables or {}
        for name, kind in (("studioUpdate", "studio"), ("performerUpdate", "performer")):
            if name in query:
                self.updates.append((kind, v["i"]))
                return {name: {"id": v["i"]["id"]}}
        if "e0:" in query:  # stand-in pictures, one aliased query each
            out = {}
            for key, f in v.items():
                first = sorted(self._of(f), key=lambda g: g["created"])[:1]
                out[f"e{key[1:]}"] = {"galleries": [{"cover": {"id": g["cover"]}} for g in first]}
            return out
        if "findGallery(" in query:  # saving a reading position looks the gallery up
            return {"findGallery": next((self._gallery(g) for g in self.galleries if g["id"] == v["id"]), None)}
        if "findGalleries(ids:" in query:
            return {"findGalleries": {"galleries": [self._gallery(g) for g in self.galleries if g["id"] in v["i"]]}}
        if "findGalleries(" in query:  # a studio's galleries, for its characters
            return {"findGalleries": {"galleries": [self._gallery(g) for g in self._of(v["g"])]}}
        for kind in ("studio", "performer"):
            q, key = f"find{kind.title()}s", f"{kind}s"
            if q not in query:
                continue
            items = self.entities[kind]
            if f"{q}(ids:" in query:
                found = [e for e in items if e["id"] in v["i"]]
                if not found:
                    raise StashError(f"{kind} with id {v['i'][0]} not found")
                return {q: {key: found}}
            f, e = v["f"], v.get("e") or {}
            items = [x for x in items if "gallery_count" not in e or x["gallery_count"] > 0]
            items = sorted(items, key=lambda x: x["name"], reverse=f["direction"] == "DESC")
            per = f["per_page"]
            page = items if per == -1 else items[(f["page"] - 1) * per: f["page"] * per]
            return {q: {"count": len(items), key: page}}
        raise AssertionError(query)


def library_of():
    studios = [{"id": "s1", "name": "Alpha", "image_path": "http://stash/studio/s1/image?t=42"},
               {"id": "s2", "name": "Beta"}, {"id": "s3", "name": "Empty"}]
    performers = [{"id": "p1", "name": "Tifa"}, {"id": "p2", "name": "Aerith"}, {"id": "p3", "name": "Yuffie"}]
    galleries = [
        {"id": "g1", "studio": "s2", "performers": ["p1"], "created": 3, "cover": "c1"},
        {"id": "g2", "studio": "s2", "performers": ["p1", "p2"], "created": 1, "cover": "c2"},  # Beta's first
        {"id": "g3", "studio": "s2", "performers": ["p1"], "created": 2, "cover": "c3"},
        {"id": "g4", "studio": "s1", "performers": ["p2"], "created": 5, "cover": "c4"},
    ]
    return People(studios, performers, galleries)


def test_cards_use_their_own_picture_or_the_first_gallerys_cover(stash):
    client = library_of()
    items = {e["name"]: e for e in people.entities(client, "studio", {})["items"]}
    assert set(items) == {"Alpha", "Beta"}  # Empty (no galleries) is left out
    assert items["Alpha"]["picture"] == "/api/library/picture/studio/s1?t=42" and items["Alpha"]["stand_in"] is None
    assert items["Beta"]["picture"] is None and items["Beta"]["stand_in"] == "c2"  # the oldest gallery's
    assert people.entities(client, "studio", {"empty": True})["count"] == 3


def test_reading_is_counted_per_studio_and_performer(stash, monkeypatch):
    client = library_of()
    library.save_position(client, "g1", "a", 4, 5, 1, True, now=100)    # finished
    library.save_position(client, "g2", "b", 1, 5, 1, False, now=200)   # in progress
    library.save_position(client, "g4", "c", 1, 5, 1, False, now=300)   # in progress, read last
    studios = people.reading(client, "studio")
    assert studios["s2"] == {"read": 2, "finished": 1, "reading": 1, "last_read": 200, "seconds": 0, "continue": "g2"}
    assert studios["s1"]["continue"] == "g4"
    tifa = people.reading(client, "performer")["p1"]
    assert (tifa["read"], tifa["finished"], tifa["reading"]) == (2, 1, 1)

    names = lambda q: [e["name"] for e in people.entities(client, "performer", q)["items"]]
    assert names({"reading": "finished"}) == ["Tifa"]
    assert names({"reading": "unread"}) == []                       # Yuffie has no galleries, so isn't listed
    assert names({"reading": "unread", "empty": True}) == ["Yuffie"]
    assert names({"reading": "read", "sort": "name"}) == ["Aerith", "Tifa"]
    assert names({"sort": "read", "direction": "desc"}) == ["Aerith", "Tifa"]  # Aerith's g4 was read last

    beta = people.entity(client, "studio", "s2")
    assert beta["continue"]["id"] == "g2" and beta["continue"]["position"] == 1
    assert beta["reading"] == {"read": 2, "finished": 1, "reading": 1, "last_read": 200, "seconds": 0}

    # Read time: the time spent on their galleries; only those read from are listed.
    library.save_position(client, "g1", "a", 4, 5, 1, True, now=250)    # 150 s more on g1 (Tifa, Beta)
    library.save_position(client, "g4", "c", 2, 5, 1, False, now=360)   # 60 s more on g4 (Aerith, Alpha)
    assert names({"sort": "time", "direction": "desc"}) == ["Tifa", "Aerith"]
    assert names({"sort": "time", "direction": "asc"}) == ["Aerith", "Tifa"]
    assert people.reading(client, "studio")["s2"]["seconds"] == 150
    monkeypatch.setattr("app.main.stash", lambda: client)
    r = TestClient(app).get("/api/library/performers?sort=time&direction=desc")
    assert r.status_code == 200 and [e["name"] for e in r.json()["items"]] == ["Tifa", "Aerith"]


def test_a_studios_characters_are_its_most_frequent_performers(stash):
    beta = people.entity(library_of(), "studio", "s2")
    assert [(c["name"], c["here"]) for c in beta["characters"]] == [("Tifa", 3), ("Aerith", 1)]
    assert "characters" not in people.entity(library_of(), "performer", "p1")


def test_unknown_ids_and_saving_rating_and_favorite(stash):
    client = library_of()
    assert people.entity(client, "studio", "nope") is None
    people.update(client, "studio", "s1", rating100=80, favorite=True)
    people.update(client, "performer", "p1", clear_rating=True)
    people.update(client, "performer", "p2")  # nothing to change: nothing sent
    assert client.updates == [("studio", {"id": "s1", "rating100": 80, "favorite": True}),
                              ("performer", {"id": "p1", "rating100": None})]


def test_pages_and_api_checks(stash):
    api = TestClient(app)
    for path in ("/library/studios", "/library/performers", "/library/studio/1", "/library/performer/1",
                 "/static/people.js", "/static/person.js"):
        assert api.get(path).status_code == 200, path
    assert api.get("/api/library/studios?sort=nonsense").status_code == 400
    assert api.get("/api/library/groups").status_code == 404


def test_a_tag_filter_lists_those_with_that_tag(stash, monkeypatch):
    assert people._filter("performer", {"tag": "7"})["tags"] == {"value": ["7"], "modifier": "INCLUDES", "depth": 0}
    assert "tags" not in people._filter("studio", {})
    sent = []
    client = library_of()
    real = client.gql
    client.gql = lambda query, variables=None: (sent.append(variables), real(query, variables))[1]
    monkeypatch.setattr("app.main.stash", lambda: client)
    assert TestClient(app).get("/api/library/performers?tag=7&empty=true").status_code == 200
    e = next(v["e"] for v in sent if v and "e" in v)
    assert e["tags"]["value"] == ["7"] and "gallery_count" not in e  # (empty: those without galleries too)
