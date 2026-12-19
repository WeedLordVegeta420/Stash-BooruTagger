"""The library (app/library.py): names from file names, page order, listing with reading-status
filters, and saving where you are and each sitting in the app's database."""
from fastapi.testclient import TestClient

from app import db, library
from app.main import app
from app.stash import StashClient


class Galleries:
    """Answers the gallery queries the library makes (a stand-in for Stash)."""
    galleries_o_totals = StashClient.galleries_o_totals  # (no image has an O count here)
    all_galleries_o_totals = StashClient.all_galleries_o_totals

    def __init__(self, galleries, pages=None):
        self.galleries = galleries          # in Stash's sort order
        self.pages = pages or {}            # gallery id -> [(image id, path, w, h, clip)]
        self.updates = []
        self.favorite_tag = None            # the Favorite tag's id, once there is one

    def gql(self, query, variables=None):
        v = variables or {}
        if "findTags(" in query:
            return {"findTags": {"tags": [{"id": t} for t in [self.favorite_tag] if t]}}
        if "bulkGalleryUpdate" in query:
            self.updates.append(("bulk", v["i"]))
            return {"bulkGalleryUpdate": [{"id": i} for i in v["i"]["ids"]]}
        if "galleryUpdate" in query:
            self.updates.append(v["i"])
            return {"galleryUpdate": {"id": v["i"]["id"]}}
        if "findImages" in query and "o_counter" in query:
            return {"findImages": {"images": []}}
        for kind, key in (("findStudios", "studios"), ("findPerformers", "performers")):
            if kind in query and 'sort: "o_counter"' in query:  # the most 💦: none here
                return {kind: {key: []}}
        if "findImages" in query:
            rows = self.pages.get(v["g"][0], [])  # (a path list: the image has a file in each)
            out = {"findImages": {"images": [
                {"id": i, "visual_files": [{"__typename": "VideoFile" if clip else "ImageFile", "path": f, "width": w, "height": h}
                                           for f in (p if isinstance(p, list) else [p])]}
                for i, p, w, h, clip in rows]}}
            if "findGallery(" in query:
                out["findGallery"] = next((g for g in self.galleries if g["id"] == v["id"]), None)
            return out
        if "findGallery(" in query:
            return {"findGallery": next((g for g in self.galleries if g["id"] == v["id"]), None)}
        if "ids:" in query:
            return {"findGalleries": {"galleries": [g for g in self.galleries if g["id"] in v["i"]]}}
        f = v["f"]
        if f["per_page"] == -1:
            return {"findGalleries": {"galleries": [{"id": g["id"]} for g in self.galleries]}}
        start = (f["page"] - 1) * f["per_page"]
        return {"findGalleries": {"count": len(self.galleries), "galleries": self.galleries[start:start + f["per_page"]]}}


def gallery(gid, path, pages=10):
    return {"id": gid, "title": "", "image_count": pages, "files": [{"path": path, "fingerprints": [{"type": "md5", "value": "m" + gid}]}],
            "folder": None, "cover": {"id": "c" + gid}, "studio": None, "performers": [], "tags": [], "rating100": None}


def test_names_come_out_of_doujinshi_file_names():
    name = library.display_name(gallery("1", r"Z:\Manga\(C84) [Studio Wallaby (Yuzu Syrup)] Chousoku +1 (Gyrozetter) [English].zip"))
    assert name == {"name": "Chousoku +1", "full": "(C84) [Studio Wallaby (Yuzu Syrup)] Chousoku +1 (Gyrozetter) [English]",
                    "circle": "Studio Wallaby (Yuzu Syrup)", "series": "Gyrozetter"}
    assert library.display_name(gallery("2", r"Z:\x\plain-name.zip"))["name"] == "plain-name"
    assert library.display_name({**gallery("3", "x.zip"), "title": "Given Title"})["name"] == "Given Title"
    assert library.display_name(gallery("4", r"Z:\x\[Only Brackets].zip"))["name"] == "[Only Brackets]"


def test_pages_read_in_natural_file_order_and_clips_are_marked():
    client = Galleries([gallery("1", "a.zip")], {"1": [
        ("i10", r"a.zip\10.jpg", 800, 1200, False), ("i2", r"a.zip\2.jpg", 800, 1200, False),
        ("i1", r"a.zip\1.jpg", 800, 1200, False), ("v", r"a.zip\11.mp4", 1920, 1080, True)]})
    assert [(p["id"], p["clip"]) for p in library.pages_of(client, "1")] == [("i1", False), ("i2", False), ("i10", False), ("v", True)]


