"""Re-checking a job's review queue against Stash and settings as they are now (batch.py)."""
import pytest
from fastapi.testclient import TestClient

from app import batch, config, db, feedback
from app.main import app
from conftest import pred

M = "wd-vit-tagger-v3"
LOOSE = {"review_min_confident": 0}


def run(mode="auto_review", rules=None) -> int:
    job_id = batch.create_job(mode, "all", "", M, rules if rules is not None else dict(LOOSE), None)
    batch.runner._run(job_id)
    return job_id


def recheck(job_id) -> dict:
    batch.set_status(job_id, "recheck")
    batch.runner._run(job_id)
    return batch.job_row(job_id)


def statuses(job_id) -> dict[str, str]:
    return {it["image_id"]: it["status"] for it in batch.job_items(job_id, None, 1000, 0)["items"]}


@pytest.fixture
def queue(stash, model, settings):
    """Image 1 waits only for "cat ears"; 2 for "cat ears" and "dog ears"; 3 is applied."""
    settings(marker_tag="AI Tagged")
    stash.add_tag("long hair")
    for i in (1, 2, 3):
        stash.add_image(i)
    model.preds.update({
        "1": [pred("cat_ears", 0.9), pred("long_hair", 0.9)],
        "2": [pred("cat_ears", 0.9), pred("dog_ears", 0.88)],
        "3": [pred("long_hair", 0.95)],
    })
    job_id = run()
    assert statuses(job_id) == {"1": "queued", "2": "queued", "3": "applied"}
    return job_id


def test_creating_the_missing_tag_then_rechecking_applies_the_image(queue, stash):
    stash.add_tag("cat ears")
    job = recheck(queue)
    assert job["status"] == "done" and job["recheck"] is None
    assert statuses(queue) == {"1": "applied", "2": "queued", "3": "applied"}
    assert stash.tag_names(1) == {"cat ears", "long hair", "AI Tagged"}
    assert stash.tag_names(2) == set()
    assert (job["processed"], job["applied"], job["queued"]) == (3, 2, 1)
    assert job["stats"]["last_recheck"]["applied"] == 1 and job["stats"]["last_recheck"]["queued"] == 1
    assert job["stats"]["last_recheck"]["finished"] is True


def test_still_blocked_images_get_fresh_reasons_and_counts(queue, stash):
    stash.add_tag("cat ears")
    job = recheck(queue)
    item = next(it for it in batch.job_items(queue, "queued", 10, 0)["items"])
    assert item["reasons"] == ["New tag: dog ears (88%)"]
    assert job["stats"]["reasons"] == {"New tag": 1}
    assert job["stats"]["missing"] == {"tag:dog ears": 1}  # cat ears no longer missing
    assert batch.review_page(None, 1, 10) == (1, ["2"])


def test_rechecked_writes_are_undone_with_the_job(queue, stash):
    stash.add_tag("cat ears")
    recheck(queue)
    batch.set_status(queue, "undo")
    batch.runner._undo(queue)
    assert stash.tag_names(1) == set() and stash.tag_names(3) == set()


def test_hiding_a_tag_counts_at_once(queue, stash, settings):
    settings(blacklist=["cat_ears", "dog_ears"])  # hidden after the job froze its settings
    job = recheck(queue)
    assert statuses(queue)["1"] == "applied" and stash.tag_names(1) == {"long hair", "AI Tagged"}
    assert statuses(queue)["2"] == "skipped" and stash.tag_names(2) == {"AI Tagged"}
    assert job["waiting"] == 0


def test_current_accuracy_rules_apply(queue, stash):
    stash.add_tag("cat ears")
    feedback.set_rule(M, "tag:long_hair", no_auto=True)
    recheck(queue)
    assert stash.tag_names(1) == {"cat ears", "AI Tagged"}


def test_naming_stays_frozen(queue, stash, settings):
    settings(tag_prefix="booru:", marker_tag="Other")
    stash.add_tag("cat ears")
    recheck(queue)
    assert stash.tag_names(1) == {"cat ears", "long hair", "AI Tagged"}


def test_deleted_image_leaves_the_queue(queue, stash):
    del stash.images["1"]
    job = recheck(queue)
    item = batch.job_items(queue, "skipped", 10, 0)["items"][0]
    assert item["image_id"] == "1" and item["error"] == "No longer in Stash"
    assert job["stats"]["last_recheck"]["gone"] == 1
    assert batch.review_page(None, 1, 10) == (1, ["2"])


def test_changed_file_is_tagged_again(queue, stash, model):
    stash.add_tag("cat ears")
    stash.images["2"]["file"]["fingerprints"][0]["value"] = "new-md5"
    model.preds["2"] = [pred("long_hair", 0.99)]
    model.downloads.clear()
    recheck(queue)
    assert model.downloads == ["2"]
    assert statuses(queue)["2"] == "applied" and stash.tag_names(2) == {"long hair", "AI Tagged"}


