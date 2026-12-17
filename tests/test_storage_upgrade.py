"""The compact storage of 0.8 and the one-time upgrade of databases made before it."""
import json
import sqlite3
import zlib

from fastapi.testclient import TestClient

from app import db

# The two big tables as versions before 0.8 made them.
OLD_PREDICTIONS = """CREATE TABLE IF NOT EXISTS predictions (
    model TEXT NOT NULL, image_id TEXT NOT NULL, fingerprint TEXT NOT NULL, data BLOB NOT NULL,
    created REAL NOT NULL, PRIMARY KEY (model, image_id)
) WITHOUT ROWID"""
OLD_JOB_ITEMS = """CREATE TABLE IF NOT EXISTS job_items (
    job_id INTEGER NOT NULL REFERENCES jobs(id), image_id TEXT NOT NULL, status TEXT NOT NULL, reasons TEXT,
    added_tag_ids TEXT, added_performer_ids TEXT, error TEXT, processed_at REAL NOT NULL,
    PRIMARY KEY (job_id, image_id)
) WITHOUT ROWID"""  # (plan and reviewed came later, added by ALTER TABLE: at the end)

PREDS = {
    "1": [["cat_ears", 0, 0.9512], ["1girl", 0, 0.9987], ["rem_(re:zero)", 4, 0.8], ["explicit", 9, 0.05]],
    "2": [["cat_ears", 0, 0.35], ["tail", 0, 0.1234]],
    "3": [],
}
JOB = ("INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json) "
       "VALUES (0, 0, 'done', 'auto_review', 'm', '{}', '{}')")
PLAN = {"tags": [{"id": "5", "name": "Cat Ears"}], "missing": [{"kind": "tag", "name": "tail", "booru": "tail"}],
        "reasons": ["1 missing tag"]}


def old_blob(rows):
    return zlib.compress(json.dumps(rows, separators=(",", ":")).encode(), 6)


def make_old_database():
    c = sqlite3.connect(db.DB_PATH)
    c.execute("PRAGMA journal_mode=WAL")
    schema = db.SCHEMA.replace(db.PREDICTIONS_TABLE, OLD_PREDICTIONS).replace(db.JOB_ITEMS_TABLE, OLD_JOB_ITEMS)
    schema = schema[:schema.index("-- The tags in stored predictions")] + schema[schema.index("CREATE TABLE IF NOT EXISTS jobs"):]
    c.executescript(schema)
    c.execute("ALTER TABLE job_items ADD COLUMN plan TEXT")
    c.execute("ALTER TABLE job_items ADD COLUMN reviewed REAL")
    for i in (1, 2, 3):
        c.execute(JOB)
    c.execute("DELETE FROM jobs WHERE id = 3")  # (its number is never handed out again)
    for image_id, rows in PREDS.items():
        c.execute("INSERT INTO predictions VALUES ('wd-eva02-large-tagger-v3', ?, 'fp' || ?, ?, 1.5)", (image_id, image_id, old_blob(rows)))
    c.execute("INSERT INTO predictions VALUES ('wd-vit-tagger-v3', '1', 'fp1', ?, 2.5)", (old_blob(PREDS["2"]),))
    c.execute("INSERT INTO job_items (job_id, image_id, status, reasons, processed_at, plan) VALUES (1, '1', 'queued', '[\"x\"]', 3.0, ?)",
              (json.dumps(PLAN),))
    c.execute("INSERT INTO job_items (job_id, image_id, status, processed_at, plan) VALUES (2, '2', 'applied', 4.0, NULL)")
    c.execute("INSERT INTO reading_progress (gallery_id, page, pages, last_read) VALUES ('77', 3, 10, 5.0)")
    c.commit()
    c.close()


def as_dicts(rows):
    return [{"name": n, "category": db.CATEGORY_NAMES[c], "score": s} for n, c, s in rows]


def test_a_new_database_has_the_new_layout():
    c = db.conn()
    assert not db.needs_upgrade(c)
    db.put_predictions("m", [("1", "fp", as_dicts(PREDS["1"]))])
    blob = c.execute("SELECT data FROM predictions").fetchone()[0]
    assert blob[:1] == b"\x01" and len(blob) == 1 + 4 * 4  # (a byte, then 2 + 2 bytes a tag)
    assert db.get_prediction("m", "1", "fp") == as_dicts(PREDS["1"])  # (scores exactly as they were)
    assert db.get_prediction("m", "1", "fp")[1]["score"] == 0.9987


