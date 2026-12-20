"""Keeping new images tagged (app/keeptagged.py): the checker's decisions, step by step with a
made-up clock, and an automatic job's id range end to end."""
import json
import time

import pytest

from app import batch, db, gallerytags, keeptagged
from conftest import pred

MIN = 60


class Newest:
    """Stands in for Stash's "images above this id" question."""
    def __init__(self, ids=()):
        self.ids = list(ids)
        self.asked = 0
        self.down = False

    def __call__(self, s):  # (the client factory)
        return self

    def newest_images_above(self, after):
        self.asked += 1
        if self.down:
            raise ConnectionError("Stash is down")
        above = [i for i in self.ids if i > after]
        return len(above), max(above) if above else None

    def close(self):
        pass


@pytest.fixture
def started(monkeypatch, settings):
    """Keeping tagged turned on (15-minute checks, 10 minutes' quiet); jobs it starts are recorded."""
    settings(keep_tagged=True, keep_tagged_every=15, keep_tagged_quiet=10)
    jobs = []

    def start_job(s, after, upto):
        now = time.time()
        cur = db.conn().execute(
            """INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json, origin)
               VALUES (?, ?, 'pending', 'auto_review', ?, ?, '{"rules": {}, "settings": {}}', 'auto')""",
            (now, now, s.model, json.dumps({"mode": "all", "q": "", "after": after, "upto": upto})))
        jobs.append((after, upto))
        return cur.lastrowid

    monkeypatch.setattr(keeptagged, "_start_job", start_job)
    return jobs


def status(job_id):
    return batch.job_row(job_id)["status"]


def finish(job_id, applied=3):
    db.conn().execute("UPDATE jobs SET status = 'done', applied = ? WHERE id = ?", (applied, job_id))


def test_new_images_are_tagged_once_they_stop_arriving(started):
    stash = Newest([1, 2, 3])
    t = 1_000_000.0
    keeptagged.tick(t, stash)                       # turned on: from now on (the newest is 3)
    assert keeptagged._get(keeptagged.MARK) == 3 and started == []
    keeptagged.tick(t + 5 * MIN, stash)             # not time to look yet
    assert stash.asked == 1
    stash.ids += [4, 5]
    keeptagged.tick(t + 15 * MIN, stash)            # new ones: wait for 10 quiet minutes
    assert started == [] and keeptagged.status()["waiting"] == 2
    stash.ids += [6]
    keeptagged.tick(t + 25 * MIN, stash)            # still arriving: wait again
    assert started == []
    keeptagged.tick(t + 35 * MIN, stash)            # quiet: one job for 4-6
    assert started == [(3, 6)]
    assert keeptagged._get(keeptagged.MARK) == 6 and keeptagged.status()["job"]["status"] == "pending"
    stash.ids += [7]
    for k in range(1, 5):                           # no second job while that one is unfinished
        keeptagged.tick(t + (35 + 15 * k) * MIN, stash)
    assert started == [(3, 6)]
    finish(1)
    keeptagged.tick(t + 200 * MIN, stash)
    assert started == [(3, 6), (6, 7)]              # (7 had stopped arriving long ago)


def test_nothing_new_and_stash_down_just_try_again(started):
    stash = Newest([10])
    keeptagged.tick(0.0, stash)
    keeptagged.tick(15 * MIN, stash)
    assert started == [] and keeptagged.status()["waiting"] == 0
    stash.down = True
    keeptagged.tick(30 * MIN, stash)
    assert "Stash is down" in keeptagged.status()["error"]
    stash.down = False
    stash.ids.append(11)
    keeptagged.tick(45 * MIN, stash)
    assert keeptagged.status()["error"] is None
    keeptagged.tick(55 * MIN, stash)
    assert started == [(10, 11)]


def test_paused_stops_checking_and_catches_up_on_resume(started):
    stash = Newest([1])
    keeptagged.tick(0.0, stash)
    keeptagged.set_paused(True)
    stash.ids += [2, 3]
    keeptagged.tick(60 * MIN, stash)
    assert stash.asked == 1 and keeptagged.status()["paused"]
    keeptagged.set_paused(False)
    keeptagged.tick(61 * MIN, stash)
    keeptagged.tick(71 * MIN, stash)
    assert started == [(1, 3)]                      # the mark was kept: nothing missed


def test_turning_it_on_again_starts_from_then(started, settings):
    stash = Newest([1])
    keeptagged.tick(0.0, stash)
    settings(keep_tagged=False)
    stash.ids += [2, 3]
    keeptagged.tick(60 * MIN, stash)
    assert stash.asked == 1                         # off: no checks
    settings(keep_tagged=True)
    keeptagged.restart()
    keeptagged.tick(61 * MIN, stash)
    assert keeptagged._get(keeptagged.MARK) == 3    # images added while it was off are left alone


def test_the_time_window_holds_jobs_back_and_pauses_a_running_one(started, settings, monkeypatch):
    settings(keep_tagged_from="01:00", keep_tagged_until="07:00")
    inside = {"now": False}
    monkeypatch.setattr(keeptagged, "in_window", lambda s, now: inside["now"])
    paused = []
    monkeypatch.setattr(batch.runner, "request", lambda what: paused.append(what))
    stash = Newest([1])
    keeptagged.tick(0.0, stash)
    stash.ids.append(2)
    keeptagged.tick(15 * MIN, stash)
    keeptagged.tick(25 * MIN, stash)
    assert started == []                            # outside the window: checks only
    inside["now"] = True
    keeptagged.tick(40 * MIN, stash)
    assert started == [(1, 2)]
    db.conn().execute("UPDATE jobs SET status = 'running' WHERE id = 1")
    inside["now"] = False
    keeptagged.tick(41 * MIN, stash)                # the window closed: paused
    assert paused == ["pause"]
    db.conn().execute("UPDATE jobs SET status = 'running' WHERE id = 1")  # (you resumed it by hand)
    keeptagged.tick(42 * MIN, stash)
    assert paused == ["pause"]                      # left to run
    db.conn().execute("UPDATE jobs SET status = 'paused' WHERE id = 1")
    inside["now"] = True
    keeptagged.tick(43 * MIN, stash)                # the window opened: resumed
    assert status(1) == "pending"


