"""Copying image tags to studios and performers (app/ownertags.py): who qualifies, sampling, the
rule, jobs (dry run, writing, undo, an image job's studios) and a studio's page preview."""
import pytest
from fastapi.testclient import TestClient

from app import batch, main, ownertags
from app.ownertags import OwnerRules, plan

NAMES = {"m": "Marker", "ai": "AI Generated", "b": "Blonde Hair", "r": "Rare", "fav": "Favorite",
         "old": "Already", "g1": "1girl"}


def tags(*ids):
    return [{"id": i, "name": NAMES[i]} for i in ids]


def imgs(spec):
    return [{"tags": tags(*t)} for t in spec]


def test_who_qualifies():
    r = OwnerRules()
    assert r.needed(523_009) == 50 and r.needed(100) == 50   # big: 50 tagged images is enough
    assert r.needed(18) == 9 and r.needed(60) == 30          # smaller: half of them
    assert r.needed(4) == 5                                  # never fewer than 5 (so 4 images never do)


def test_the_rule_and_what_is_never_copied():
    images = imgs([("m", "ai", "b", "fav", "old", "g1")] * 30 + [("ai", "r", "g1")] * 20 + [("m",)] * 10)
    p = plan({"image_count": 100, "tags": tags("old")}, 60, images, OwnerRules(), "Marker", {"1girl"})
    assert (p["images"], p["tagged"], p["needed"], p["sampled"]) == (100, 50, 50, False)   # marker-only don't count
    assert [(t["name"], t["share"]) for t in p["tags"]] == [("AI Generated", 1.0), ("Blonde Hair", 0.6)]
    assert [t["name"] for t in p["already"]] == ["Already"] and [t["name"] for t in p["left_out"]] == ["1girl"]
    assert p["added"] == 2 and not p.get("few")   # Rare is on 20 of 50; Favorite and the marker never


def test_too_few_and_sampled():
    few = plan({"image_count": 1000, "tags": []}, 49, imgs([("b",)] * 49), OwnerRules(), "", set())
    assert few["few"] and few["tags"] == []
    # 10,000 tagged (by Stash's count), a sample of 100 of which 80 have more than the marker tag.
    p = plan({"image_count": 50_000, "tags": []}, 10_000, imgs([("b",)] * 80 + [("m",)] * 20), OwnerRules(), "Marker", set())
    assert p["sampled"] and p["counted"] == 80 and p["tagged"] == 8000 and [t["name"] for t in p["tags"]] == ["Blonde Hair"]


class FakeStash:
    """Studios and their images, answering the queries ownertags makes."""

    def __init__(self):
        self.studios = {}   # id -> {"id", "name", "image_count", "tags"}
        self.images = []    # {"id", "studio": id, "tags": [...]}
        self.writes = []
        self.children: dict[str, list[str]] = {}  # the tag hierarchy: tag id -> its child tag ids

    def add(self, sid, n_images, spec, own=()):
        self.studios[sid] = {"id": sid, "name": f"Studio {sid}", "image_count": n_images, "image_path": "", "tags": tags(*own)}
        for t in spec:
            self.images.append({"id": str(len(self.images) + 1), "studio": sid, "tags": tags(*t)})

    def close(self):
        pass

    def get_images(self, ids, fields=""):
        return [{"id": i["id"], "studio": {"id": i["studio"]}} for i in self.images if i["id"] in ids]

    def gql(self, query, v=None):
        v = v or {}
        if "findTags" in query:  # the tag tree, for the never-copy tags' descendants
            return {"findTags": {"tags": [{"id": i, "name": n, "children": [{"id": c} for c in self.children.get(i, [])]}
                                          for i, n in NAMES.items()]}}
        if "bulkStudioUpdate" in query:
            inp = v["i"]
            self.writes.append(inp)
            s = self.studios[inp["ids"][0]]
            have = [t["id"] for t in s["tags"]]
            ids = inp["tag_ids"]["ids"]
            have = have + [i for i in ids if i not in have] if inp["tag_ids"]["mode"] == "ADD" else [i for i in have if i not in ids]
            s["tags"] = tags(*have)
            return {"bulkStudioUpdate": []}
        if "findStudio(" in query:
            sid = v["f"]["studios"]["value"][0]
            mine = [i for i in self.images if i["studio"] == sid and i["tags"]]
            return {"findStudio": self.studios.get(v["id"]), "tagged": {"count": len(mine), "images": mine[:v["n"]]}}
        if "findImages" in query:  # listing who has tagged images, by id
            after = v["f"]["id"]["value"]
            page = [i for i in self.images if i["tags"] and int(i["id"]) > after][:ownertags.LIST_PAGE]
            return {"findImages": {"images": [{"id": i["id"], "studio": {"id": i["studio"]}} for i in page]}}
        raise AssertionError(query)


