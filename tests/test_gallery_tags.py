"""Copying image tags up to galleries (app/gallerytags.py): the rule, gallery jobs (dry run, writing,
undo, the galleries of one image job's images, pausing) and a gallery page's preview."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import batch, db, gallerytags, main
from app.gallerytags import GalleryRules, plan

TAGS = {"m": "Marker", "g1": "1girl", "s": "Series", "b": "Blonde Hair", "r": "Rare", "fav": "Favorite",
        "old": "Already", "mg": "multiple girls", "x": "Extra"}
PERFS = {"p1": "Rem", "p2": "Ram"}


def tags(*ids):
    return [{"id": i, "name": TAGS[i]} for i in ids]


def perfs(*ids):
    return [{"id": i, "name": PERFS[i], "disambiguation": ""} for i in ids]


def images(spec):
    """spec: [(tag ids, performer ids), ...]"""
    return [{"tags": tags(*t), "performers": perfs(*p)} for t, p in spec]


# The main example: 10 images, 8 tagged (beyond the marker tag), on a gallery that has "Already".
EXAMPLE = images(
    [(("m", "g1", "s", "b", "fav", "old", "mg"), ("p1",))] * 4
    + [(("m", "g1", "s", "r", "fav", "old", "mg"), ("p1",))] * 1
    + [(("g1", "r", "fav", "old", "mg"), ("p1", "p2"))] * 2
    + [(("g1", "fav", "old", "mg"), ())] * 1
    + [(("m",), ())] * 2)  # marker only: not tagged
GALLERY = {"id": "1", "tags": tags("old"), "performers": []}


def test_tags_on_half_the_tagged_images_are_copied_and_the_rest_are_not():
    p = plan(GALLERY, EXAMPLE, GalleryRules(performers=True), "Marker", {"multiple girls"})  # (both, as old jobs did)
    assert (p["images"], p["tagged"], p["needed"]) == (10, 8, 5)
    # Series 5/8, Blonde Hair 4/8 (exactly 50% counts); Rare 3/8 doesn't. 1girl 8/8 is copied too
    # (it isn't on the never-copy list here). The marker and Favorite never are.
    assert [(t["name"], t["share"]) for t in p["tags"]] == [("1girl", 1.0), ("Series", 0.625), ("Blonde Hair", 0.5)]
    assert [t["name"] for t in p["already"]] == ["Already"]
    assert [t["name"] for t in p["left_out"]] == ["multiple girls"]
    assert [(x["name"], x["share"]) for x in p["performers"]] == [("Rem", 0.875)]  # Ram is on 2 of 8
    assert p["added"] == 4 and not p.get("few")


def test_never_copy_names_match_without_case_or_underscores(settings):
    s = settings(gallery_never_copy=["Multiple_Girls", "1GIRL"])
    p = plan(GALLERY, EXAMPLE, GalleryRules(), "Marker", gallerytags.never_keys(s))
    assert {t["name"] for t in p["left_out"]} == {"multiple girls", "1girl"}


def test_galleries_with_too_few_tagged_images_get_nothing():
    few = images([(("g1", "s"), ())] * 4 + [((), ())] * 6)       # 4 of 10 tagged: needs 5
    assert plan(GALLERY, few, GalleryRules(), "", set())["few"]
    small = images([(("g1", "s"), ())] * 4)                      # all 4 tagged, but the minimum is 5
    p = plan(GALLERY, small, GalleryRules(), "", set())
    assert p["few"] and p["tags"] == [] and p["needed"] == 5
    assert not plan(GALLERY, small, GalleryRules(min_tagged=4), "", set()).get("few")


def test_without_performers_only_tags_are_copied():
    p = plan(GALLERY, EXAMPLE, GalleryRules(performers=False), "Marker", set())
    assert p["performers"] == [] and p["tags"]


def test_a_performers_job_copies_only_performers_by_its_own_share():
    p = plan(GALLERY, EXAMPLE, GalleryRules(tag_pct=25, performers=True, tags=False), "Marker", set())
    assert p["tags"] == [] and [(x["name"], x["share"]) for x in p["performers"]] == [("Rem", 0.875), ("Ram", 0.25)]
    assert GalleryRules.performer_defaults() == GalleryRules(25, 50, 5, True, False)
    assert GalleryRules.defaults() == GalleryRules(50, 50, 5, False, True)


def test_rules_are_checked():
    with pytest.raises(ValueError):
        GalleryRules.from_dict({"tags": False}, GalleryRules())   # neither tags nor performers
    assert GalleryRules.from_dict({"tag_pct": "60", "performers": False}, GalleryRules()) == \
        GalleryRules(tag_pct=60, performers=False)
    for bad in ({"tag_pct": 0}, {"tagged_pct": 101}, {"min_tagged": 0}, {"tag_pct": "half"}):
        with pytest.raises(ValueError):
            GalleryRules.from_dict(bad, GalleryRules())


# ---- jobs -------------------------------------------------------------------------------------
class FakeStash:
    """The gallery queries a gallery job makes, answered from dicts."""

    def __init__(self):
        self.galleries: dict[str, dict] = {}
        self.pages: dict[str, list[dict]] = {}   # gallery id -> its images
        self.image_galleries: dict[str, list[str]] = {}
        self.writes: list[dict] = []
        self.on_read = None
        self.children: dict[str, list[str]] = {}  # the tag hierarchy: tag id -> its child tag ids

    def add(self, gid, spec, own=()):
        self.galleries[gid] = {"id": gid, "title": f"Gallery {gid}", "image_count": len(spec), "files": [],
                               "folder": {"path": f"/g/{gid}"}, "cover": {"id": f"c{gid}"},
                               "tags": tags(*own), "performers": []}
        self.pages[gid] = images(spec)

    def close(self):
        pass

    def get_images(self, ids, fields=""):
        return [{"id": i, "galleries": [{"id": g} for g in self.image_galleries[i]]} for i in ids if i in self.image_galleries]

    def gql(self, query, v=None):
        v = v or {}
        if "findTags" in query:  # the tag tree, for the never-copy tags' descendants
            return {"findTags": {"tags": [{"id": i, "name": n, "children": [{"id": c} for c in self.children.get(i, [])]}
                                          for i, n in TAGS.items()]}}
        if "bulkGalleryUpdate" in query:
            inp = v["i"]
            self.writes.append(inp)
            g = self.galleries[inp["ids"][0]]
            for field, names, key in (("tag_ids", TAGS, "tags"), ("performer_ids", PERFS, "performers")):
                if field in inp:
                    ids = inp[field]["ids"]
                    have = [x["id"] for x in g[key]]
                    have = have + [i for i in ids if i not in have] if inp[field]["mode"] == "ADD" else [i for i in have if i not in ids]
                    g[key] = tags(*have) if key == "tags" else perfs(*have)
            return {"bulkGalleryUpdate": [{"id": inp["ids"][0]}]}
        if "findGallery(" in query:
            if self.on_read:
                self.on_read(v["id"])
            g = self.galleries.get(v["id"])
            return {"findGallery": g, "findImages": {"images": self.pages.get(v["id"], [])}}
        if "findGalleries" in query:
            after = int(v["g"].get("id", {}).get("value", 0))
            hits = [g for gid, g in sorted(self.galleries.items(), key=lambda kv: int(kv[0]))
                    if int(gid) > after and any(i["tags"] for i in self.pages[gid])]
            return {"findGalleries": {"count": len(hits), "galleries": [{"id": g["id"]} for g in hits[:v["f"]["per_page"]]]}}
        raise AssertionError(query)


@pytest.fixture
def fake(monkeypatch, settings):
    settings(marker_tag="Marker", gallery_never_copy=["multiple girls"])
    f = FakeStash()
    monkeypatch.setattr(gallerytags, "StashClient", lambda s: f)
    monkeypatch.setattr(main, "stash", lambda: f)
    f.add("1", [(("m", "g1", "s", "b", "mg"), ("p1",))] * 6, own=("old",))   # gets 1girl, Series, Blonde Hair, Rem
    f.add("2", [(("g1",), ())] * 3 + [((), ())] * 5)                         # too few tagged
    f.add("3", [((), ())] * 4)                                               # nothing tagged: not listed
    f.add("4", [(("old",), ())] * 6, own=("old",))                           # nothing new
    return f


def start(mode="apply", scope="tagged", **kw) -> int:
    return gallerytags.create_job(mode, scope, kw.pop("filt", {}), kw.pop("rules", {}), kw.pop("max_galleries", None))


def run(job_id) -> dict:
    gallerytags.run(batch.runner, job_id)
    return batch.job_row(job_id)


def names(f, gid):
    return {t["name"] for t in f.galleries[gid]["tags"]}


def test_a_dry_run_writes_nothing_and_records_what_each_gallery_would_get(fake):
    job = run(start("dry_run"))
    assert job["kind"] == "galleries" and job["status"] == "done"
    assert (job["total_estimate"], job["processed"], job["applied"], job["skipped"], job["failed"]) == (3, 3, 1, 2, 0)
    assert fake.writes == []
    items = {it["image_id"]: it for it in batch.job_items(job["id"], None, 100, 0)["items"]}
    assert [t["name"] for t in items["1"]["plan"]["tags"]] == ["1girl", "Blonde Hair", "Series"]
    assert items["1"]["plan"]["name"] == "Gallery 1" and items["1"]["plan"]["cover"] == "c1"
    assert items["2"]["reasons"] == ["Too few tagged images: 3 of 8 (needs 5)"]
    assert job["stats"]["few"] == 1 and job["stats"]["top_performers"] == {}    # tags only
    perfs = run(start("dry_run", rules={"tags": False, "performers": True}))
    assert perfs["rules"]["tag_pct"] == 25 and perfs["stats"]["top"] == {}
    assert perfs["stats"]["top_performers"] == {"Rem": 1}


def test_writing_adds_tags_and_performers_and_undo_takes_off_only_those(fake):
    job = run(start("apply"))
    assert job["applied"] == 1
    assert names(fake, "1") == {"Already", "1girl", "Series", "Blonde Hair"}
    assert fake.galleries["1"]["performers"] == []                     # a tags job
    perfs = run(start("apply", rules={"tags": False, "performers": True}))
    assert [p["name"] for p in fake.galleries["1"]["performers"]] == ["Rem"]
    assert names(fake, "1") == {"Already", "1girl", "Series", "Blonde Hair"}
    fake.galleries["1"]["tags"].append({"id": "x", "name": "Extra"})   # added by hand afterwards
    batch.set_status(job["id"], "undo")
    gallerytags.undo(batch.runner, job["id"])
    job = batch.job_row(job["id"])
    assert job["status"] == "undone" and job["stats"]["undo"]["galleries"] == 1
    assert names(fake, "1") == {"Already", "Extra"} and len(fake.galleries["1"]["performers"]) == 1
    batch.set_status(perfs["id"], "undo")
    gallerytags.undo(batch.runner, perfs["id"])
    assert fake.galleries["1"]["performers"] == []


def test_the_second_never_copy_list_leaves_out_child_tags_and_theirs_too(fake, settings):
    fake.children = {"mg": ["s"], "s": ["b"], "x": ["mg"]}  # multiple girls > Series > Blonde Hair; Extra above
    api = TestClient(main.app)
    p = api.get("/api/library/gallery/1/image-tags").json()  # the first list: just that tag
    assert [t["name"] for t in p["tags"]] == ["1girl", "Blonde Hair", "Series"]
    assert [t["name"] for t in p["left_out"]] == ["multiple girls"]
    settings(marker_tag="Marker", gallery_never_copy=[], gallery_never_copy_tree=["Multiple_Girls"])
    p = api.get("/api/library/gallery/1/image-tags").json()
    assert [t["name"] for t in p["tags"]] == ["1girl"]
    assert [t["name"] for t in p["left_out"]] == ["Blonde Hair", "multiple girls", "Series"]  # (a parent isn't left out)
    assert run(start("apply"))["applied"] == 1
    assert names(fake, "1") == {"Already", "1girl"}


def test_never_copy_descendants_survive_a_loop_in_the_hierarchy(fake):
    fake.children = {"s": ["b"], "b": ["s"]}
    assert gallerytags.with_descendants(fake, {"series"}) == {"series", "blonde hair"}
    assert gallerytags.with_descendants(fake, set()) == set()


def test_jobs_from_before_the_second_list_still_run(fake):
    fake.children = {"mg": ["s"]}
    assert gallerytags.never_of({"marker_tag": "Marker", "never": ["multiple girls"]}, fake) == {"multiple girls"}
    assert gallerytags.never_of({"never": [], "never_tree": ["multiple girls"]}, fake) == {"multiple girls", "series"}


def test_the_remove_option_takes_off_only_never_copy_tags_a_copy_job_added(fake, settings):
    assert run(start("apply"))["applied"] == 1                       # adds 1girl, Series, Blonde Hair
    fake.galleries["1"]["tags"].append({"id": "x", "name": "Extra"})  # added by hand
    settings(marker_tag="Marker", gallery_never_copy=["multiple girls", "Series", "Extra"], gallery_remove_never=False)
    assert run(start("apply"))["applied"] == 0                       # off (the default): nothing taken off
    assert "Series" in names(fake, "1")

    settings(gallery_remove_never=True)
    dry = run(start("dry_run"))
    items = {it["image_id"]: it for it in batch.job_items(dry["id"], None, 100, 0)["items"]}
    assert [t["name"] for t in items["1"]["plan"]["removed"]] == ["Series"] and dry["applied"] == 1
    assert "Series" in names(fake, "1")                              # a dry run writes nothing

    job = run(start("apply"))
    assert job["applied"] == 1 and job["stats"]["top_removed"] == {"Series": 1}
    assert names(fake, "1") == {"Already", "1girl", "Blonde Hair", "Extra"}  # Extra was put on by hand: kept
    assert run(start("apply"))["applied"] == 0                       # nothing more to take off

    batch.set_status(job["id"], "undo")
    gallerytags.undo(batch.runner, job["id"])
    assert "Series" in names(fake, "1")                              # undo puts it back
    fake.galleries["1"]["tags"] = [t for t in fake.galleries["1"]["tags"] if t["id"] != "s"]
    fake.galleries["1"]["tags"].append({"id": "s", "name": "Series"})  # (still the first job's)
    assert run(start("apply"))["stats"]["top_removed"] == {"Series": 1}


def test_a_tag_a_copy_job_took_off_and_you_put_back_by_hand_stays(fake, settings):
    run(start("apply"))
    settings(marker_tag="Marker", gallery_never_copy=["multiple girls", "Series"], gallery_remove_never=True)
    run(start("apply"))
    assert "Series" not in names(fake, "1")
    fake.galleries["1"]["tags"].append({"id": "s", "name": "Series"})  # put back by hand
    assert run(start("apply"))["applied"] == 0 and "Series" in names(fake, "1")


def test_a_dry_run_cannot_be_undone(fake):
    job = run(start("dry_run"))
    with pytest.raises(ValueError):
        batch.set_status(job["id"], "undo")


def test_the_galleries_of_an_image_jobs_images(fake):
    now = time.time()
    c = db.conn()
    source = c.execute("""INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json)
                          VALUES (?, ?, 'done', 'auto_review', 'm', '{}', '{"rules": {}}')""", (now, now)).lastrowid
    for image_id, status in (("10", "applied"), ("11", "applied"), ("12", "skipped"), ("13", "queued")):
        c.execute("INSERT INTO job_items (job_id, image_id, status, processed_at) VALUES (?, ?, ?, ?)",
                  (source, image_id, status, now))
    fake.image_galleries = {"10": ["1"], "11": ["1", "4"], "12": ["2"], "13": ["2"]}
    job = run(start("dry_run", "job", filt={"job": source}))
    assert job["filter"] == {"scope": "job", "job": source}
    assert (job["total_estimate"], job["processed"]) == (2, 2)  # galleries 1 and 4: only images it tagged count
    with pytest.raises(ValueError):
        start("dry_run", "job", filt={"job": job["id"]})        # a gallery job isn't an image job


def test_pausing_stops_between_pages_and_resume_carries_on(fake, monkeypatch):
    monkeypatch.setattr(gallerytags, "PAGE_SIZE", 1)
    fake.on_read = lambda gid: batch.runner.request("pause") if gid == "1" else None
    job = run(start("apply"))
    assert (job["status"], job["processed"], job["cursor_last_id"]) == ("paused", 1, 1)
    fake.on_read = None
    batch.set_status(job["id"], "resume")
    job = run(job["id"])
    assert (job["status"], job["processed"], job["applied"]) == ("done", 3, 1)


def test_a_limit_stops_after_that_many_galleries(fake):
    job = run(start("dry_run", max_galleries=2))
    assert (job["status"], job["processed"], job["target"]) == ("done", 2, 2)


def test_a_gallery_page_previews_and_adds_the_tags(fake):
    api = TestClient(main.app)
    p = api.get("/api/library/gallery/1/image-tags").json()
    assert [t["name"] for t in p["tags"]] == ["1girl", "Blonde Hair", "Series"]
    assert p["rules"] == {"tag_pct": 50, "tagged_pct": 50, "min_tagged": 5, "performers": False, "tags": True}
    assert p["performer_rules"]["tag_pct"] == 25 and [x["name"] for x in p["performers"]] == ["Rem"]
    assert [t["name"] for t in p["left_out"]] == ["multiple girls"]
    gallerytags.change(fake, "1", ["s"], ["p1"], add=True)
    assert "Series" in names(fake, "1")
    gallerytags.change(fake, "1", ["s"], ["p1"], add=False)
    assert "Series" not in names(fake, "1") and fake.galleries["1"]["performers"] == []
    assert api.get("/api/library/gallery/99/image-tags").status_code == 404


def test_settings_check_the_gallery_rule(fake):
    api = TestClient(main.app)
    assert api.post("/api/settings", json={"gallery_tag_pct": 0}).status_code == 400
    assert api.post("/api/settings", json={"gallery_tag_pct": 60, "gallery_never_copy": "solo, 1girl"}).status_code == 200
    s = api.get("/api/settings").json()
    assert s["gallery_tag_pct"] == 60 and s["gallery_never_copy"] == ["solo", "1girl"]
    assert s["gallery_never_copy_tree"] == []  # (empty by default)
    assert api.post("/api/settings", json={"gallery_never_copy_tree": "multiple girls\nsmile"}).status_code == 200
    assert api.get("/api/settings").json()["gallery_never_copy_tree"] == ["multiple girls", "smile"]
    assert api.get("/api/batch/defaults").json()["gallery_rules"]["tag_pct"] == 60


def test_galleries_with_tags_to_add_are_remembered_from_each_check(fake):
    from app import pending
    run(start("dry_run"))
    assert pending.tags_waiting() == {"1": 3}            # 3 tags; 2 and 4 have nothing
    job = run(start("apply"))
    assert pending.tags_waiting() == {}                  # written
    batch.set_status(job["id"], "undo")
    gallerytags.undo(batch.runner, job["id"])
    assert pending.tags_waiting() == {"1": 3}            # taken off again
    TestClient(main.app).get("/api/library/gallery/1/image-tags")  # its page counts performers too
    assert pending.tags_waiting() == {"1": 4}
    gallerytags.change(fake, "1", ["g1", "s", "b"], ["p1", "p2"], add=True)
    TestClient(main.app).get("/api/library/gallery/1/image-tags")  # its page checks it again
    assert pending.tags_waiting() == {}