def test_a_page_shared_with_other_galleries_sorts_by_its_file_in_this_one():
    # The same credit page in three zips is one image with three files; the first listed is another zip's.
    client = Galleries([gallery("2", r"Z:\M\Mizu.zip")], {"2": [
        ("i1", r"Z:\M\Mizu.zip\01.jpg", 800, 1200, False), ("i2", r"Z:\M\Mizu.zip\02.jpg", 800, 1200, False),
        ("credit", [r"Z:\M\Hagu.zip\29.png", r"Z:\M\Mizu.zip.old\1.png", r"Z:\M\Mizu.zip\36.png"], 490, 272, False)]})
    assert [p["id"] for p in library.pages_of(client, "2")] == ["i1", "i2", "credit"]


def test_a_sitting_counts_reading_time_and_pages_but_not_long_pauses(stash):
    client = Galleries([gallery("1", r"Z:\a.zip", 20)])
    library.save_position(client, "1", "s1", 0, 20, 1, False, now=1000)
    library.save_position(client, "1", "s1", 1, 20, 2, False, now=1030)    # turned: 30 s, a spread
    library.save_position(client, "1", "s1", 1, 20, 2, False, now=1090)    # still there (heartbeat)
    library.save_position(client, "1", "s1", 3, 20, 2, False, now=1090 + 3600)  # back after an hour
    s = db.conn().execute("SELECT * FROM reading_sessions WHERE id = 's1'").fetchone()
    assert (s["first_page"], s["last_page"], s["turns"], s["pages_read"], s["seconds"]) == (0, 3, 2, 5, 90)
    p = db.conn().execute("SELECT * FROM reading_progress WHERE gallery_id = '1'").fetchone()
    assert (p["page"], p["pages"], p["finished"], p["path"], p["checksum"], p["first_read"]) == (3, 20, 0, r"Z:\a.zip", "m1", 1000)


def test_finishing_sticks_and_mark_unread_forgets_the_place_but_not_the_history(stash):
    client = Galleries([gallery("1", "a.zip", 3)])
    library.save_position(client, "1", "s1", 2, 3, 1, True)
    library.save_position(client, "1", "s2", 0, 3, 1, False)  # reading it again
    assert library.progress(["1"])["1"]["finished"] is True
    library.mark_unread("1")
    assert library.progress(["1"]) == {}
    assert db.conn().execute("SELECT COUNT(*) FROM reading_sessions").fetchone()[0] == 2


def test_reader_choices_keep_only_known_values_and_can_go_back_to_the_defaults(stash):
    client = Galleries([gallery("1", "a.zip")])
    assert library.set_prefs(client, "1", {"direction": "rtl", "mode": "sideways", "cover_alone": False}) == \
        {"direction": "rtl", "cover_alone": False}
    assert library.set_prefs(client, "1", None) == {}
    # A row with only choices doesn't make the gallery read.
    assert library.progress(["1"]) == {}


def test_reading_status_filters_and_recently_read(stash):
    gs = [gallery(str(i), f"{i}.zip") for i in range(1, 6)]
    client = Galleries(gs)
    library.save_position(client, "2", "a", 9, 10, 1, True, now=100)    # finished
    library.save_position(client, "4", "b", 3, 10, 1, False, now=200)   # in progress, read last
    ids = lambda **q: [g["id"] for g in library.galleries(client, q)["items"]]  # noqa: E731
    assert ids() == ["1", "2", "3", "4", "5"]
    assert ids(status="unread") == ["1", "3", "5"]
    assert ids(status="reading") == ["4"]
    assert ids(status="finished") == ["2"]
    assert ids(sort="read") == ["4", "2"]
    page = library.galleries(client, {})["items"][1]
    assert page["progress"]["finished"] and page["cover_id"] == "c2"


def test_read_time_order(stash):
    client = Galleries([gallery(str(i), f"{i}.zip") for i in range(1, 6)])
    def read(gid, at, secs, finished=False):  # one sitting of secs seconds
        library.save_position(client, gid, "s" + gid + str(at), 0, 10, 1, False, now=at)
        library.save_position(client, gid, "s" + gid + str(at), 9 if finished else 3, 10, 1, finished, now=at + secs)
    read("1", 100, 60)
    read("1", 1000, 120)                  # two sittings: 3 minutes in all
    read("3", 200, 240, finished=True)    # 4 minutes
    read("5", 300, 180)                   # 3 minutes too, but 1 was read more recently: 1 first
    ids = lambda **q: [g["id"] for g in library.galleries(client, q)["items"]]  # noqa: E731
    assert ids(sort="time") == ["3", "1", "5"]
    assert ids(sort="time", direction="asc") == ["1", "5", "3"]
    assert ids(sort="time", status="finished") == ["3"]
    assert ids(sort="time", status="unread") == []
    library.mark_unread("5")
    assert ids(sort="time") == ["3", "1"]  # marked unread: not listed, as in Recently read
    cards = library.galleries(client, {"sort": "time"})["items"]
    assert cards[0]["progress"]["seconds"] == 240