def test_an_older_database_is_upgraded_once_and_keeps_everything():
    make_old_database()
    assert db.needs_upgrade()
    before = db.DB_PATH.stat().st_size
    c = db.conn()  # (the upgrade runs before the first connection)
    assert not db.needs_upgrade(c) and db.upgrade_status()["after"] > 0
    assert db.upgrade_status()["before"] >= before
    for image_id, rows in PREDS.items():
        assert db.get_prediction("wd-eva02-large-tagger-v3", image_id, "fp" + image_id) == as_dicts(rows)
    assert db.get_prediction("wd-vit-tagger-v3", "1", "fp1") == as_dicts(PREDS["2"])
    assert {r[0][:1] for r in c.execute("SELECT data FROM predictions")} == {b"\x01"}
    plan = c.execute("SELECT plan FROM job_items WHERE image_id = '1'").fetchone()[0]
    assert isinstance(plan, bytes) and db.load_plan(plan) == PLAN
    assert tuple(c.execute("SELECT reasons, processed_at FROM job_items WHERE image_id = '1'").fetchone()) == ('["x"]', 3.0)
    assert db.load_plan(c.execute("SELECT plan FROM job_items WHERE image_id = '2'").fetchone()[0]) == {}
    # Everything else, as it was: other tables, the review queue's missing tags, indexes, job numbers.
    assert c.execute("SELECT page FROM reading_progress WHERE gallery_id = '77'").fetchone()[0] == 3
    assert [tuple(r) for r in c.execute("SELECT name FROM queue_missing")] == [("tail",)]
    indexes = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"job_items_queue", "job_items_image", "job_items_status", "queue_missing_item"} <= indexes
    assert c.execute("SELECT seq FROM sqlite_sequence WHERE name = 'jobs'").fetchone()[0] == 3
    assert c.execute(JOB).lastrowid == 4
    assert not db.DB_PATH.with_name(db.DB_PATH.name + ".upgrading").exists()
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_a_failed_upgrade_leaves_the_old_database_working(monkeypatch):
    make_old_database()

    def broken(src, tmp):
        sqlite3.connect(tmp).close()  # (part of a new file, as a stop or a full disk would leave)
        raise OSError("disk full")

    rebuild = db._rebuild
    monkeypatch.setattr(db, "_rebuild", broken)
    c = db.conn()
    assert db.needs_upgrade(c) and db.upgrade_status()["error"] == "disk full"
    assert not db.DB_PATH.with_name(db.DB_PATH.name + ".upgrading").exists()
    # It still reads the old format, and writes the new one into the old tables meanwhile.
    assert db.get_prediction("wd-eva02-large-tagger-v3", "1", "fp1") == as_dicts(PREDS["1"])
    db.put_predictions("m", [("9", "fp9", as_dicts(PREDS["1"]))])
    assert db.get_prediction("m", "9", "fp9") == as_dicts(PREDS["1"])
    # Next start: upgraded, the old rows and the new alike.
    c.close()
    db._local.conn = None
    monkeypatch.setattr(db, "_rebuild", rebuild)  # (not monkeypatch.undo(): that would point DB_PATH at the real one)
    monkeypatch.setattr(db, "_initialised", False)
    assert "pytest" in str(db.DB_PATH)
    assert db.upgrade_storage()
    db.forget_vocab()
    c = db.conn()
    assert not db.needs_upgrade(c)
    assert db.get_prediction("m", "9", "fp9") == as_dicts(PREDS["1"])
    assert db.get_prediction("wd-eva02-large-tagger-v3", "2", "fp2") == as_dicts(PREDS["2"])


def test_pages_show_the_upgrade_while_it_runs(monkeypatch):
    from app.main import app
    monkeypatch.setattr(db, "_upgrade", {**db._upgrade, "running": True, "step": "Copying predictions", "done": 250, "total": 1000})
    api = TestClient(app)
    r = api.get("/library")
    assert r.status_code == 503 and "Upgrading the database" in r.text and "Copying predictions: 25%" in r.text
    r = api.get("/api/app")
    assert r.status_code == 503 and r.json()["detail"] == "Upgrading the database: 25%"
    assert api.get("/static/style.css").status_code == 200