def test_reviewed_images_are_left_alone(queue, stash):
    batch.mark_reviewed(["1"])
    stash.add_tag("cat ears")
    stash.add_tag("dog ears")
    recheck(queue)
    assert stash.tag_names(1) == set() and statuses(queue)["2"] == "applied"


def test_dry_run_recheck_writes_nothing(stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    job_id = run("dry_run")
    stash.add_tag("cat ears")
    stash.calls.clear()
    job = recheck(job_id)
    assert statuses(job_id) == {"1": "applied"} and stash.calls == []
    assert job["status"] == "done"


def test_pause_then_resume_carries_on(queue, stash, monkeypatch):
    monkeypatch.setattr(batch, "PAGE_SIZE", 1)
    stash.add_tag("cat ears")
    stash.add_tag("dog ears")
    finish = batch.runner._finish

    def finish_then_pause(*a, **k):
        out = finish(*a, **k)
        batch.runner.request("pause")
        return out

    monkeypatch.setattr(batch.runner, "_finish", finish_then_pause)
    batch.set_status(queue, "recheck")
    batch.runner._run(queue)
    job = batch.job_row(queue)
    assert job["status"] == "paused" and job["recheck"]["counts"]["applied"] == 1
    assert statuses(queue) == {"1": "applied", "2": "queued", "3": "applied"}
    monkeypatch.setattr(batch.runner, "_finish", finish)
    batch.set_status(queue, "resume")
    batch.runner._run(queue)
    job = batch.job_row(queue)
    assert job["status"] == "done" and job["recheck"] is None
    assert job["stats"]["last_recheck"]["applied"] == 2
    assert statuses(queue)["2"] == "applied"


def test_restart_skips_images_already_rechecked(queue, stash, model):
    batch.set_status(queue, "recheck")
    # Image 1 was re-checked (and stayed queued) before the server stopped.
    db.conn().execute("UPDATE job_items SET processed_at = ? WHERE job_id = ? AND image_id = '1'",
                      (batch.job_row(queue)["recheck"]["started"] + 1, queue))
    batch.runner._run(queue)
    assert batch.job_row(queue)["stats"]["last_recheck"]["queued"] == 1  # only image 2


def test_cancelling_a_paused_recheck_restores_the_job(queue):
    batch.set_status(queue, "recheck")
    assert batch.job_row(queue)["status"] == "pending"
    assert batch.set_status(queue, "cancel")["status"] == "done"
    assert batch.job_row(queue)["recheck"] is None


def test_cancelling_a_running_recheck_returns_a_paused_job_to_paused(queue, monkeypatch):
    db.conn().execute("UPDATE jobs SET status = 'paused' WHERE id = ?", (queue,))
    monkeypatch.setattr(batch, "PAGE_SIZE", 1)
    finish = batch.runner._finish

    def finish_then_cancel(*a, **k):
        out = finish(*a, **k)
        batch.runner.request("cancel")
        return out

    monkeypatch.setattr(batch.runner, "_finish", finish_then_cancel)
    batch.set_status(queue, "recheck")
    batch.runner._run(queue)
    job = batch.job_row(queue)
    assert job["status"] == "paused" and job["recheck"] is None
    assert job["stats"]["last_recheck"]["finished"] is False


def test_stash_read_failure_pauses_the_recheck(queue, stash, monkeypatch):
    from app.stash import StashError

    real, down = stash.get_images, [True]

    def get_images(ids):
        if down[0]:
            raise StashError("Cannot reach Stash")
        return real(ids)

    monkeypatch.setattr(stash, "get_images", get_images)
    batch.set_status(queue, "recheck")
    batch.runner._run(queue)
    job = batch.job_row(queue)
    assert job["status"] == "paused" and "Cannot reach Stash" in job["error"] and job["recheck"]
    down[0] = False
    stash.add_tag("cat ears")
    batch.set_status(queue, "resume")
    batch.runner._run(queue)
    assert batch.job_row(queue)["status"] == "done" and statuses(queue)["1"] == "applied"


def test_recheck_refusals(queue, stash, model):
    pending = batch.create_job("dry_run", "all", "", M, LOOSE, None)
    with pytest.raises(ValueError, match="Pause the job"):
        batch.set_status(pending, "recheck")
    nothing = run("auto_only")
    with pytest.raises(ValueError, match="No images are waiting"):
        batch.set_status(nothing, "recheck")


def test_recheck_endpoint(queue, stash):
    api = TestClient(app)
    r = api.post(f"/api/jobs/{queue}/recheck")
    assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["recheck"]["total"] == 2
    assert api.post(f"/api/jobs/{queue}/recheck").status_code == 400


# ---- every job at once --------------------------------------------------------------
def run_all(**kw) -> dict:
    """recheck_all(), then run the queued re-checks the way the runner would (oldest first)."""
    out = batch.recheck_all(**kw)
    for job_id in out["started"]:
        batch.runner._run(job_id)
    return out


def test_recheck_all_covers_every_writing_job_once_per_image(stash, model, settings):
    settings(marker_tag="AI Tagged")
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    first = run()
    stash.add_image(2)
    model.preds["2"] = [pred("dog_ears", 0.9)]
    db.conn().execute("UPDATE jobs SET status = 'paused' WHERE id = ?", (first,))
    second = run()  # lists images 1 and 2: image 1 now waits in both jobs
    stash.add_tag("cat ears")
    stash.add_tag("dog ears")
    out = run_all()
    # Image 1 waits in both jobs, so it's the newer job's: the first has nothing of its own left.
    assert out == {"started": [second], "images": 2, "skipped": []}
    assert stash.tag_names(1) == {"cat ears", "AI Tagged"} and stash.tag_names(2) == {"dog ears", "AI Tagged"}
    assert batch.review_page(None, 1, 10)[0] == 0
    assert batch.job_row(first)["status"] == "paused" and batch.job_row(second)["status"] == "done"


def test_shared_image_is_rechecked_by_the_newest_job(stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9), pred("smile", 0.9)]
    old = run()
    new = run("auto_review", {"review_min_confident": 3})  # stricter: wants 3 confident tags
    stash.add_tag("cat ears")
    stash.add_tag("smile")
    out = run_all()
    assert out["started"] == [new]  # the old job, whose rules would apply it, leaves it alone
    assert batch.job_row(old)["status"] == "done" and batch.job_row(old)["recheck"] is None
    assert stash.tag_names(1) == set()
    item = batch.job_items(new, "queued", 10, 0)["items"][0]
    assert item["reasons"] == ["Only 2 confident tags"]