def test_reader_api_and_settings(stash):
    api = TestClient(app)
    assert api.post("/api/settings", json={"reader_direction": "sideways"}).status_code == 400
    s = api.post("/api/settings", json={"reader_direction": "rtl", "reader_mode": "double"}).json()
    assert (s["reader_direction"], s["reader_mode"], s["reader_cover_alone"]) == ("rtl", "double", True)
    assert api.post("/api/settings", json={"reader_mode": "webtoon"}).json()["reader_mode"] == "webtoon"
    assert api.post("/api/reading/1/position", json={"session": "", "page": 0, "pages": 1}).status_code == 400
    for path in ("/library", "/library/gallery/5", "/read/5"):
        assert api.get(path).status_code == 200, path


def test_mark_read_finishes_without_a_sitting_and_keeps_the_place(stash):
    client = Galleries([gallery("1", "a.zip", 12), gallery("2", "b.zip", 7)])
    library.save_position(client, "1", "s", 4, 12, 1, False, now=100)
    library.mark_read(client, "1", now=200)
    library.mark_read(client, "2", now=300)  # never opened
    marks = library.progress(["1", "2"])
    assert marks["1"] == {"page": 4, "pages": 12, "finished": True, "rereading": False, "reads": 1, "last_read": 200,
                         "seconds": 0}
    assert marks["2"] == {"page": 0, "pages": 7, "finished": True, "rereading": False, "reads": 1, "last_read": 300,
                         "seconds": 0}
    library.mark_read(client, "2", now=400)  # already finished: not another read
    assert library.progress(["2"])["2"]["reads"] == 1
    assert db.conn().execute("SELECT COUNT(*) FROM reading_sessions").fetchone()[0] == 1


def test_rereading_a_finished_gallery_keeps_its_place_and_counts_each_read_once(stash):
    client = Galleries([gallery("1", "a.zip", 10)])
    p = lambda: library.progress(["1"])["1"]
    library.save_position(client, "1", "s1", 4, 10, 1, False, now=100)
    library.save_position(client, "1", "s1", 9, 10, 1, True, now=200)
    library.save_position(client, "1", "s1", 9, 10, 1, True, now=260)   # still on the last page
    assert (p()["finished"], p()["rereading"], p()["reads"]) == (True, False, 1)
    library.save_position(client, "1", "s2", 5, 10, 1, False, now=300)  # reading it again
    assert (p()["finished"], p()["rereading"], p()["reads"], p()["page"]) == (True, True, 1, 5)
    assert library.gallery(client, "1")["position"] == 5
    library.save_position(client, "1", "s2", 9, 10, 1, True, now=400)   # finished again
    assert (p()["rereading"], p()["reads"]) == (False, 2)
    library.save_position(client, "1", "s3", 2, 10, 1, False, now=500)  # a third time, then Mark as read
    library.mark_read(client, "1", now=600)
    assert (p()["rereading"], p()["reads"]) == (False, 3)
    ids = lambda status: [g["id"] for g in library.galleries(client, {"status": status, "sort": "added"})["items"]]
    library.save_position(client, "1", "s4", 2, 10, 1, False, now=700)
    assert ids("finished") == ["1"] and ids("reading") == []           # a reread stays under Finished
    library.mark_unread("1")
    assert library.progress(["1"]) == {}
    library.save_position(client, "1", "s5", 9, 10, 1, True, now=800)
    assert p()["reads"] == 1


