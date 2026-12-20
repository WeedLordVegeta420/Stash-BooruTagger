"""Batch jobs end to end: real job runner, fake Stash and fake model (app/batch.py).

Jobs are run synchronously with runner._run / runner._undo instead of the background thread.
"""
import json

import pytest

from app import batch, db, feedback
from app.matching import fingerprint
from conftest import SERIES, WIKI, pred

M = "wd-vit-tagger-v3"
LOOSE = {"review_min_confident": 0}


def run(mode="auto_review", rules=None, filter_mode="all", max_images=None) -> dict:
    job_id = batch.create_job(mode, filter_mode, "", M, rules if rules is not None else dict(LOOSE), max_images)
    batch.runner._run(job_id)
    return batch.job_row(job_id)


def items(job_id) -> dict[str, dict]:
    return {it["image_id"]: it for it in batch.job_items(job_id, None, 1000, 0)["items"]}


def undo(job_id, delete_created=False) -> dict:
    batch.set_status(job_id, "undo", delete_created)
    batch.runner._undo(job_id)
    return batch.job_row(job_id)


@pytest.fixture
def library(stash, model, settings):
    """Image 1: confident existing tags. 2: a confident tag missing from Stash. 3: nothing confident.
    Image 1 already has "smile"."""
    settings(marker_tag="AI Tagged")
    t = {n: stash.add_tag(n) for n in ("long hair", "smile", "blue eyes")}
    stash.add_image(1, tags=[t["smile"]])
    stash.add_image(2)
    stash.add_image(3)
    model.preds.update({
        "1": [pred("long_hair", 0.95), pred("smile", 0.9), pred("blue_eyes", 0.6)],
        "2": [pred("cat_ears", 0.92), pred("long_hair", 0.9)],
        "3": [pred("blue_eyes", 0.5)],
    })
    return t


# ---- modes ------------------------------------------------------------------------
def test_dry_run_writes_nothing_but_records_the_plan(library, stash):
    job = run("dry_run")
    assert job["status"] == "done"
    assert (job["processed"], job["applied"], job["queued"], job["skipped"]) == (3, 1, 1, 1)
    assert stash.calls == []
    res = items(job["id"])
    assert res["1"]["status"] == "applied"
    assert [t["name"] for t in res["1"]["plan"]["tags"]] == ["long hair"]
    assert res["2"]["status"] == "queued" and res["2"]["reasons"] == ["New tag: cat ears (92%)"]
    assert res["3"]["status"] == "skipped"


def test_auto_review_applies_confident_tags_and_leaves_queued_images_alone(library, stash):
    job = run("auto_review")
    assert (job["applied"], job["queued"], job["skipped"], job["failed"]) == (1, 1, 1, 0)
    assert stash.tag_names(1) == {"smile", "long hair", "AI Tagged"}
    assert stash.tag_names(2) == set()                      # queued: untouched, not even the marker
    assert stash.tag_names(3) == {"AI Tagged"}              # checked, nothing confident: marker only
    added = json.loads(db.conn().execute(
        "SELECT added_tag_ids FROM job_items WHERE job_id = ? AND image_id = '1'", (job["id"],)).fetchone()[0])
    assert set(added) == {library["long hair"], stash.tag_id("AI Tagged")}  # "smile" was already there
    assert job["stats"]["created"]["tags"] == {stash.tag_id("AI Tagged"): "AI Tagged"}
    assert job["stats"]["missing"] == {"tag:cat ears": 1}
    assert job["waiting"] == 1


def test_top_tags_count_only_applied_images(library):
    assert run("auto_review")["stats"]["top"] == {"long hair": 1}


def test_auto_only_writes_queued_images_too(library, stash):
    job = run("auto_only")
    assert (job["applied"], job["queued"]) == (2, 0)
    assert stash.tag_names(2) == {"long hair", "AI Tagged"}  # cat ears is missing and not created


def test_auto_create_makes_tags_with_wiki_descriptions(library, stash):
    WIKI["cat_ears"] = {"text": "Ears of a cat.", "url": "https://danbooru.donmai.us/wiki_pages/cat_ears"}
    job = run("auto_review", {**LOOSE, "auto_create_threshold": 0.9})
    cat = stash.tag_id("cat ears")
    assert cat and "cat ears" in stash.tag_names(2)
    assert stash.tags[cat]["description"].startswith("Ears of a cat.\n\nSource: https://danbooru")
    assert stash.tags[stash.tag_id("AI Tagged")]["description"] is None  # the marker gets none
    assert cat in job["stats"]["created"]["tags"]