def test_a_job_a_server_stop_interrupted_is_resumed(started):
    stash = Newest([1, 2])
    keeptagged.tick(0.0, stash)
    db.conn().execute("""INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json, origin)
                         VALUES (0, 0, 'running', 'auto_review', 'm', '{}', '{"rules": {}, "settings": {}}', 'auto')""")
    keeptagged.note_interrupted()
    db.conn().execute("UPDATE jobs SET status = 'paused'")  # (what the runner does at startup)
    keeptagged.tick(1.0, stash)
    assert status(1) == "pending"


def test_finished_automatic_jobs_update_their_galleries_once(started, monkeypatch):
    made = []
    monkeypatch.setattr(gallerytags, "create_job", lambda mode, scope, filt, rules, mx: made.append((mode, scope, filt, rules)) or
                        db.conn().execute("""INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json)
                                             VALUES ('galleries', 0, 0, 'pending', 'apply', '', '{}', '{"rules": {}, "settings": {}}')""").lastrowid)
    stash = Newest([1])
    keeptagged.tick(0.0, stash)
    stash.ids += [2, 3]
    keeptagged.tick(15 * MIN, stash)
    keeptagged.tick(25 * MIN, stash)
    finish(1)
    keeptagged.tick(26 * MIN, stash)
    keeptagged.tick(27 * MIN, stash)
    assert made == [("apply", "job", {"job": 1}, {}), ("apply", "job", {"job": 1}, {"tags": False, "performers": True})]
    origins = db.conn().execute("SELECT origin FROM jobs WHERE kind = 'galleries'").fetchall()
    assert [g["origin"] for g in origins] == ["auto", "auto"]               # tags, then performers
    assert (batch.job_row(1)["stats"]["gallery_job"], batch.job_row(1)["stats"]["gallery_performer_job"]) == (2, 3)
    stash.ids.append(4)                             # a job that added nothing: no gallery job
    keeptagged.tick(41 * MIN, stash)
    keeptagged.tick(51 * MIN, stash)
    finish(4, applied=0)
    keeptagged.tick(52 * MIN, stash)
    assert len(made) == 2


def test_the_window_and_times():
    from app.config import Settings
    at = lambda h, m: time.mktime((2026, 12, 16, h, m, 0, 0, 0, -1))
    night = Settings(keep_tagged_from="23:00", keep_tagged_until="07:00")
    assert keeptagged.in_window(night, at(23, 30)) and keeptagged.in_window(night, at(6, 59))
    assert not keeptagged.in_window(night, at(7, 0)) and not keeptagged.in_window(night, at(12, 0))
    day = Settings(keep_tagged_from="01:00", keep_tagged_until="07:00")
    assert keeptagged.in_window(day, at(1, 0)) and not keeptagged.in_window(day, at(0, 59))
    assert keeptagged.in_window(Settings(), at(12, 0))          # no window: any time
    assert keeptagged.valid_time("") and keeptagged.valid_time("07:30")
    assert not keeptagged.valid_time("25:00") and not keeptagged.valid_time("7pm")


def test_an_automatic_job_tags_only_its_range_of_ids(stash, model, settings):
    settings(marker_tag="AI Tagged")
    tag = stash.add_tag("smile")
    for i in range(1, 8):
        stash.add_image(i)
    model.preds.update({str(i): [pred("smile", 0.99)] for i in range(1, 8)})
    job_id = batch.create_job("auto_review", "unmarked", "", "wd-vit-tagger-v3", {"review_min_confident": 0}, None,
                              after=3, upto=6, origin="auto")
    job = batch.job_row(job_id)
    assert job["origin"] == "auto" and job["total_estimate"] == 3
    batch.runner._run(job_id)
    done = {it["image_id"] for it in batch.job_items(job_id, None, 100, 0)["items"]}
    assert done == {"4", "5", "6"} and batch.job_row(job_id)["status"] == "done"
    assert tag in stash.images["5"]["tag_ids"] and tag not in stash.images["7"]["tag_ids"]


def test_settings_check_the_times_and_turning_on_starts_afresh(settings):
    from fastapi.testclient import TestClient
    from app.main import app
    api = TestClient(app)
    assert api.post("/api/settings", json={"keep_tagged_from": "1am", "keep_tagged_until": "07:00"}).status_code == 400
    assert api.post("/api/settings", json={"keep_tagged_from": "01:00", "keep_tagged_until": ""}).status_code == 400
    assert api.post("/api/settings", json={"keep_tagged_every": 0}).status_code == 400
    keeptagged._set(keeptagged.MARK, 5)
    assert api.post("/api/settings", json={"keep_tagged": True, "keep_tagged_from": "01:00",
                                           "keep_tagged_until": "07:00"}).status_code == 200
    assert keeptagged._get(keeptagged.MARK) is None   # (set from the newest image at the next check)
    s = api.get("/api/keep-tagged").json()
    assert s["enabled"] and s["window"] == ["01:00", "07:00"] and not s["paused"]
    assert api.post("/api/keep-tagged", json={"paused": True}).json()["paused"]
