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
