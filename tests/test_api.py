"""HTTP endpoints the UI calls (app/main.py), with the fake Stash and fake model."""
import pytest
from fastapi.testclient import TestClient

from app import batch, config, db, feedback
from app.main import app
from app.matching import fingerprint
from conftest import WIKI, pred

M = "wd-vit-tagger-v3"


@pytest.fixture
def api(stash, model):
    return TestClient(app)  # not used as a context manager: the batch runner thread stays off


# ---- settings ---------------------------------------------------------------------
def test_api_key_is_never_sent_back_and_blank_keeps_it(api):
    r = api.post("/api/settings", json={"stash_api_key": "secret", "threshold": 0.4})
    assert r.json()["has_api_key"] is True and "stash_api_key" not in r.json()
    api.post("/api/settings", json={"stash_api_key": "", "threshold": 0.5})
    assert config.get_settings().stash_api_key == "secret"
    api.post("/api/settings", json={"clear_api_key": True})
    assert config.get_settings().stash_api_key == ""


def test_unknown_model_rejected(api):
    assert api.post("/api/settings", json={"model": "nope"}).status_code == 400


# ---- tagging ------------------------------------------------------------------------
def test_predict_matches_and_saves_predictions(api, stash, model):
    smile = stash.add_tag("smile")
    stash.add_image(1)
    model.preds["1"] = [pred("smile", 0.9), pred("cat_ears", 0.5)]
    body = api.post("/api/image/1/predict", json={}).json()
    assert [(p["display"], p["match_id"]) for p in body["predictions"]] == [("smile", smile), ("cat ears", None)]
    assert body["review"] is None
    assert db.get_prediction(M, "1", fingerprint(stash.get_image("1"))) == model.preds["1"]
    api.post("/api/image/1/predict", json={})
    assert model.downloads == ["1"]  # second time from the database
    api.post("/api/image/1/predict", json={"refresh": True})
    assert model.downloads == ["1", "1"]


def test_predict_shows_why_an_image_was_queued(api, stash, model):
    stash.add_tag("smile")
    stash.add_image(1)
    model.preds["1"] = [pred("smile", 0.9), pred("cat_ears", 0.9)]
    job_id = batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0}, None)
    batch.runner._run(job_id)
    body = api.post("/api/image/1/predict", json={}).json()
    assert body["review"]["reasons"] == ["New tag: cat ears (90%)"]
    assert {p["display"]: p.get("auto", False) for p in body["predictions"]} == {"smile": True, "cat ears": False}


def test_review_list(api, stash, model):
    for i in (1, 2):
        stash.add_image(i)
        model.preds[str(i)] = [pred("cat_ears", 0.9)]
    batch.runner._run(batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0}, None))
    body = api.get("/api/images", params={"mode": "review"}).json()
    assert body["count"] == 2 and [im["id"] for im in body["images"]] == ["1", "2"]


def test_save_adds_creates_removes_and_records(api, stash, settings):
    settings(marker_tag="AI Tagged", series_parent_tag="Copyright")
    old, keep = stash.add_tag("old"), stash.add_tag("keep")
    stash.add_image(1, tags=[old, keep])
    stash.add_image(2, tags=[keep])
    WIKI["cat_ears"] = {"text": "Cat ears.", "url": "https://d/cat_ears"}
    r = api.post("/api/images/save", json={
        "image_ids": ["1", "2"], "new_tags": ["cat ears", "Re:Zero"], "series_tags": ["Re:Zero"],
        "tag_sources": {"cat ears": "cat_ears"}, "remove_tag_ids": [old, keep], "add_tag_ids": [keep],
        "new_performers": [{"name": "Rem", "disambiguation": "re:zero", "alias": "rem_(re:zero)"}],
        "set_rating": True, "rating100": 80,
        "model": M, "feedback": [{"kind": "tag", "tag": "cat_ears", "image_id": "1", "score": 0.9,
                                  "decision": "accepted"}],
    })
    assert r.status_code == 200
    for i in (1, 2):
        assert stash.tag_names(i) == {"keep", "cat ears", "Re:Zero", "AI Tagged"}  # "keep" is never removed
        assert stash.performer_names(i) == {"Rem"}
        assert stash.images[str(i)]["rating100"] == 80
    assert stash.tags[stash.tag_id("cat ears")]["description"].startswith("Cat ears.")
    assert stash.tags[stash.tag_id("Re:Zero")]["parent_ids"] == [stash.tag_id("Copyright")]
    assert stash.tags[stash.tag_id("AI Tagged")]["description"] is None
    assert sorted(r.json()["created"])[0].startswith("AI Tagged")
    assert feedback.history(M, [("tag", "cat_ears")]) == {"tag:cat_ears": {"kept": 1, "dropped": 0}}


