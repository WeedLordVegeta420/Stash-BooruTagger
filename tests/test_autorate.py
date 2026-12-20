"""Rating galleries, series, performers and studios from their rated images (app/autorate.py): the formula,
leaving your own ratings alone, jobs (dry run, writing, undo) and keeping them up to date."""
import json
import math
import re

import pytest
from fastapi.testclient import TestClient

from app import autorate, batch, db, lists, main
from app.autorate import Data, RateRules, compute, plan
from collections import Counter


def data(mean=70, pages=None, owner_galleries=None, owner_loose=None, fav=None, o=None, reads=None):
    return Data(mean, pages or {}, owner_galleries or {}, owner_loose or {}, Counter(fav or {}), Counter(o or {}), Counter(reads or {}))


def test_a_gallery_is_pulled_towards_the_average():
    r = RateRules(favorite_boost=0, o_boost=0, read_boost=0)
    got = compute(data(pages={"1": [100] * 11, "2": [100] * 2, "3": [40] * 30}), r)
    assert got[("galleries", "1")]["rating"] == round((3 * 70 + 1100) / 14)   # 94: 11 pages at 10 count for a lot
    assert ("galleries", "2") not in got                                       # fewer than 3 rated pages: not rated
    assert got[("galleries", "3")]["rating"] == round((3 * 70 + 1200) / 33)   # 43
    assert got[("galleries", "1")]["votes"] == 11 and got[("galleries", "1")]["average"] == 9.36


def test_performers_get_one_vote_per_gallery():
    r = RateRules(favorite_boost=0, o_boost=0, read_boost=0)
    d = data(pages={"1": [100] * 300, "2": [50] * 10, "3": [50] * 10},
             owner_galleries={("performers", "7"): {"1", "2", "3"}, ("studios", "4"): {"1"}},
             owner_loose={("performers", "7"): [80], ("studios", "4"): []})
    got = compute(d, r)
    assert got[("performers", "7")]["rating"] == round((5 * 70 + 100 + 2 * 50 + 80) / 9)  # 300 pages are still one vote
    assert got[("performers", "7")]["votes"] == 4
    assert ("studios", "4") not in got   # one gallery: fewer than 2


def test_boosts_are_small_and_capped():
    r = RateRules()  # 0.1 point per ln(1 + n) each
    d = data(pages={"1": [70] * 5, "2": [100] * 50}, fav={("galleries", "1"): 10}, o={("galleries", "1"): 3},
             reads={("galleries", "1"): 2, ("galleries", "2"): 9})
    g = compute(d, r)[("galleries", "1")]
    assert g["boosts"]["favorites"] == {"count": 10, "points": round(0.1 * math.log(11), 2)}
    assert g["rating"] == round(70 + 10 * (round(0.1 * math.log(11), 2) + round(0.1 * math.log(4), 2) + round(0.1 * math.log(3), 2)))
    assert compute(d, r)[("galleries", "2")]["rating"] <= 100


def test_a_favorite_itself_gets_a_flat_boost():
    r = RateRules(favorite_boost=0, o_boost=0, read_boost=0)   # self_favorite_boost 0.3
    d = data(pages={"1": [70] * 5, "2": [70] * 5}, owner_galleries={("studios", "4"): {"1", "2"}})
    d.marked = {("galleries", "1"), ("studios", "4")}
    got = compute(d, r)
    assert got[("galleries", "1")]["rating"] == 73 and got[("galleries", "1")]["boosts"] == {"favorite": {"count": 1, "points": 0.3}}
    assert got[("galleries", "2")]["rating"] == 70 and got[("studios", "4")]["rating"] == 73
    assert compute(d, RateRules(favorite_boost=0, o_boost=0, read_boost=0, self_favorite_boost=0))[("galleries", "1")]["rating"] == 70


def test_your_ratings_are_left_alone():
    computed = {("galleries", k): {"rating": 80, "votes": 5} for k in "1234"}
    now = {"galleries": {"2": 80, "3": 60, "4": 75}}       # 1 unrated, 2 the same, 3 still the app's, 4 yours
    mine = {("galleries", "3"): 60}
    p = {x["id"]: x for x in plan(computed, now, mine, replace=False)}
    assert p["1"]["status"] == "applied" and p["3"]["status"] == "applied"
    assert (p["2"]["status"], p["2"]["reason"]) == ("skipped", "same")
    assert (p["4"]["status"], p["4"]["reason"]) == ("skipped", "yours")
    replaced = {x["id"]: x for x in plan(computed, now, mine, replace=True)}
    assert replaced["4"]["status"] == "applied" and replaced["2"]["claim"]