def test_characters_become_performers_with_their_series(stash, model, settings):
    settings(series_parent_tag="Copyright")
    rem = stash.add_performer("Rem", "re:zero")
    stash.add_image(1)
    stash.add_image(2)
    SERIES["rem_(re:zero)"] = [{"name": "re:zero", "frequency": 0.99}]
    SERIES["emilia_(re:zero)"] = [{"name": "re:zero", "frequency": 0.99}]
    model.preds.update({"1": [pred("rem_(re:zero)", 0.97, "character")],
                        "2": [pred("emilia_(re:zero)", 0.99, "character")]})
    job = run("auto_review", {**LOOSE, "auto_create_threshold": 0.96})
    assert stash.performer_names(1) == {"Rem"}
    assert stash.tag_names(1) == {"re:zero"}
    series = stash.tag_id("re:zero")
    assert stash.tags[series]["parent_ids"] == [stash.tag_id("Copyright")]
    emilia = next(p for p in stash.performers.values() if p["name"] == "Emilia")
    assert emilia["disambiguation"] == "re:zero" and emilia["alias_list"] == ["emilia_(re:zero)"]
    assert stash.performer_names(2) == {"Emilia"}
    assert set(job["stats"]["created"]["performers"].values()) == {"Emilia (re:zero)"}
    assert rem not in job["stats"]["created"]["performers"]


def test_per_tag_rules_apply_to_jobs(library, stash):
    feedback.set_rule(M, "tag:long_hair", no_auto=True)
    run("auto_review")
    assert "long hair" not in stash.tag_names(1)


def test_min_confident_queues_thin_images(library, stash):
    job = run("auto_review", {"review_min_confident": 3})
    res = items(job["id"])
    assert res["1"]["reasons"] == ["Only 2 confident tags"]  # smile (on image) + long hair
    assert res["3"]["status"] == "queued"
    assert stash.calls == []


# ---- predictions & failures ----------------------------------------------------------
def test_saved_predictions_are_reused(library, stash, model):
    db.put_predictions(M, [("1", fingerprint(stash.get_image("1")), [pred("blue_eyes", 0.99)])])
    run("auto_review")
    assert "1" not in model.downloads and set(model.downloads) == {"2", "3"}
    assert "blue eyes" in stash.tag_names(1)
    assert db.get_prediction(M, "2", fingerprint(stash.get_image("2"))) == model.preds["2"]


def test_broken_image_fails_alone_and_retry_redoes_it(library, stash, model):
    model.broken.add("1")
    job = run("auto_review")
    assert (job["processed"], job["failed"]) == (3, 1)
    assert "OSError" in items(job["id"])["1"]["error"]
    model.broken.clear()
    batch.set_status(job["id"], "retry")
    batch.runner._run(job["id"])
    job = batch.job_row(job["id"])
    assert (job["status"], job["processed"], job["failed"], job["applied"]) == ("done", 3, 0, 1)
    assert "long hair" in stash.tag_names(1)


def test_stash_refusing_writes_pauses_the_job_and_retry_recovers(stash, model, settings):
    t = stash.add_tag("smile")
    for i in range(1, 13):
        stash.add_image(i)
        model.preds[str(i)] = [pred("smile", 0.9)]
    stash.fail_writes = 999
    job = run("auto_review")
    assert job["status"] == "paused" and "failed writes" in job["error"]
    assert job["failed"] == 12 and job["applied"] == 0
    stash.fail_writes = 0
    batch.set_status(job["id"], "retry")
    batch.runner._run(job["id"])
    job = batch.job_row(job["id"])
    assert job["failed"] == 0 and job["applied"] == 12
    assert job["status"] == "paused"  # the listing itself never finished: Resume carries on
    batch.set_status(job["id"], "resume")
    batch.runner._run(job["id"])
    assert batch.job_row(job["id"])["status"] == "done"
    assert all(t in stash.images[str(i)]["tag_ids"] for i in range(1, 13))


def test_pause_request_stops_before_the_next_page(library, stash, monkeypatch):
    monkeypatch.setattr(batch, "PAGE_SIZE", 2)
    finish = batch.runner._finish

    def finish_then_pause(*a, **k):
        out = finish(*a, **k)
        batch.runner.request("pause")  # as if Pause was clicked while the first page was scored
        return out

    monkeypatch.setattr(batch.runner, "_finish", finish_then_pause)
    job_id = batch.create_job("auto_review", "all", "", M, LOOSE, None)
    batch.runner._run(job_id)
    job = batch.job_row(job_id)
    assert job["status"] == "paused" and job["processed"] == 2
    monkeypatch.setattr(batch.runner, "_finish", finish)
    batch.set_status(job_id, "resume")
    batch.runner._run(job_id)
    assert batch.job_row(job_id)["processed"] == 3


