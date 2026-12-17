"""💦 over time (app/ostats.py), the Library Dashboard's new statistics (💦, completion, tags and
series) and image favorites."""
from fastapi.testclient import TestClient

from app import db, library, main, ostats, reading_dashboard
from app.stash import StashClient
from tests.test_reading_dashboard import DAY, NOW, Owned, owned


class OStash:
    """Images' O counts and tags (the Favorite tag is "fav"), answering what ostats and the routes ask."""
    image_marks = StashClient.image_marks
    change_o = StashClient.change_o

    def __init__(self):
        self.o = {"i1": 2, "i2": 0}
        self.gallery = {"i1": "g1", "i2": "g2"}
        self.tags = {"i1": [], "i2": []}

    def gql(self, query, v=None):
        v = v or {}
        if "findTags(" in query:
            return {"findTags": {"tags": [{"id": "fav"}]}}
        if "o_counter: {value: 0, modifier: GREATER_THAN}" in query:
            return {"findImages": {"images": [{"id": i, "o_counter": n, "galleries": [{"id": self.gallery[i]}]}
                                              for i, n in self.o.items() if n]}}
        if "findImages(" in query:  # a gallery's favorite images
            return {"findImages": {"images": [{"id": i} for i, g in self.gallery.items()
                                              if g in v["g"] and any(t["id"] == "fav" for t in self.tags[i])]}}
        if "findImage(" in query:
            i = v["id"]
            return {"findImage": {"id": i, "rating100": None, "o_counter": self.o[i], "tags": self.tags[i]}}
        for op, step in (("imageIncrementO", 1), ("imageDecrementO", -1)):
            if op in query:
                self.o[v["id"]] = max(0, self.o[v["id"]] + step)
                return {op: self.o[v["id"]]}
        if "bulkImageUpdate" in query:
            for i in v["i"]["ids"]:
                if v["i"]["tag_ids"]["mode"] == "ADD":
                    self.tags[i] = [{"id": "fav", "name": "Favorite"}]
                else:
                    self.tags[i] = []
            return {"bulkImageUpdate": []}
        raise AssertionError(query)


def events():
    return [(r["image_id"], r["gallery_id"], r["delta"], r["source"])
            for r in db.conn().execute("SELECT * FROM o_events ORDER BY id")]


def test_the_first_check_notes_the_counts_and_later_ones_log_changes(stash):
    s = OStash()
    assert ostats.check(s, now=100) == 0 and ostats.started() == 100 and events() == []
    assert ostats.totals() == {"total": 2, "images": 1}
    s.o.update(i1=3, i2=2)                                   # added in Stash itself
    assert ostats.check(s, now=200) == 2
    s.o["i1"] = 0                                            # reset in Stash
    ostats.check(s, now=300)
    assert events() == [("i1", "g1", 1, "stash"), ("i2", "g2", 2, "stash"), ("i1", "g1", -3, "stash")]
    assert ostats.added(150, 250) == 3 and ostats.added(0, 1000) == 0
    assert ostats.totals() == {"total": 2, "images": 1}


def test_a_press_in_the_reader_is_logged_once(stash, monkeypatch):
    s = OStash()
    monkeypatch.setattr(main, "stash", lambda: s)
    api = TestClient(main.app)
    api.post("/api/library/image/i1/o", json={"gallery_id": "g9"})    # before the first check: not logged
    assert events() == []
    ostats.check(s)
    api.post("/api/library/image/i1/o", json={"gallery_id": "g9"})
    api.post("/api/library/image/i1/o", json={"up": False, "gallery_id": "g9"})   # Undo
    ostats.check(s)                                          # nothing new to find
    assert events() == [("i1", "g9", 1, "reader"), ("i1", "g9", -1, "reader")]


def test_nothing_is_watched_with_the_o_counter_off(stash, settings):
    settings(o_counter=False)
    assert ostats.check(OStash()) == 0 and ostats.started() is None


def test_image_favorites(stash, monkeypatch):
    s = OStash()
    monkeypatch.setattr(main, "stash", lambda: s)
    api = TestClient(main.app)
    assert api.get("/api/library/image/i1/marks").json()["favorite"] is False
    assert api.post("/api/library/image/i1/favorite", json={"favorite": True}).json()["favorite"] is True
    assert api.get("/api/library/gallery/g1/favorite-images").json() == {"images": ["i1"]}
    assert api.post("/api/library/image/i1/favorite", json={"favorite": False}).json()["favorite"] is False
    assert api.get("/api/library/gallery/g1/favorite-images").json() == {"images": []}