def test_save_skips_new_tags_when_creation_is_off_but_still_adds_the_marker(api, stash, settings):
    settings(marker_tag="AI Tagged", create_missing_tags=False, create_missing_performers=False)
    stash.add_image(1)
    body = api.post("/api/images/save", json={"image_ids": ["1"], "new_tags": ["cat ears"],
                                              "new_performers": [{"name": "Rem"}]}).json()
    assert body["skipped"] == ["cat ears", "Rem"]
    assert stash.tag_names(1) == {"AI Tagged"}


def test_save_takes_images_out_of_the_review_queue(api, stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    batch.runner._run(batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0}, None))
    assert batch.review_page(None, 1, 10)[0] == 1
    api.post("/api/images/save", json={"image_ids": ["1"]})
    assert batch.review_page(None, 1, 10)[0] == 0


def test_save_needs_images(api):
    assert api.post("/api/images/save", json={"image_ids": []}).status_code == 400


def test_stash_errors_become_502(api, stash):
    r = api.get("/api/image/404")
    assert r.status_code == 502 and "not found" in r.json()["detail"]


# ---- jobs, missing, accuracy ------------------------------------------------------------
def test_job_endpoints(api, stash, model):
    stash.add_image(1)
    r = api.post("/api/jobs", json={"mode": "dry_run", "filter_mode": "all"})
    job = r.json()
    assert r.status_code == 200 and job["status"] == "pending" and job["total_estimate"] == 1
    assert api.post("/api/jobs", json={"mode": "bogus"}).status_code == 400
    assert api.post(f"/api/jobs/{job['id']}/undo").status_code == 400
    assert api.post(f"/api/jobs/{job['id']}/explode").status_code == 404
    assert api.get("/api/jobs/999").status_code == 404
    assert api.delete(f"/api/jobs/{job['id']}").status_code == 409  # still pending
    assert api.post(f"/api/jobs/{job['id']}/cancel").json()["status"] == "cancelled"
    assert api.delete(f"/api/jobs/{job['id']}").status_code == 200


def test_missing_endpoints(api, stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    batch.runner._run(batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0}, None))
    item = api.get("/api/missing").json()["items"][0]
    assert item["name"] == "cat ears"
    assert api.post("/api/missing/create", json={"items": []}).status_code == 400
    assert api.post("/api/missing/alias", json={"items": [item]}).status_code == 400
    assert api.post("/api/missing/hide", json={"items": [item]}).json() == {"hidden": 1}
    assert api.post("/api/missing/create", json={"items": [item]}).json()["results"][0]["ok"]


def test_accuracy_apply(api):
    ok = {"model": M, "key": "tag:smile"}
    assert api.post("/api/accuracy/apply", json={**ok, "action": "threshold", "value": 0.7}).json() == {"ok": True}
    assert config.get_settings().tag_rules == {M: {"tag:smile": {"threshold": 0.7}}}
    api.post("/api/accuracy/apply", json={**ok, "action": "reset"})
    assert config.get_settings().tag_rules == {}
    assert api.post("/api/accuracy/apply", json={**ok, "action": "threshold"}).status_code == 400
    assert api.post("/api/accuracy/apply", json={**ok, "key": "studio:x", "action": "never"}).status_code == 400
    assert api.post("/api/accuracy/apply", json={**ok, "model": "nope", "action": "never"}).status_code == 400
    api.post("/api/accuracy/apply", json={**ok, "action": "never"})
    assert config.get_settings().blacklist == ["smile"]