def test_running_and_busy_jobs_are_left_out_and_named(stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    running, retrying = run(), run()
    db.conn().execute("UPDATE jobs SET status = 'running' WHERE id = ?", (running,))
    db.conn().execute("UPDATE jobs SET status = 'paused', retry_failed = 1 WHERE id = ?", (retrying,))
    out = batch.recheck_all()
    assert out["started"] == [] and out["images"] == 0
    assert out["skipped"] == [{"id": running, "reason": "is running: pause it to include its queue"},
                              {"id": retrying, "reason": "is retrying its failed images"}]


def test_dry_runs_only_when_asked(stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    dry = run("dry_run")
    assert batch.recheck_all()["started"] == []
    stash.add_tag("cat ears")
    out = run_all(include_dry_runs=True)
    assert out["started"] == [dry] and statuses(dry) == {"1": "applied"}


def test_paused_recheck_is_resumed_by_recheck_all(queue, stash):
    batch.set_status(queue, "recheck")
    batch.set_status(queue, "pause")  # pending -> paused, re-check kept
    started = batch.job_row(queue)["recheck"]["started"]
    stash.add_tag("cat ears")
    out = run_all()
    assert out["started"] == [queue] and out["images"] == 2
    assert batch.job_row(queue)["stats"]["last_recheck"]["applied"] == 1
    assert started  # the same re-check carried on


def test_review_recheck_endpoint(queue, stash):
    api = TestClient(app)
    assert api.post("/api/review/recheck", json={}).json() == {"started": [queue], "images": 2, "skipped": []}
    db.conn().execute("UPDATE jobs SET status = 'done', recheck_json = NULL WHERE id = ?", (queue,))
    assert api.post("/api/review/recheck", json={"job": queue}).json()["images"] == 2
    assert api.post("/api/review/recheck", json={"job": queue}).status_code == 400  # already queued
    assert api.post("/api/review/recheck", json={"job": 999}).status_code == 404


def test_recheck_all_starts_each_job_with_images_of_its_own(stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    first = run()
    stash.add_image(2)
    model.preds["2"] = [pred("dog_ears", 0.9)]
    second = batch.create_job("auto_review", "all", "", M, LOOSE, None)
    db.conn().execute("UPDATE jobs SET cursor_last_id = 1 WHERE id = ?", (second,))  # lists image 2 only
    batch.runner._run(second)
    stash.add_tag("cat ears")
    stash.add_tag("dog ears")
    assert run_all() == {"started": [first, second], "images": 2, "skipped": []}
    assert batch.review_page(None, 1, 10)[0] == 0


def test_get_images_leaves_out_deleted_ones_in_one_extra_lookup(stash):
    from conftest import make_image
    stash.images.update({str(i): make_image(i) for i in (1, 2, 3)})
    asked = []
    real = stash.gql
    stash.gql = lambda q, v=None: (asked.append(q), real(q, v))[1]
    assert [i["id"] for i in stash.get_images(["3", "9", "1", "8"])] == ["3", "1"]
    assert len(asked) == 3  # the failed request, which still exist, then those
    assert stash.get_images(["9"]) == []