class FakeStash:
    """Images with ratings, galleries, performers and studios; answers autorate's queries."""

    def __init__(self):
        self.images = []   # {id, rating100, o_counter, galleries, performers, studio, fav}
        self.ratings = {"galleries": {}, "performers": {}, "studios": {}}
        self.writes = []
        self.fav_owners = {}  # kind -> ids marked favorite themselves

    def img(self, rating, gallery=None, performers=(), studio=None, fav=False, o=0):
        self.images.append({"id": str(len(self.images) + 1), "rating100": rating, "o_counter": o, "fav": fav,
                            "galleries": [{"id": gallery}] if gallery else [], "performers": [{"id": p} for p in performers],
                            "studio": {"id": studio} if studio else None})

    def close(self):
        pass

    def gql(self, q, v=None):
        v = v or {}
        if "findImages" in q:
            f = v["f"]
            if "rating100" in f:
                got = [i for i in self.images if i["rating100"]]
            elif "tags" in f:
                got = [i for i in self.images if i["fav"]]
            else:
                got = [i for i in self.images if i["o_counter"]]
            return {"findImages": {"images": got if v.get("p", 1) == 1 else []}}
        if "findTags" in q:
            return {"findTags": {"tags": [{"id": "fav"}]}}
        if "Update(input" in q:
            kind = {"galleryUpdate": "galleries", "performerUpdate": "performers", "studioUpdate": "studios"}[re.search(r"(\w+Update)\(", q).group(1)]
            i = v["i"]
            self.writes.append((kind, i["id"], i["rating100"]))
            if i["rating100"] is None:
                self.ratings[kind].pop(i["id"], None)
            else:
                self.ratings[kind][i["id"]] = i["rating100"]
            return {}
        if "filter_favorites" in q:
            return {"findPerformers": {"performers": [{"id": i} for i in self.fav_owners.get("performers", [])]},
                    "findStudios": {"studios": [{"id": i} for i in self.fav_owners.get("studios", [])]}}
        if "gallery_filter: {tags" in q:
            return {"findGalleries": {"galleries": [{"id": i} for i in self.fav_owners.get("galleries", [])]}}
        for kind, op in (("galleries", "findGalleries"), ("performers", "findPerformers"), ("studios", "findStudios")):
            if op in q:
                if "ids" in v:
                    return {op: {kind: [{"id": x, "title": f"G{x}", "name": f"N{x}", "files": [], "folder": None,
                                         "performers": [], "studio": None} for x in v["ids"]]}}
                return {op: {kind: [{"id": k, "rating100": r} for k, r in self.ratings[kind].items()]}}
        raise AssertionError(q)


@pytest.fixture
def fake(monkeypatch):
    s = FakeStash()
    monkeypatch.setattr(autorate, "StashClient", lambda *_a, **_k: s)
    monkeypatch.setattr(autorate.library, "_favorite", [0, None])
    db.conn().execute("DELETE FROM auto_ratings")
    db.conn().execute("DELETE FROM app_state WHERE key LIKE 'ratings.%'")
    db.conn().execute("DELETE FROM list_items")
    db.conn().execute("DELETE FROM lists")
    return s


def library_of(s):
    for _ in range(5):
        s.img(100, gallery="1", performers=["7"], studio="4")
    for _ in range(5):
        s.img(40, gallery="2", performers=["7"], studio="4")
    s.img(60, gallery="3")


def test_a_job_writes_and_undo_puts_back(fake):
    library_of(fake)
    fake.fav_owners = {"performers": ["7"]}
    fake.ratings["galleries"] = {"2": 90, "3": 10}     # 2 rated by you; 3 rated but too few pages to rate
    client = TestClient(main.app)
    dry = client.post("/api/rating-jobs", json={"mode": "dry_run"}).json()
    autorate.run(batch.runner, dry["id"])
    assert fake.writes == [] and batch.job_row(dry["id"])["status"] == "done"
    job = client.post("/api/rating-jobs", json={"mode": "apply"}).json()
    autorate.run(batch.runner, job["id"])
    wrote = {(k, i) for k, i, _ in fake.writes}
    assert ("galleries", "1") in wrote and ("performers", "7") in wrote and ("studios", "4") in wrote
    assert ("galleries", "2") not in wrote                       # yours
    row = batch.job_row(job["id"])
    assert row["applied"] == 3 and row["skipped"] == 1
    assert autorate.about("performer", "7")["detail"]["votes"] == 2
    assert autorate.about("performer", "7")["detail"]["boosts"]["favorite"]["points"] == 0.3
    # Undo puts back each one, but one you changed since stays as you set it.
    fake.ratings["studios"]["4"] = 33
    fake.writes.clear()
    autorate.undo(batch.runner, job["id"])
    assert ("galleries", "1", None) in fake.writes and ("studios", "4", None) not in fake.writes
    assert fake.ratings["studios"]["4"] == 33 and autorate.about("gallery", "1") is None


