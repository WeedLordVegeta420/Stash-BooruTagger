"""The library (app/library.py): names from file names, page order, listing with reading-status
filters, and saving where you are and each sitting in the app's database."""
from fastapi.testclient import TestClient

from app import db, library
from app.main import app


class Galleries:
    """Answers the gallery queries the library makes (a stand-in for Stash)."""

    def __init__(self, galleries, pages=None):
        self.galleries = galleries          # in Stash's sort order
        self.pages = pages or {}            # gallery id -> [(image id, path, w, h, clip)]
        self.updates = []

    def gql(self, query, variables=None):
        v = variables or {}
        if "galleryUpdate" in query:
            self.updates.append(v["i"])
            return {"galleryUpdate": {"id": v["i"]["id"]}}
        if "findImages" in query:
            rows = self.pages.get(v["g"][0], [])
            return {"findImages": {"images": [
                {"id": i, "visual_files": [{"__typename": "VideoFile" if clip else "ImageFile", "path": p, "width": w, "height": h}]}
                for i, p, w, h, clip in rows]}}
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


def test_reader_api_and_settings(stash):
    api = TestClient(app)
    assert api.post("/api/settings", json={"reader_direction": "sideways"}).status_code == 400
    s = api.post("/api/settings", json={"reader_direction": "rtl", "reader_mode": "double"}).json()
    assert (s["reader_direction"], s["reader_mode"], s["reader_cover_alone"]) == ("rtl", "double", True)
    assert api.post("/api/reading/1/position", json={"session": "", "page": 0, "pages": 1}).status_code == 400
    for path in ("/library", "/library/gallery/5", "/read/5"):
        assert api.get(path).status_code == 200, path