@pytest.fixture
def fake(monkeypatch, settings):
    settings(marker_tag="Marker", gallery_never_copy=["1girl"])
    f = FakeStash()
    from app import gallerytags
    monkeypatch.setattr(gallerytags, "StashClient", lambda s: f)
    monkeypatch.setattr(main, "stash", lambda: f)
    f.add("1", 500, [("m", "ai", "b", "g1")] * 60, own=("old",))  # gets AI Generated, Blonde Hair
    f.add("2", 500, [("b",)] * 10)                                # 10 tagged: too few (needs 50)
    f.add("3", 500, [("r",)] * 3)                                 # 3 tagged: not even checked
    f.add("4", 8, [("old",)] * 6, own=("old",))                   # small: 6 of 8 is enough; nothing new
    return f


def run(job_id) -> dict:
    ownertags.run(batch.runner, job_id, "studios")
    return batch.job_row(job_id)


def names(f, sid):
    return {t["name"] for t in f.studios[sid]["tags"]}


def test_a_dry_run_writes_nothing(fake):
    job = run(ownertags.create_job("studios", "dry_run", "tagged", {}, {}, None))
    assert job["kind"] == "studios" and job["status"] == "done"
    assert (job["total_estimate"], job["processed"], job["applied"], job["skipped"]) == (3, 3, 1, 2)
    assert fake.writes == []
    items = {it["image_id"]: it for it in batch.job_items(job["id"], None, 100, 0)["items"]}
    assert [t["name"] for t in items["1"]["plan"]["tags"]] == ["AI Generated", "Blonde Hair"]
    assert items["1"]["plan"]["name"] == "Studio 1"
    assert items["2"]["reasons"] == ["Too few tagged images: 10 of 500 (needs 50)"]
    assert job["stats"]["top"] == {"AI Generated": 1, "Blonde Hair": 1}


def test_the_second_never_copy_list_leaves_out_child_tags_too(fake, settings):
    fake.children = {"g1": ["b"]}  # Blonde Hair is under 1girl
    api = TestClient(main.app)
    p = api.get("/api/library/studio/1/image-tags").json()  # 1girl on the first list: just that tag
    assert [t["name"] for t in p["tags"]] == ["AI Generated", "Blonde Hair"]
    settings(marker_tag="Marker", gallery_never_copy=[], gallery_never_copy_tree=["1girl"])
    p = api.get("/api/library/studio/1/image-tags").json()
    assert [t["name"] for t in p["tags"]] == ["AI Generated"]
    assert sorted(t["name"] for t in p["left_out"]) == ["1girl", "Blonde Hair"]
    run(ownertags.create_job("studios", "apply", "tagged", {}, {}, None))
    assert names(fake, "1") == {"Already", "AI Generated"}


def test_the_remove_option_on_studios(fake, settings):
    run(ownertags.create_job("studios", "apply", "tagged", {}, {}, None))  # adds AI Generated, Blonde Hair
    settings(marker_tag="Marker", gallery_never_copy=["1girl", "Blonde Hair", "Already"], gallery_remove_never=True)
    job = run(ownertags.create_job("studios", "apply", "tagged", {}, {}, None))
    assert names(fake, "1") == {"Already", "AI Generated"}  # Already was on it before: kept
    batch.set_status(job["id"], "undo")
    ownertags.undo(batch.runner, job["id"], "studios")
    assert names(fake, "1") == {"Already", "AI Generated", "Blonde Hair"}