def test_replacing_once_then_kept_up_to_date(fake, monkeypatch):
    library_of(fake)
    fake.ratings["galleries"] = {"2": 90}
    job = TestClient(main.app).post("/api/rating-jobs", json={"mode": "apply", "kinds": ["galleries"], "replace": True}).json()
    autorate.run(batch.runner, job["id"])
    assert fake.ratings["galleries"]["2"] != 90 and "7" not in fake.ratings["performers"]  # only galleries
    assert autorate.active()
    # A rating changes in the app: the update rewrites what's the app's, never what you set since.
    fake.ratings["galleries"]["1"] = 55                       # you, in Stash
    fake.img(100, gallery="2")
    before2 = fake.ratings["galleries"]["2"]
    res = autorate.update("test", client_factory=lambda *_a: fake)
    assert res["changed"] >= 1 and fake.ratings["galleries"]["1"] == 55 and fake.ratings["galleries"]["2"] > before2
    # Rating a gallery by hand in the app makes it yours.
    monkeypatch.setattr(main.library, "update_gallery", lambda *a, **k: None)
    monkeypatch.setattr(main, "_gallery_or_404", lambda gid: {})
    TestClient(main.app).post("/api/library/gallery/2", json={"rating100": 20})
    assert autorate.about("gallery", "2") is None


def test_not_kept_up_to_date_before_a_first_job_or_when_off(fake):
    library_of(fake)
    assert autorate.update("test", client_factory=lambda *_a: fake) is None and fake.writes == []
    autorate._set_state(autorate.STARTED, 1)
    main.save_settings({"rating_keep_updated": False})
    try:
        assert autorate.update("test", client_factory=lambda *_a: fake) is None
    finally:
        main.save_settings({"rating_keep_updated": True})


def test_settings_are_checked():
    client = TestClient(main.app)
    assert client.post("/api/settings", json={"rating_o_boost": 9}).status_code == 400
    assert client.post("/api/settings", json={"rating_min_pages": 0}).status_code == 400
    assert client.post("/api/rating-jobs", json={"mode": "apply", "kinds": []}).status_code == 400


def test_a_series_is_rated_from_its_parts_and_kept_in_the_app(fake):
    library_of(fake)   # galleries 1 (5 pages at 100), 2 (5 at 40), 3 (1 at 60)
    s = lists.create("series", "Saga")
    lists.add(s["id"], ["1", "2", "3"])
    lists.rate(s["id"], favorite=True)
    client = TestClient(main.app)
    job = client.post("/api/rating-jobs", json={"mode": "apply", "kinds": ["series"]}).json()
    autorate.run(batch.runner, job["id"])
    assert fake.writes == []                                    # nothing written to Stash
    mean = (5 * 100 + 5 * 40 + 60) / 11
    want = round((5 * mean + 100 + 40 + 60) / 8 + 3)            # one vote per part, + the flat favorite boost
    assert lists.get(s["id"])["rating100"] == want
    a = autorate.about("series", str(s["id"]))
    assert a["rating100"] == want and a["detail"]["votes"] == 3 and a["detail"]["boosts"]["favorite"]["points"] == 0.3
    # Rated by hand: yours, and left alone from then on.
    got = client.post(f"/api/lists/{s['id']}/rate", json={"rating100": 20}).json()
    assert got["rating100"] == 20 and autorate.about("series", str(s["id"])) is None
    again = client.post("/api/rating-jobs", json={"mode": "apply", "kinds": ["series"]}).json()
    autorate.run(batch.runner, again["id"])
    assert lists.get(s["id"])["rating100"] == 20
    # Undo of the first job leaves it too (it changed since).
    autorate.undo(batch.runner, job["id"])
    assert lists.get(s["id"])["rating100"] == 20


def test_undo_puts_a_series_rating_back(fake):
    library_of(fake)
    s = lists.create("series", "Saga")
    lists.add(s["id"], ["1", "2"])
    job = TestClient(main.app).post("/api/rating-jobs", json={"mode": "apply", "kinds": ["series"]}).json()
    autorate.run(batch.runner, job["id"])
    assert lists.get(s["id"])["rating100"] is not None
    autorate.undo(batch.runner, job["id"])
    assert lists.get(s["id"])["rating100"] is None and autorate.about("series", str(s["id"])) is None


def test_only_a_series_is_rated_and_rating_it_keeps_its_place():
    db.conn().execute("DELETE FROM list_items")
    db.conn().execute("DELETE FROM lists")
    s = lists.create("series", "Saga")
    c = lists.create("collection", "Shelf")
    before = lists.get(s["id"])["updated"]
    assert lists.rate(s["id"], rating100=80, favorite=True) | {} and lists.get(s["id"])["favorite"]
    assert lists.get(s["id"])["updated"] == before
    with pytest.raises(lists.ListError):
        lists.rate(c["id"], rating100=50)
    client = TestClient(main.app)
    assert client.post(f"/api/lists/{c['id']}/rate", json={"favorite": True}).status_code == 400
    assert client.post(f"/api/lists/{s['id']}/rate", json={"clear_rating": True}).json()["rating100"] is None
    assert client.get("/api/ratings/auto/series/1").status_code == 200
