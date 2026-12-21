"""Settings → Storage (app/storage.py): trimming finished jobs' plans, the breakdown, compacting."""
import time

from fastapi.testclient import TestClient

from app import batch, db, main, storage

DAY = 86400


def job(status="done", kind="images", ended_days_ago=40.0, items=()):
    c = db.conn()
    at = time.time() - ended_days_ago * DAY
    job_id = c.execute("""INSERT INTO jobs (kind, status, mode, model, filter_json, rules_json, created, updated)
                          VALUES (?, ?, 'auto_review', 'm', '{}', '{"rules": {}}', ?, ?)""", (kind, status, at, at)).lastrowid
    for image_id, item_status, reviewed in items:
        c.execute("""INSERT INTO job_items (job_id, image_id, status, plan, processed_at, reviewed, added_tag_ids)
                     VALUES (?, ?, ?, ?, ?, ?, '["1"]')""",
                  (job_id, image_id, item_status, db.dump_plan({"tags": [{"id": "1", "name": "Maid", "score": 0.9}]}), at, reviewed))
    return job_id


def plans(job_id):
    return {r[0]: r[1] is not None for r in db.conn().execute("SELECT image_id, plan FROM job_items WHERE job_id = ?", (job_id,))}


ITEMS = [("1", "applied", None), ("2", "skipped", None), ("3", "queued", None), ("4", "queued", 5.0), ("5", "failed", None)]


def test_trim_keeps_whats_waiting_and_unfinished_jobs(settings):
    old = job(items=ITEMS)
    young = job(ended_days_ago=3, items=ITEMS)
    paused = job(status="paused", items=ITEMS)
    rating = job(kind="ratings", items=ITEMS)
    assert storage.trim(30) == {"jobs": 1, "items": 3}
    assert plans(old) == {"1": False, "2": False, "3": True, "4": False, "5": True}   # (waiting for review: kept)
    for j in (young, paused, rating):
        assert all(plans(j).values())
    assert batch.job_row(old)["stats"]["plans_trimmed"] > 0
    items = {it["image_id"]: it for it in batch.job_items(old, None, 10, 0)["items"]}
    assert items["1"]["trimmed"] and items["1"]["plan"] == {} and not items["3"]["trimmed"]
    # Undo still has what the job added.
    assert db.conn().execute("SELECT added_tag_ids FROM job_items WHERE job_id = ? AND image_id = '1'", (old,)).fetchone()[0] == '["1"]'
    # Trim now: every finished one, whatever its age.
    assert TestClient(main.app).post("/api/storage/trim").json() == {"jobs": 1, "items": 3}
    assert not plans(young)["1"] and all(plans(paused).values())
    assert storage.trim(None) == {"jobs": 0, "items": 0}


def test_breakdown_sorts_plans_by_what_happens_to_them(settings):
    job(items=ITEMS)
    job(status="paused", items=ITEMS)
    d = TestClient(main.app).get("/api/storage?fresh=true").json()
    assert d["file"] > 0 and d["trim_days"] == 30 and d["jobs_due"] == 1
    assert {k: v["items"] for k, v in d["plans"].items()} == {"waiting": 2, "finished": 3, "trimmed": 0, "other": 5}
    storage.trim(None)
    d = storage.breakdown(fresh=True)
    assert d["plans"]["finished"]["items"] == 0 and d["plans"]["trimmed"]["items"] == 3 and d["jobs_due"] == 0
    settings(trim_plans_days=0)
    assert storage.breakdown(fresh=True)["jobs_due"] == 0


def test_compact_waits_for_jobs_and_shrinks_the_file():
    c = db.conn()
    c.execute("CREATE TABLE filler (x BLOB)")
    c.executemany("INSERT INTO filler VALUES (?)", [(b"x" * 4000,) for _ in range(2000)])
    c.execute("DROP TABLE filler")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = db.DB_PATH.stat().st_size
    running = job(status="running", ended_days_ago=0)
    api = TestClient(main.app)
    assert api.post("/api/storage/compact").status_code == 409
    c.execute("UPDATE jobs SET status = 'done' WHERE id = ?", (running,))
    assert api.post("/api/storage/compact").json() == {"started": True}
    for _ in range(200):
        if not storage.state()["compacting"]:
            break
        time.sleep(0.05)
    st = storage.state()
    assert st["error"] is None and st["last_compact"]["after"] < before - 4_000_000
    assert not storage.busy()


def test_the_trim_setting_is_checked(settings):
    api = TestClient(main.app)
    assert api.post("/api/settings", json={"trim_plans_days": -1}).status_code == 400
    assert api.post("/api/settings", json={"trim_plans_days": 7}).status_code == 200