def test_upgrading_counts_galleries_already_finished_as_read_once(monkeypatch, tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""CREATE TABLE reading_progress (gallery_id TEXT PRIMARY KEY, path TEXT, checksum TEXT,
        page INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0, finished INTEGER NOT NULL DEFAULT 0,
        first_read REAL, last_read REAL, prefs TEXT);
        INSERT INTO reading_progress (gallery_id, page, pages, finished, last_read) VALUES ('1', 9, 10, 1, 5), ('2', 3, 10, 0, 6);""")
    c.commit()
    c.close()
    if getattr(db._local, "conn", None) is not None:
        db._local.conn.close()
        db._local.conn = None
    monkeypatch.setattr(db, "DB_PATH", old)
    monkeypatch.setattr(db, "_initialised", False)
    marks = library.progress(["1", "2"])
    assert (marks["1"]["reads"], marks["1"]["rereading"], marks["2"]["reads"]) == (1, False, 0)


def test_favorite_galleries_use_the_favorite_tag(stash, monkeypatch):
    monkeypatch.setattr(library, "_favorite", [0.0, None])
    client = Galleries([gallery("1", "a.zip", 3)])
    client.create_tag = lambda name: (setattr(client, "favorite_tag", "fav"), {"id": "fav", "name": name})[1]
    library.update_gallery(client, "1", favorite=False)   # no Favorite tag yet: nothing to remove
    assert client.updates == [] and client.favorite_tag is None
    library.update_gallery(client, "1", favorite=True)    # made the first time it's needed
    assert client.favorite_tag == "fav"
    library.update_gallery(client, "1", favorite=False)
    assert client.updates == [("bulk", {"ids": ["1"], "tag_ids": {"ids": ["fav"], "mode": "ADD"}}),
                              ("bulk", {"ids": ["1"], "tag_ids": {"ids": ["fav"], "mode": "REMOVE"}})]
    assert library.summary({**gallery("2", "b.zip", 1), "tags": [{"id": "fav", "name": "favorite"}]})["favorite"] is True
    assert library.summary(gallery("2", "b.zip", 1))["favorite"] is False
    assert library._gallery_filter({"tag": "t9", "favorite_tag": "fav"})["tags"] == {
        "value": ["t9", "fav"], "modifier": "INCLUDES_ALL", "depth": 0}


def test_the_favorites_filter_without_a_favorite_tag_lists_nothing(stash, monkeypatch):
    monkeypatch.setattr(library, "_favorite", [0.0, None])
    assert library.galleries(Galleries([gallery("1", "a.zip", 3)]), {"favorites": True})["count"] == 0


def test_marking_many_galleries_read_or_unread_at_once(stash, monkeypatch):
    client = Galleries([gallery("1", "a.zip", 12), gallery("2", "b.zip", 7), gallery("3", "c.zip", 5)])
    asked = []
    real = client.gql
    monkeypatch.setattr(client, "gql", lambda q, v=None: (asked.append(q), real(q, v))[1])
    library.save_position(client, "1", "s", 4, 12, 1, False, now=100)
    library.mark_read(client, "3", now=150)
    asked.clear()
    assert library.mark_many(client, ["1", "2", "3", "2", "gone"], True, now=200) == 3
    assert len(asked) == 1                                   # one look-up for all of them
    marks = library.progress(["1", "2", "3"])
    assert [(marks[i]["finished"], marks[i]["reads"], marks[i]["page"]) for i in "123"] == [(True, 1, 4), (True, 1, 0), (True, 1, 0)]
    assert marks["2"]["pages"] == 7
    assert library.mark_many(client, ["1", "3"], False) == 2
    assert library.progress(["1", "2", "3"]).keys() == {"2"}
    api = TestClient(app)
    assert api.post("/api/reading/bulk", json={"ids": ["x"] * (library.BULK_MAX + 1), "read": True}).status_code == 400


def test_galleries_can_be_ordered_by_o_count_unless_the_o_counter_is_off(settings):
    client = Galleries([gallery(str(i), f"{i}.zip") for i in range(1, 6)])  # newest first: 1..5
    totals = {"2": 1, "4": 3, "5": 1}
    client.all_galleries_o_totals = lambda: totals
    order = lambda **q: [g["id"] for g in library.galleries(client, {"sort": "o", **q})["items"]]
    assert order() == ["4", "2", "5", "1", "3"]                 # most first; ties newest first
    assert order(direction="asc") == ["1", "3", "2", "5", "4"]
    client.all_galleries_o_totals = lambda: {**totals, "1": 9}  # kept a minute...
    assert order()[0] == "4"
    library.forget_o_totals()                                   # ...or until an O changes
    assert order()[0] == "1"
    settings(o_counter=False)
    assert order() == ["1", "2", "3", "4", "5"]                 # recently added instead


def test_the_galleries_route_accepts_the_o_order(monkeypatch):
    client = Galleries([gallery("1", "a.zip"), gallery("2", "b.zip")])
    client.all_galleries_o_totals = lambda: {"2": 4}
    monkeypatch.setattr("app.main.stash", lambda: client)
    r = TestClient(app).get("/api/library/galleries?sort=o")
    assert r.status_code == 200 and [g["id"] for g in r.json()["items"]] == ["2", "1"]


def test_the_list_routes_accept_the_read_time_order(stash, monkeypatch):
    client = Galleries([gallery("1", "a.zip"), gallery("2", "b.zip")])
    monkeypatch.setattr("app.main.stash", lambda: client)
    library.save_position(client, "2", "s", 0, 10, 1, False, now=100)
    library.save_position(client, "2", "s", 3, 10, 1, False, now=160)
    r = TestClient(app).get("/api/library/galleries?sort=time")
    assert r.status_code == 200 and [g["id"] for g in r.json()["items"]] == ["2"]
