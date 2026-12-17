"""The Missing tags manager (app/missing.py), fed by real batch jobs."""
import pytest

from app import batch, config, db, missing
from conftest import SERIES, WIKI, pred

M = "wd-vit-tagger-v3"


def run(mode="auto_review"):
    job_id = batch.create_job(mode, "all", "", M, {"review_min_confident": 0}, None)
    batch.runner._run(job_id)
    return job_id


@pytest.fixture
def queued(stash, model, settings):
    """Images 1-3 need "cat ears", image 3 also a new performer and its series."""
    settings(series_parent_tag="Copyright")
    for i in (1, 2, 3):
        stash.add_image(i)
    SERIES["emilia_(re:zero)"] = [{"name": "re:zero", "frequency": 0.99}]
    model.preds.update({
        "1": [pred("cat_ears", 0.9)],
        "2": [pred("cat_ears", 0.95)],
        "3": [pred("emilia_(re:zero)", 0.96, "character"), pred("cat_ears", 0.88)],
    })


def entries(job_id=None):
    return {(it["kind"], it["name"]): it for it in missing.collect(job_id)["items"]}


def test_collect_ranks_by_images_waiting(queued):
    run()
    data = missing.collect()
    assert data["waiting"] == 3
    assert [(it["kind"], it["name"], it["images"]) for it in data["items"]] == [
        ("tag", "cat ears", 3), ("performer", "Emilia (re:zero)", 1), ("series", "re:zero", 1)]
    cat = data["items"][0]
    assert cat["booru"] == "cat_ears" and cat["sample_ids"] == ["1", "2", "3"]


def test_each_image_counts_once_across_jobs(queued):
    first = run()
    run()
    assert entries()[("tag", "cat ears")]["images"] == 3
    assert entries(first)[("tag", "cat ears")]["images"] == 3


def test_reviewed_images_and_dry_runs_follow_the_queue_rules(queued):
    dry = run("dry_run")
    assert entries(dry)  # a dry run's own queue
    run()
    batch.mark_reviewed(["1", "2"])
    assert entries()[("tag", "cat ears")]["images"] == 1


def test_create_tag_series_and_performer(queued, stash):
    run()
    WIKI["cat_ears"] = {"text": "Cat ears.", "url": "https://d/cat_ears"}
    results = missing.create(stash, list(entries().values()))
    assert [r["result"] for r in results] == ["created with description", "created", "created"]
    assert stash.tags[stash.tag_id("cat ears")]["description"].startswith("Cat ears.")
    assert stash.tags[stash.tag_id("re:zero")]["parent_ids"] == [stash.tag_id("Copyright")]
    emilia = next(p for p in stash.performers.values() if p["name"] == "Emilia")
    assert emilia["alias_list"] == ["emilia_(re:zero)"] and emilia["disambiguation"] == "re:zero"
    # Created entries now show as handled; creating again is a no-op.
    states = {it["name"]: it["state"] for it in missing.with_state(list(entries().values()), stash)}
    assert set(states.values()) == {"exists"}
    assert missing.create(stash, [entries()[("tag", "cat ears")]])[0]["result"] == "already exists"


def test_alias_makes_the_entry_match(queued, stash):
    run()
    kitty = stash.add_tag("Kitty Ears")
    rem = stash.add_performer("Emilia-tan")
    e = entries()
    assert missing.alias(stash, e[("tag", "cat ears")], kitty)["result"] == "alias of Kitty Ears"
    missing.alias(stash, e[("performer", "Emilia (re:zero)")], rem)
    assert stash.lookup_tag("cat ears")["id"] == kitty
    assert stash.performers[rem]["alias_list"] == ["emilia_(re:zero)"]
    states = {it["name"]: it["state"] for it in missing.with_state(list(entries().values()), stash)}
    assert states == {"cat ears": "exists", "Emilia (re:zero)": "exists", "re:zero": "missing"}


def test_hide_and_unhide(queued, stash):
    run()
    cat = entries()[("tag", "cat ears")]
    assert missing.hide([cat, cat]) == 1
    assert config.get_settings().blacklist == ["cat_ears"]
    assert missing.with_state([dict(cat)], stash)[0]["state"] == "hidden"
    assert missing.hide([cat]) == 0
    assert missing.unhide([cat]) == 1
    assert config.get_settings().blacklist == []


def test_page_filters_and_pages(queued, stash):
    run()
    p = missing.page(None, stash, per_page=25)
    assert (p["total"], p["missing"], p["matching"], p["pages"]) == (3, 3, 3, 1)
    assert [it["name"] for it in missing.page(None, stash, kind="series")["items"]] == ["re:zero"]
    assert [it["name"] for it in missing.page(None, stash, q="cat_ea")["items"]] == ["cat ears"]
    missing.hide([entries()[("tag", "cat ears")]])
    assert missing.page(None, stash, show="handled")["matching"] == 1
    assert missing.page(None, stash, page_no=99)["page"] == 1
    assert missing.page(None, stash, per_page=7)["per_page"] == 50