def sit(sid, gid, at, secs, pages=5):
    db.conn().execute(
        "INSERT INTO reading_sessions (id, gallery_id, started, ended, first_page, last_page, turns, pages_read, seconds) "
        "VALUES (?, ?, ?, ?, 0, 0, 0, ?, ?)", (sid, gid, at, at + secs, pages, secs))


def test_completion_and_tags(stash):
    tag = lambda i, n: {"id": i, "name": n}
    g1 = {**owned("1"), "files": [{"path": "/x/[Circle] One (Fate).zip", "fingerprints": []}],
          "tags": [tag("t1", "Long Hair"), tag("fav", "Favorite")]}
    g2 = {**owned("2"), "files": [{"path": "/x/Two (fate).zip", "fingerprints": []}], "tags": [tag("t1", "Long Hair"), tag("t2", "Smile")]}
    client = Owned([g1, g2, owned("3"), owned("4")])
    # 1: read in one sitting today. 2: started 3 days ago, finished today in a second sitting.
    library.save_position(client, "1", "a", 0, 10, 1, False, now=NOW - 7200)
    library.save_position(client, "1", "a", 9, 10, 1, True, now=NOW - 6000)
    library.save_position(client, "2", "b", 0, 10, 1, False, now=NOW - 3 * DAY)
    library.save_position(client, "2", "b", 4, 10, 1, False, now=NOW - 3 * DAY + 600)
    library.save_position(client, "2", "c", 5, 10, 1, False, now=NOW - 3600)
    library.save_position(client, "2", "c", 9, 10, 1, True, now=NOW - 3000)
    # 3: started 40 days ago, not finished. 4: marked as read (not read through).
    library.save_position(client, "3", "d", 0, 10, 1, False, now=NOW - 40 * DAY)
    library.save_position(client, "3", "d", 3, 10, 1, False, now=NOW - 40 * DAY + 300)
    library.mark_read(client, "4", now=NOW - DAY)

    s = reading_dashboard.stats(client, "7d", 0, now=NOW)
    c = s["completion"]
    assert (c["started"], c["finished"], c["read_through"], c["one_sitting"]) == (2, 3, 2, 1)
    assert round(c["median_seconds"]) == round(((NOW - 6000) - (NOW - 7200) + (NOW - 3000) - (NOW - 3 * DAY)) / 2)
    assert [(t["name"], t["read_galleries"]) for t in s["tags"]] == [("Long Hair", 2), ("Smile", 1)]   # not Favorite
    # Its own picture, or else the cover of the gallery with it read longest.
    assert [(t["picture"], t["stand_in"]) for t in s["tags"]] == [("/api/info/image?kind=tag&id=t1&t=5", None), (None, "c2")]


def test_o_statistics(stash):
    client = Owned([owned("1"), owned("2")])
    sit("a", "1", NOW - 3600, 1800)                          # half an hour read today
    c = db.conn()
    db.conn().execute("INSERT INTO app_state (key, value) VALUES (?, ?)", (ostats.STARTED, str(NOW - 30 * DAY)))
    db.conn().execute("INSERT INTO app_state (key, value) VALUES (?, ?)", (ostats.CHECKED, str(NOW)))
    for at, d in ((NOW - 600, 1), (NOW - 500, 1), (NOW - DAY, 1), (NOW - 9 * DAY, 1)):
        c.execute("INSERT INTO o_events (at, image_id, gallery_id, delta, source) VALUES (?, 'i', '1', ?, 'reader')", (at, d))
    s = reading_dashboard.stats(client, "7d", 0, now=NOW)
    o = s["o"]
    assert (o["added"], o["before"], o["since"]) == (3, 1, NOW - 30 * DAY)
    assert o["per_hour"] == 6.0                               # 3 in half an hour
    assert [b["o"] for b in s["buckets"][-2:]] == [1, 2]


def test_no_o_statistics_with_the_o_counter_off(stash, settings):
    settings(o_counter=False)
    s = reading_dashboard.stats(Owned([owned("1")]), "7d", 0, now=NOW)
    assert "o" not in s and all(b["o"] == 0 for b in s["buckets"])
