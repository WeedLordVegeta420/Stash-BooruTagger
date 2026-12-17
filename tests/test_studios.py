"""Gallery studios (app/studios.py): suggestions from folders, names and images, learned from the
library's own galleries; assigning (and making studios), turning down, undo; copying down."""
import pytest

from app import db, studios


class Stash:
    """Galleries, images and studios in memory, answering the queries app/studios.py makes."""
    def __init__(self):
        self.studios = {}      # id -> {"id", "name", "aliases"}
        self.galleries = {}    # id -> {"path", "studio"}
        self.images = {}       # id (numeric, as in Stash) -> {"studio", "galleries": [ids]}
        self.of = {}           # gallery id -> its image ids
        self.roots = ["/lib"]

    def studio(self, name, aliases=()):
        sid = str(100 + len(self.studios))
        self.studios[sid] = {"id": sid, "name": name, "aliases": list(aliases)}
        return sid

    def gallery(self, path, studio=None, images=4, image_studio=None):
        gid = str(len(self.galleries) + 1)
        self.galleries[gid] = {"path": path, "studio": studio}
        self.of[gid] = []
        for _ in range(images):
            iid = str(len(self.images) + 1)
            self.images[iid] = {"studio": image_studio, "galleries": [gid]}
            self.of[gid].append(iid)
        return gid

    def img(self, gid, k):
        return self.images[self.of[gid][k]]

    def _g(self, gid):
        g = self.galleries[gid]
        return {"id": gid, "title": "", "files": [{"path": g["path"]}], "folder": None,
                "studio": {"id": g["studio"]} if g["studio"] else None}

    def gql(self, q, v=None):
        v = v or {}
        if "studioCreate" in q:
            return {"studioCreate": {"id": self.studio(v["i"]["name"])}}
        if "studioDestroy" in q:
            del self.studios[v["i"]["id"]]
            return {"studioDestroy": True}
        if "bulkGalleryUpdate" in q:
            for gid in v["i"]["ids"]:
                self.galleries[gid]["studio"] = v["i"]["studio_id"]
            return {"bulkGalleryUpdate": []}
        if "bulkImageUpdate" in q:
            for iid in v["i"]["ids"]:
                self.images[iid]["studio"] = v["i"]["studio_id"]
            return {"bulkImageUpdate": []}
        if "configuration" in q:
            return {"configuration": {"general": {"stashes": [{"path": r} for r in self.roots]}}}
        if "findStudios(ids:" in q:
            return {"findStudios": {"studios": [{
                "gallery_count": sum(g["studio"] == s for g in self.galleries.values()),
                "image_count": sum(i["studio"] == s for i in self.images.values()), "scene_count": 0}
                for s in v["s"] if s in self.studios]}}
        if "findStudios" in q:
            return {"findStudios": {"studios": list(self.studios.values())}}
        if "findGalleries(ids:" in q:
            return {"findGalleries": {"galleries": [
                {"id": g, "image_count": sum(g in i["galleries"] for i in self.images.values()), "cover": None} for g in v["i"]]}}
        if "findGalleries" in q:
            return {"findGalleries": {"galleries": [self._g(g) for g in self.galleries]}}
        if "findImages" in q:
            def gal_studios(i):
                return [self.galleries[g]["studio"] for g in i["galleries"]]
            if "galleries: {value: $g" in q:  # a gallery's images without a studio
                found = [iid for iid, i in self.images.items() if not i["studio"] and set(i["galleries"]) & set(v["g"])]
                return {"findImages": {"images": [{"id": x} for x in found]}}
            if "studios: {modifier: NOT_NULL}," in q:  # images with a studio, in galleries without
                found = [i for i in self.images.values() if i["studio"] and not any(gal_studios(i))]
                return {"findImages": {"count": len(found), "images": [
                    {"studio": {"id": i["studio"]}, "galleries": [{"id": g} for g in i["galleries"]]} for i in found]}}
            # images without a studio, in galleries with one (copying down)
            found = sorted((iid for iid, i in self.images.items() if not i["studio"] and any(gal_studios(i))), key=int)
            if "$after" in q:
                found = [x for x in found if int(x) > v["after"]][:1000]
                return {"findImages": {"images": [{"id": x, "galleries": [
                    {"studio": {"id": s} if s else None} for s in gal_studios(self.images[x])]} for x in found]}}
            return {"findImages": {"count": len(found)}}
        raise AssertionError(f"unexpected query: {q[:80]}")

    def close(self):
        pass


@pytest.fixture
def stash():
    return Stash()


def groups(stash, **kw):
    data = studios.build(stash, refresh=True)
    return {g["studio"]["name"]: g for g in data["groups"]}, data


def where(gs, gid):
    return next((name, x) for name, g in gs.items() for x in g["galleries"] if x["id"] == gid)


def assigned_library(stash, n=20):
    """Galleries that have a studio, in folders named after it, "[Circle (Artist)]" names following the artist."""
    for k in range(n):
        sid = stash.studio(f"Artist {k}")
        stash.gallery(f"/lib/Artist {k}/[Circle {k} (Artist {k})] Book.zip", studio=sid)