def test_cache_reused_for_routine_changes_but_not_major_ones(queued, stash):
    job = run()
    first = missing.collect_cached()
    batch.mark_reviewed(["1"])  # routine change
    assert missing.collect_cached() is first
    batch.delete_job(job)  # major change: rebuilt at once
    assert missing.collect_cached()["items"] == []


# ---- the queue_missing index of plans (kept so this page needn't read every plan) ---------------
def rows():
    return sorted(tuple(r) for r in db.conn().execute("SELECT job_id, image_id, kind, name FROM queue_missing"))


def test_a_recheck_replaces_an_images_entries(queued, stash):
    job = run()
    assert len(rows()) == 5  # cat ears ×3, Emilia, re:zero
    stash.add_tag("cat ears")
    batch.set_status(job, "recheck")
    batch.runner._run(job)
    # Images 1 and 2 were applied: their entries no longer count; image 3 still waits on the rest.
    assert entries().keys() == {("performer", "Emilia (re:zero)"), ("series", "re:zero")}
    assert len(rows()) == 2


def test_deleting_a_job_drops_its_entries(queued):
    keep, gone = run(), run()
    batch.delete_job(gone)
    assert {r[0] for r in rows()} == {keep}
    assert entries()[("tag", "cat ears")]["images"] == 3


def test_an_older_database_fills_the_index_from_its_plans(queued, monkeypatch):
    run()
    before = missing.collect()
    c = db.conn()
    c.execute("DROP TABLE queue_missing")
    c.close()
    monkeypatch.setattr(db._local, "conn", None)
    monkeypatch.setattr(db, "_initialised", False)
    assert missing.collect() == before


# ---- create all missing (a background job) ----------------------------------------------------
def wait_for_create_all():
    import time
    for _ in range(200):
        if not missing.create_all_status()["running"]:
            return missing.create_all_status()
        time.sleep(0.02)
    raise AssertionError("still running")


@pytest.fixture
def fresh_job(monkeypatch):
    monkeypatch.setattr(missing, "_job", {"running": False, "done": 0, "total": 0, "created": 0, "failed": 0, "error": None,
                                          "last": None, "stopping": False, "finished": None, "scope": None})


def test_create_all_creates_whats_still_missing_and_leaves_the_handled(queued, stash, fresh_job):
    run()
    missing.hide([entries()[("series", "re:zero")]])  # handled first: hidden...
    assert missing.page(None, stash)["missing_matching"] == 2
    s = missing.start_create_all(stash)
    assert s["running"] and s["total"] == 2
    s = wait_for_create_all()
    assert (s["done"], s["created"], s["failed"]) == (2, 2, 0)
    assert stash.tag_id("cat ears") and any(p["name"] == "Emilia" for p in stash.performers.values())
    assert stash.tag_id("re:zero") is None  # (hidden: not created)
    assert missing.page(None, stash)["missing"] == 0
    with pytest.raises(ValueError, match="Nothing is missing"):
        missing.start_create_all(stash)


def test_create_all_follows_the_filters_and_can_stop(queued, stash, fresh_job, monkeypatch):
    run()
    s = missing.start_create_all(stash, kind="tag")
    assert s["total"] == 1
    wait_for_create_all()
    assert stash.tag_id("cat ears") and not any(p["name"] == "Emilia" for p in stash.performers.values())
    # Stop: the one being created finishes, the rest are left.
    import threading
    gate = threading.Event()
    real = missing.create
    monkeypatch.setattr(missing, "create", lambda client, items: (gate.wait(5), real(client, items))[1])
    s = missing.start_create_all(stash)
    assert s["total"] == 2
    missing.stop_create_all()
    gate.set()
    s = wait_for_create_all()
    assert s["done"] == 1 and s["scope"] == {"job": None, "kind": "", "q": ""}


def test_create_all_routes(queued, stash, fresh_job, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    run()
    monkeypatch.setattr("app.main.stash", lambda: stash)
    api = TestClient(app)
    assert api.post("/api/missing/create-all", json={"kind": "nonsense"}).status_code == 400
    assert api.post("/api/missing/create-all", json={"q": "cat"}).json()["total"] == 1
    wait_for_create_all()
    assert api.get("/api/missing/create-all").json()["created"] == 1
    assert api.post("/api/missing/create-all", json={"q": "cat"}).status_code == 409  # nothing left there
    assert api.post("/api/missing/create-all/stop").json()["running"] is False