# ---- image list: images and total separately ------------------------------------------
def test_image_page_without_the_slow_count(api, stash):
    t = stash.add_tag("tagged")
    for i in range(1, 8):
        stash.add_image(i, tags=[t] if i == 4 else [])
    stash.counted = 0
    body = api.get("/api/images", params={"mode": "untagged", "per_page": 3, "page": 2, "sort": "id",
                                          "direction": "ASC", "with_count": "false"}).json()
    assert body["count"] is None and [im["id"] for im in body["images"]] == ["5", "6", "7"]
    assert stash.counted == 0
    assert api.get("/api/images/count", params={"mode": "untagged"}).json() == {"count": 6}
    assert api.get("/api/images/count", params={"mode": "all"}).json() == {"count": 7}


def test_image_page_with_count_by_default(api, stash):
    stash.add_image(1)
    assert api.get("/api/images", params={"mode": "all", "sort": "id"}).json()["count"] == 1


def test_count_without_marker_tag_and_review_queue(api, stash, model, settings):
    settings(marker_tag="AI Tagged")
    marker = stash.add_tag("AI Tagged")
    stash.add_image(1, tags=[marker])
    stash.add_image(2)
    assert api.get("/api/images/count", params={"mode": "unmarked"}).json() == {"count": 1}
    model.preds["2"] = [pred("cat_ears", 0.9)]
    batch.runner._run(batch.create_job("auto_review", "unmarked", "", M, {"review_min_confident": 0}, None))
    assert api.get("/api/images/count", params={"mode": "review"}).json() == {"count": 1}
    # The review queue is read from the app's database: its total always comes along.
    assert api.get("/api/images", params={"mode": "review", "with_count": "false"}).json()["count"] == 1


def test_unmarked_needs_a_marker_tag(api):
    assert api.get("/api/images/count", params={"mode": "unmarked"}).status_code == 400


def test_settings_report_environment_overrides(api, monkeypatch):
    from app import config
    monkeypatch.setenv("STASH_URL", "http://stash:9999")
    monkeypatch.setattr(config, "_settings", None)
    body = api.get("/api/settings").json()
    assert body["env_overrides"] == ["stash_url"] and body["stash_url"] == "http://stash:9999"
    assert "stash_api_key" not in body
    # The page sends env_overrides back with the form: it's ignored, and the URL stays the env's.
    saved = api.post("/api/settings", json={**body, "threshold": 0.4, "stash_url": "http://typed:1"}).json()
    assert saved["stash_url"] == "http://stash:9999" and saved["threshold"] == 0.4


def test_status_reports_the_app_version(api, stash):
    from app import __version__, danbooru
    body = api.get("/api/status").json()
    assert body["app_version"] == __version__ and body["ok"] is True
    # The tests swap Danbooru's client out (no network): read the real one's header from the source.
    assert 'f"Stash-BooruTagger/{__version__}"' in open(danbooru.__file__, encoding="utf-8").read()


def test_app_info_for_the_navigation_bar(stash):
    from app import __version__
    db.conn().execute("INSERT INTO jobs (status, mode, model, filter_json, rules_json, created, updated) VALUES "
                      "('running', 'dry_run', 'm', '{}', '{}', 0, 0)")
    assert TestClient(app).get("/api/app").json() == {"version": __version__, "running_jobs": 1, "library_dashboard": True}


def test_pages_and_scripts_are_revalidated_but_thumbnails_keep_their_caching(stash):
    api = TestClient(app)
    for path in ("/", "/tagging", "/static/app.js", "/static/style.css", "/hierarchy", "/duplicates", "/settings", "/static/dashboard.js"):
        assert api.get(path).headers["cache-control"] == "no-cache", path
    assert "cache-control" not in api.get("/api/app").headers


# ---- a second job for characters, reviewed with its own model ----------------------------------
OTHER = "wd-eva02-tagger-2026-canary"


