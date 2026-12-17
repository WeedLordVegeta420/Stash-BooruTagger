"""Galleries with something waiting (app/pending.py): images in writing jobs' review queues, found
through their galleries, the Library's filter, and the review queue limited to one gallery."""
import time

from app import batch, db, library, pending
from test_library import Galleries, gallery


class Client(Galleries):
    def __init__(self, galleries, image_galleries):
        super().__init__(galleries)
        self.image_galleries = image_galleries
        self.lookups = 0

    def get_images(self, ids, fields=""):
        self.lookups += 1
        return [{"id": i, "galleries": [{"id": g} for g in self.image_galleries[i]]} for i in ids if i in self.image_galleries]


def job(mode="auto_review", status="done", queued=(), kind="images") -> int:
    now = time.time()
    c = db.conn()
    job_id = c.execute("""INSERT INTO jobs (kind, created, updated, status, mode, model, filter_json, rules_json)
                          VALUES (?, ?, ?, ?, ?, 'm', '{}', '{"rules": {}}')""", (kind, now, now, status, mode)).lastrowid
    for image_id in queued:
        c.execute("INSERT INTO job_items (job_id, image_id, status, processed_at) VALUES (?, ?, 'queued', ?)",
                  (job_id, image_id, now))
    db.queue_changed()
    return job_id


def test_galleries_of_images_waiting_in_writing_jobs_queues():
    client = Client([], {"1": ["10"], "2": ["10", "20"], "3": ["30"], "4": []})
    job(queued=["1", "2", "4"])
    job("dry_run", queued=["3"])                 # a dry run's queue doesn't count
    job(status="undone", queued=["3"])           # nor an undone job's
    assert pending.review_by_gallery(client) == {"10": 2, "20": 1}
    assert sorted(pending.review_images_in(client, "10")) == ["1", "2"]
    lookups = client.lookups
    db.conn().execute("UPDATE job_items SET reviewed = 1 WHERE image_id = '1'")  # saved in the tagger
    db.queue_changed()
    assert pending.review_by_gallery(client) == {"10": 1, "20": 1}
    assert client.lookups == lookups             # which galleries an image is in is kept


def test_the_library_filters_galleries_with_something_waiting(monkeypatch):
    client = Client([gallery(str(i), f"g{i}.zip") for i in (10, 20, 30)], {"1": ["20"]})
    job(queued=["1"])
    pending.record_tags([("30", 2), ("10", 0)])
    names = lambda q: [g["id"] for g in library.galleries(client, q)["items"]]
    assert names({}) == ["10", "20", "30"]
    assert names({"pending": "review"}) == ["20"]
    assert names({"pending": "tags"}) == ["30"]
    assert library.galleries(client, {"pending": "tags", "status": "finished"})["count"] == 0


def test_the_review_queue_can_be_limited_to_some_images():
    job(queued=["1", "2", "3"])
    assert batch.review_page(None, 1, 10) == (3, ["1", "2", "3"])
    assert batch.review_page(None, 1, 10, ["2", "3", "9"]) == (2, ["2", "3"])
    assert batch.review_page(None, 1, 10, []) == (0, [])