def test_existing_studios_from_a_folder_name_the_name_and_the_images(stash):
    assigned_library(stash)
    by_folder = stash.gallery("/lib/Artist 3/Untitled.zip")
    by_name = stash.gallery("/lib/inbox/[Whoever (Artist 5)] Book.zip")
    by_images = stash.gallery("/lib/inbox/Something.zip", images=4, image_studio=stash.studio("Image Studio"))
    gs, data = groups(stash)
    assert data["learned"]["prefer"] == "artist" and data["learned"]["folder_names"] == 1.0
    assert where(gs, by_folder)[0] == "Artist 3" and "folder “Artist 3”" in where(gs, by_folder)[1]["evidence"]
    assert where(gs, by_name)[0] == "Artist 5"
    assert where(gs, by_images) == ("Image Studio", where(gs, by_images)[1])
    assert where(gs, by_images)[1]["evidence"] == ["4 of its images have it"]


def test_a_folder_teaches_its_studio_whatever_its_called(stash):
    sid = stash.studio("Mixed Bag Studio")
    for k in range(3):
        stash.gallery(f"/lib/misc/Book {k}.zip", studio=sid)
    new = stash.gallery("/lib/misc/Book 9.zip")
    gs, _ = groups(stash)
    name, x = where(gs, new)
    assert name == "Mixed Bag Studio" and x["evidence"] == ["3 of 3 galleries in its folder have it"]


def test_new_studios_follow_what_the_library_does(stash):
    assigned_library(stash)
    a = stash.gallery("/lib/Newcomer/[Some Circle (Newcomer)] One.zip")
    b = stash.gallery("/lib/Newcomer/[Some Circle, Newcomer] Two.zip")
    gs, _ = groups(stash)
    g = gs["Newcomer"]
    assert g["studio"]["new"] and g["studio"]["alt"] == "Some Circle"
    assert {x["id"] for x in g["galleries"]} == {a, b} and g["strong"] == 2   # name and folder agree


def test_circles_when_the_library_follows_circles(stash):
    for k in range(20):
        sid = stash.studio(f"Circle {k}")
        stash.gallery(f"/lib/x{k}/[Circle {k} (Artist {k})] Book.zip", studio=sid)
    stash.gallery("/lib/inbox/[New Circle (New Artist)] Book.zip")
    gs, _ = groups(stash)
    assert "New Circle" in gs and gs["New Circle"]["studio"]["alt"] == "New Artist"


def test_container_folders_and_library_roots_arent_studios(stash):
    stash.gallery("/lib/Downloads/[Alpha] One.zip")
    stash.gallery("/lib/Downloads/[Beta] Two.zip")
    stash.gallery("/lib/Loose.zip")
    gs, data = groups(stash)
    assert "Downloads" not in gs and "lib" not in gs
    assert {"Alpha", "Beta"} <= set(gs) and data["unsure"] == 1


def test_not_this_is_remembered_and_the_next_best_comes_up(stash):
    assigned_library(stash)
    gid = stash.gallery("/lib/Artist 2/[Circle (Artist 7)] Book.zip")   # folder says 2, name says 7
    gs, _ = groups(stash)
    name, x = where(gs, gid)
    assert name == "Artist 2" and x["others"] == ["Artist 7"]
    studios.dismiss([gid], gs["Artist 2"]["key"])
    gs, _ = groups(stash)
    assert where(gs, gid)[0] == "Artist 7"


def test_assigning_a_new_studio_and_undoing_it(stash):
    a = stash.gallery("/lib/inbox/[Fresh] One.zip", images=3)
    stash.img(a, 0)["studio"] = keep = stash.studio("Already")
    r = studios.assign(stash, [a], new_name="Fresh")
    sid = r["studio_id"]
    assert r["created"] and stash.studios[sid]["name"] == "Fresh" and r["images"] == 2
    assert stash.galleries[a]["studio"] == sid and stash.img(a, 0)["studio"] == keep  # (its own kept)
    again = studios.assign(stash, [stash.gallery("/lib/inbox/[fresh] Two.zip")], new_name="FRESH")
    assert not again["created"] and again["studio_id"] == sid                                # found, not made twice
    studios.undo(stash, again["log_id"])
    u = studios.undo(stash, r["log_id"])
    assert u["deleted_studio"] and sid not in stash.studios
    assert stash.galleries[a]["studio"] is None and stash.img(a, 1)["studio"] is None
    with pytest.raises(KeyError):
        studios.undo(stash, r["log_id"])


def test_assigning_an_existing_studio_keeps_it_on_undo(stash):
    sid = stash.studio("Kept")
    a = stash.gallery("/lib/inbox/One.zip")
    r = studios.assign(stash, [a], studio_id=sid, images=False)
    assert r["images"] == 0 and stash.galleries[a]["studio"] == sid
    assert not studios.undo(stash, r["log_id"])["deleted_studio"] and sid in stash.studios