# ---- image selection ---------------------------------------------------------------
def test_max_images(library):
    assert run("dry_run", max_images=2)["processed"] == 2


def test_resume_continues_after_the_cursor(library, stash, model):
    job = run("dry_run", max_images=2)
    db.conn().execute("UPDATE jobs SET max_images = NULL, status = 'pending' WHERE id = ?", (job["id"],))
    model.downloads.clear()
    batch.runner._run(job["id"])
    assert model.downloads == ["3"] and batch.job_row(job["id"])["processed"] == 3


def test_unmarked_filter_skips_images_with_the_marker(library, stash):
    run("auto_review")
    job = run("dry_run", filter_mode="unmarked")
    assert set(items(job["id"])) == {"2"}


def test_create_job_validation(stash, settings):
    with pytest.raises(ValueError, match="marker tag"):
        batch.create_job("dry_run", "unmarked", "", M, {}, None)
    with pytest.raises(ValueError):
        batch.create_job("bogus", "all", "", M, {}, None)
    with pytest.raises(ValueError):
        batch.create_job("dry_run", "nope", "", M, {}, None)
    with pytest.raises(ValueError):
        batch.create_job("dry_run", "all", "", "no-such-model", {}, None)


def test_settings_are_frozen_with_the_job(library, stash, settings):
    job_id = batch.create_job("auto_review", "all", "", M, LOOSE, None)
    settings(marker_tag="Changed Later")
    batch.runner._run(job_id)
    assert "AI Tagged" in stash.tag_names(3) and stash.tag_id("Changed Later") is None


# ---- undo ---------------------------------------------------------------------------
def test_undo_removes_exactly_what_the_job_added(library, stash):
    job = run("auto_review")
    job = undo(job["id"])
    assert job["status"] == "undone" and job["stats"]["undo"]["images"] == 2
    assert stash.tag_names(1) == {"smile"}  # kept: it was there before the job
    assert stash.tag_names(3) == set()
    assert stash.tag_id("AI Tagged")  # created tags stay unless asked
    assert {it["status"] for it in items(job["id"]).values()} == {"undone", "queued"}


def test_undo_can_delete_created_tags_nothing_uses(library, stash):
    WIKI.clear()
    job = run("auto_review", {**LOOSE, "auto_create_threshold": 0.9})
    other = stash.add_image(50)
    stash.images[other]["tag_ids"].append(stash.tag_id("cat ears"))  # tagged by hand meanwhile
    job = undo(job["id"], delete_created=True)
    assert stash.tag_id("AI Tagged") is None
    assert stash.tag_id("cat ears")  # still used by image 50
    assert job["stats"]["undo"]["deleted"]["tags"] == ["AI Tagged"]


def test_undo_survives_a_deleted_image(library, stash):
    job = run("auto_review")
    del stash.images["3"]
    assert undo(job["id"])["status"] == "undone"
    assert stash.tag_names(1) == {"smile"}


def test_dry_runs_cannot_be_undone(library):
    job = run("dry_run")
    with pytest.raises(ValueError, match="nothing to undo"):
        batch.set_status(job["id"], "undo")


# ---- review queue -------------------------------------------------------------------
def test_review_queue_lists_writing_jobs_only(library):
    dry = run("dry_run")
    real = run("auto_review")
    assert batch.review_page(None, 1, 50) == (1, ["2"])
    assert batch.review_page(dry["id"], 1, 50) == (1, ["2"])
    info = batch.review_info("2")
    assert info["job_id"] == real["id"] and info["reasons"] == ["New tag: cat ears (92%)"]
    assert batch.review_jobs()["all"] == 1


def test_saving_an_image_takes_it_out_of_every_queue(library):
    a, b = run("auto_review"), run("auto_review")
    assert batch.mark_reviewed(["2"]) == 2
    assert batch.review_page(None, 1, 50) == (0, [])
    assert items(a["id"])["2"]["reviewed"] is not None
    assert batch.mark_reviewed(["2"]) == 0


def test_a_later_job_writing_an_image_clears_older_queues(library, stash):
    first = run("auto_review")
    stash.add_tag("cat ears")
    run("auto_review")
    assert batch.job_row(first["id"])["waiting"] == 0