def test_a_characters_only_job_on_images_with_no_performers(api, stash, model, settings):
    settings(suggest_series=False)
    smile = stash.add_tag("smile")
    rem = stash.add_performer("Rem")
    stash.add_image(1)
    stash.add_image(2, performers=[rem])
    model.preds["1"] = [pred("smile", 0.99), pred("rem", 0.99, "character"), pred("ram", 0.99, "character"),
                        pred("rating_explicit", 0.99, "rating")]
    model.preds["2"] = [pred("smile", 0.99)]
    job = batch.create_job("auto_review", "noperformers", "", OTHER, {"characters_only": True}, None)
    batch.runner._run(job)
    items = {r["image_id"]: r for r in db.conn().execute("SELECT image_id, status, reasons FROM job_items WHERE job_id = ?", (job,))}
    assert set(items) == {"1"}  # (image 2 has a performer)
    # Held for review (Ram is new); its plan has Rem and no tags; smile and the rating were ignored,
    # and "too few confident tags" doesn't apply.
    assert items["1"]["status"] == "queued" and items["1"]["reasons"] == '["New performer: Ram (99%)"]'
    plan = batch.review_info("1")["plan"]
    assert [p["name"] for p in plan["performers"]] == ["Rem"] and plan["tags"] == [] and plan["new_tags"] == []

    # Auto-apply only (after the review checks below): Rem goes on, and nothing else.

    # Reviewing it with the job's model shows only its characters and series...
    body = api.post("/api/image/1/predict", json={"follow_job": True}).json()
    assert body["model"] == OTHER and body["review"]["characters_only"]
    assert {p["display"] for p in body["predictions"]} == {"Rem", "Ram"}
    # ...and choosing a model by hand shows everything that model suggests.
    body = api.post("/api/image/1/predict", json={"model": M}).json()
    assert body["model"] == M and "smile" in {p["display"] for p in body["predictions"]}

    batch.runner._run(batch.create_job("auto_only", "noperformers", "", OTHER, {"characters_only": True}, None))
    img = stash.get_image("1")
    assert [p["id"] for p in img["performers"]] == [rem] and smile not in [t["id"] for t in img["tags"]]


def test_review_falls_back_to_the_default_model_when_the_jobs_is_gone(api, stash, model):
    stash.add_image(1)
    model.preds["1"] = [pred("cat_ears", 0.9)]
    job = batch.create_job("auto_review", "all", "", OTHER, {"review_min_confident": 0}, None)
    batch.runner._run(job)
    assert api.post("/api/image/1/predict", json={"follow_job": True}).json()["model"] == OTHER
    db.conn().execute("UPDATE jobs SET model = 'wd-vit-large-tagger-v3' WHERE id = ?", (job,))  # (since removed)
    assert api.post("/api/image/1/predict", json={"follow_job": True}).json()["model"] == config.get_settings().model
    stash.add_image(2)  # not queued by any job: the default model too
    assert api.post("/api/image/2/predict", json={"follow_job": True}).json()["model"] == config.get_settings().model


def test_a_review_save_leaves_the_marker_off_images_from_a_job_told_not_to_add_it(api, stash, model, settings):
    settings(marker_tag="AI Tagged")
    for i in (1, 2, 3):
        stash.add_image(i)
        model.preds[str(i)] = [pred("cat_ears", 0.9)]  # (a new tag: each image is queued)
    no_marker = batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0, "no_marker": True}, None, upto=2)
    batch.runner._run(no_marker)
    batch.runner._run(batch.create_job("auto_review", "all", "", M, {"review_min_confident": 0}, None, after=2))
    assert batch.review_page(None, 1, 10)[0] == 3

    review = {"follow_job": True, "review_job": None}
    # Image 2 alone (the no-marker job's): the marker isn't even looked up or created
    api.post("/api/images/save", json={"image_ids": ["2"], **review})
    assert stash.tag_names(2) == set() and stash.tag_id("AI Tagged") is None
    # Images 1 (that job's) and 3 (the other job's), saved together in review
    api.post("/api/images/save", json={"image_ids": ["1", "3"], **review})
    assert stash.tag_names(1) == set() and stash.tag_names(3) == {"AI Tagged"}
    # Outside review (or with a model picked by hand), a save adds it as usual
    stash.add_image(4)
    api.post("/api/images/save", json={"image_ids": ["4"]})
    assert stash.tag_names(4) == {"AI Tagged"}