def test_copying_studios_down_to_images(stash):
    s1, s2 = stash.studio("One"), stash.studio("Two")
    a = stash.gallery("/lib/a.zip", studio=s1, images=3)
    b = stash.gallery("/lib/b.zip", studio=s2, images=2)
    stash.img(b, 1)["galleries"].append(a)          # in two galleries with different studios
    stash.img(a, 2)["studio"] = s2                  # has its own already
    run_id = db.conn().execute("INSERT INTO studio_log (at, kind, created) VALUES (0, 'copy', 0)").lastrowid
    studios._copy_run(lambda: stash, run_id)
    assert stash.img(a, 0)["studio"] == s1 and stash.img(b, 0)["studio"] == s2
    assert stash.img(b, 1)["studio"] is None and stash.img(a, 2)["studio"] == s2
    assert studios.copy_status()["last"]["images"] == 3
    studios.undo(stash, run_id)
    assert stash.img(a, 0)["studio"] is None and stash.img(a, 2)["studio"] == s2


def test_the_page_and_its_routes(stash, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr("app.main.stash", lambda: stash)
    gid = stash.gallery("/lib/inbox/[Solo] Book.zip")
    api = TestClient(app)
    assert api.get("/gallery-studios").status_code == 200
    data = api.get("/api/gallery-studios?refresh=1").json()
    assert data["groups"][0]["studio"] == {"name": "Solo", "new": True, "alt": None}
    tip = api.get(f"/api/library/gallery/{gid}/studio-suggestion").json()["suggestion"]
    assert tip["studio"]["name"] == "Solo" and tip["key"] == "new:solo"
    r = api.post("/api/gallery-studios/assign", json={"gallery_ids": [gid], "new_name": "Solo"}).json()
    assert r["created"] and api.get("/api/gallery-studios").json()["groups"] == []
    assert api.post("/api/gallery-studios/assign", json={"gallery_ids": [gid], "new_name": " "}).status_code == 400
    assert api.post("/api/gallery-studios/undo", json={"log_id": r["log_id"]}).status_code == 200
    assert api.post("/api/gallery-studios/undo", json={"log_id": r["log_id"]}).status_code == 404


class SlowStash(Stash):
    """Times out on image writes: the first `slow` of them still happen (as Stash carries on), the
    next `lost` don't happen at all."""
    def __init__(self, slow=0, lost=0):
        super().__init__()
        self.slow, self.lost, self.writes = slow, lost, []

    def gql(self, q, v=None):
        from app.stash import StashError
        if "bulkImageUpdate" in q:
            self.writes.append(len(v["i"]["ids"]))
            if self.lost:
                self.lost -= 1
                raise StashError("Cannot reach Stash at http://x: timed out")
            if self.slow:
                self.slow -= 1
                super().gql(q, v)
                raise StashError("Cannot reach Stash at http://x: timed out")
        if "findImages(ids:" in q:
            return {"findImages": {"images": [{"id": i, "studio": {"id": self.images[i]["studio"]} if self.images[i]["studio"] else None}
                                              for i in v["i"]]}}
        return super().gql(q, v)


def test_writing_images_survives_stash_timing_out():
    s = SlowStash(slow=1)
    ids = list(s.of[s.gallery("/lib/a.zip", images=250)])
    w = studios.ImageWriter(s, sleep=lambda _: None)
    recorded = []
    assert w.write(ids, "7", before=recorded.extend) == 250
    assert all(s.images[i]["studio"] == "7" for i in ids) and recorded == ids
    assert s.writes[:3] == [100, 25, 50]   # smaller after the timeout, growing again while Stash keeps up

    s = SlowStash(lost=1)   # the write didn't happen: sent again
    ids = list(s.of[s.gallery("/lib/b.zip", images=30)])
    studios.ImageWriter(s, sleep=lambda _: None).write(ids, "7")
    assert all(s.images[i]["studio"] == "7" for i in ids) and s.writes == [30, 30]

    s = SlowStash(lost=5)   # never: gives up with a clear error
    ids = list(s.of[s.gallery("/lib/c.zip", images=5)])
    with pytest.raises(Exception, match="keeps timing out"):
        studios.ImageWriter(s, sleep=lambda _: None).write(ids, "7")


def test_a_copying_run_cut_short_can_still_be_undone(monkeypatch):
    s = SlowStash()
    sid = s.studio("One")
    g = s.gallery("/lib/a.zip", studio=sid, images=3)
    s.lost = 5
    monkeypatch.setattr(studios.time, "sleep", lambda _: None)
    run_id = db.conn().execute("INSERT INTO studio_log (at, kind, created) VALUES (0, 'copy', 0)").lastrowid
    studios._copy_run(lambda: s, run_id)
    assert "keeps timing out" in studios.copy_status()["error"]
    assert studios.copy_status()["last"]["images"] == 3     # recorded before sending: Undo covers them