def test_a_job_can_leave_out_the_marker_tag(library, stash):
    job = run("auto_review", {**LOOSE, "no_marker": True})
    assert job["rules"]["no_marker"] is True
    assert stash.tag_names(1) == {"smile", "long hair"}  # its tags, no marker
    assert stash.tag_names(3) == set()                   # checked, nothing confident: nothing at all
    assert stash.tag_id("AI Tagged") is None             # not even created
    assert batch.Rules.defaults().no_marker is False     # a new job adds it unless asked


def test_a_characters_only_job_leaves_older_queues_alone(library, stash):
    first = run("auto_review")
    waiting = batch.job_row(first["id"])["waiting"]
    assert waiting
    run("auto_review", {"characters_only": True})
    assert batch.job_row(first["id"])["waiting"] == waiting


def test_undone_jobs_leave_the_queue(library):
    job = run("auto_review")
    undo(job["id"])
    assert batch.review_page(None, 1, 50)[0] == 0


def test_mark_auto_flags_what_the_job_would_apply(library):
    job = run("dry_run", {**LOOSE, "auto_create_threshold": 0.9})
    plan = items(job["id"])["2"]["plan"]
    preds = [{"kind": "tag", "match_id": library["long hair"], "display": "long hair"},
             {"kind": "tag", "match_id": None, "display": "cat ears"},
             {"kind": "tag", "match_id": library["smile"], "display": "smile"}]
    batch.mark_auto(preds, plan)
    assert [p.get("auto", False) for p in preds] == [True, True, False]


def test_delete_job(library):
    job = run("auto_review")
    assert batch.delete_job(job["id"]) == {"deleted": job["id"], "items": 3}
    assert batch.job_row(job["id"]) is None
    assert batch.review_page(None, 1, 50)[0] == 0
    pending = batch.create_job("dry_run", "all", "", M, LOOSE, None)
    with pytest.raises(ValueError, match="Pause or cancel"):
        batch.delete_job(pending)


def test_a_job_counts_its_images_again_when_it_starts(library, stash):
    # Made while another job is queued: by the time it runs, that job has tagged one of its images.
    job_id = batch.create_job("auto_review", "untagged", "", M, dict(LOOSE), None)
    assert batch.job_row(job_id)["total_estimate"] == 2
    stash.images["2"]["tag_ids"] = [library["long hair"]]
    stash.add_image(4)
    stash.add_image(5)
    stash.images["5"]["tag_ids"] = [library["smile"]]
    batch.runner._run(job_id)
    job = batch.job_row(job_id)
    assert job["total_estimate"] == 2 and job["processed"] == 2  # images 3 and 4


def test_a_resumed_job_counts_what_it_did_and_what_is_left(library, stash):
    job_id = batch.create_job("auto_review", "all", "", M, dict(LOOSE), None)
    batch._update(job_id, processed=1, cursor_last_id=1)  # (as if paused after image 1)
    stash.add_image(4)
    batch.runner._run(job_id)
    assert batch.job_row(job_id)["total_estimate"] == 4


# ---- a job on one gallery's images (started from its page) -------------------------
def test_a_job_on_one_gallery_tags_only_its_images(stash, model, settings):
    from fastapi.testclient import TestClient
    from app import main
    settings(marker_tag="AI Tagged")
    stash.add_tag("long hair")
    stash.add_image(1, galleries=["7"])
    stash.add_image(2, galleries=["8"])
    stash.add_image(3, galleries=["7", "8"])
    for i in ("1", "2", "3"):
        model.preds[i] = [pred("long_hair", 0.95)]
    client = TestClient(main.app)
    assert client.get("/api/library/gallery/7/tag-job").json() == {"job": None}
    job = client.post("/api/jobs", json={"mode": "auto_only", "filter_mode": "all", "q": "", "model": M, "rules": LOOSE,
                                         "gallery": "7", "gallery_name": "Seven"}).json()
    assert job["filter"]["gallery"] == "7" and job["filter"]["gallery_name"] == "Seven" and job["total_estimate"] == 2
    batch.runner._run(job["id"])
    assert set(items(job["id"])) == {"1", "3"}                     # not image 2 (another gallery)
    got = client.get("/api/library/gallery/7/tag-job").json()["job"]
    assert got["id"] == job["id"] and got["status"] == "done" and got["applied"] == 2
    assert client.get("/api/library/gallery/8/tag-job").json() == {"job": None}
    # The count the job form shows covers the gallery too.
    assert client.get("/api/images/count", params={"mode": "all", "gallery": "7"}).json()["count"] == 2