def test_writing_and_undo(fake):
    job = run(ownertags.create_job("studios", "apply", "tagged", {}, {}, None))
    assert job["applied"] == 1 and names(fake, "1") == {"Already", "AI Generated", "Blonde Hair"}
    fake.studios["1"]["tags"].append({"id": "r", "name": "Rare"})   # added by hand afterwards
    batch.set_status(job["id"], "undo")
    ownertags.undo(batch.runner, job["id"], "studios")
    job = batch.job_row(job["id"])
    assert job["status"] == "undone" and names(fake, "1") == {"Already", "Rare"}


def test_the_studios_of_an_image_jobs_images(fake, monkeypatch):
    monkeypatch.setattr(ownertags, "_source_job", lambda j: {"id": 7})
    monkeypatch.setattr(ownertags, "_source_images", lambda j: ["1", "70"])   # images of studios 1 and 2
    job = run(ownertags.create_job("studios", "dry_run", "job", {"job": 7}, {}, None))
    assert job["filter"] == {"scope": "job", "job": 7} and job["processed"] == 2 and job["applied"] == 1


def test_rules_are_checked(fake):
    with pytest.raises(ValueError):
        ownertags.create_job("studios", "apply", "tagged", {}, {"tag_pct": 0}, None)
    with pytest.raises(ValueError):
        ownertags.create_job("tags", "apply", "tagged", {}, {}, None)


def test_a_studio_page_previews_and_adds_the_tags(fake):
    api = TestClient(main.app)
    p = api.get("/api/library/studio/1/image-tags").json()
    assert [t["name"] for t in p["tags"]] == ["AI Generated", "Blonde Hair"] and p["rules"]["min_tagged"] == 50
    assert api.get("/api/library/studio/2/image-tags").json()["few"]
    assert api.get("/api/library/tag/1/image-tags").status_code == 404
    assert api.get("/api/owner-jobs/estimate?kind=studios").json() == {"count": 3}
    job = api.post("/api/owner-jobs", json={"kind": "performers", "mode": "dry_run"}).json()
    assert job["kind"] == "performers" and job["status"] == "pending"
    assert api.post("/api/owner-jobs", json={"kind": "studios", "scope": "nope"}).status_code == 400


def test_performers_have_their_own_never_copy_lists(fake, settings):
    from app import gallerytags
    s = settings(gallery_never_copy=["AI Generated"], gallery_never_copy_tree=["g1"],
                 performer_never_copy=["Blonde Hair"], performer_never_copy_tree=[])
    assert gallerytags.never_keys(s, None, "studios") == {"ai generated", "g1"}
    assert gallerytags.never_keys(s, None, "galleries") == {"ai generated", "g1"}
    assert gallerytags.never_keys(s, None, "performers") == {"blonde hair"}
    assert gallerytags.frozen_never(s, "performers")["never"] == ["Blonde Hair"]
    p = TestClient(main.app).get("/api/library/studio/1/image-tags").json()
    assert [t["name"] for t in p["tags"]] == ["1girl", "Blonde Hair"]  # a studio: the galleries' lists


def test_the_performer_lists_start_as_copies_of_the_old_shared_lists(tmp_path):
    import json
    from app import config
    config.CONFIG_PATH.write_text(json.dumps({"gallery_never_copy": ["solo", "Sound"], "gallery_never_copy_tree": ["smile"]}))
    config._settings = None
    s = config.get_settings()
    assert s.performer_never_copy == ["solo", "Sound"] and s.performer_never_copy_tree == ["smile"]
    s = config.save_settings({"performer_never_copy": "solo"})      # once saved, each list is its own
    assert s.performer_never_copy == ["solo"] and s.gallery_never_copy == ["solo", "Sound"]
    config._settings = None
    assert config.get_settings().performer_never_copy == ["solo"]
    config.CONFIG_PATH.write_text("{}")                             # a new install: the defaults
    config._settings = None
    assert config.get_settings().performer_never_copy == list(config.GALLERY_NEVER_COPY)
