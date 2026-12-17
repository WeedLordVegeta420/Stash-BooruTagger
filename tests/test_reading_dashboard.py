"""The Library's Dashboard tab (app/reading_dashboard.py): the finish log, Continue reading (taken
off with ×, dropping off after a while, coming back when read again), Recently finished, and the
reading statistics."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, db, library, people, reading_dashboard
from app.main import app
from tests.test_library import Galleries, gallery

DAY = 86400
# Noon UTC, Wednesday 16 December 2026.
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc).timestamp()


class Owned(Galleries):
    """Galleries with a studio and performers, and those studios' and performers' details."""

    def gql(self, query, variables=None):
        v = variables or {}
        if "findTags(ids" in query:  # tag pictures: t1 has its own, the rest Stash's placeholder
            return {"findTags": {"tags": [{"id": i, "image_path": f"http://stash/tag/{i}/image?t=5" + ("" if i == "t1" else "&default=true")}
                                          for i in v["i"]]}}
        for kind, key in (("findStudios", "studios"), ("findPerformers", "performers")):
            if kind in query and 'sort: "o_counter"' in query:  # the most 💦: none here
                return {kind: {key: []}}
            if kind in query:
                return {kind: {key: [{"id": i, "name": f"{key[:-1].title()} {i}", "image_path": f"http://stash/{i}/image?t=1",
                                      "aliases": [], "alias_list": []} for i in v["i"]]}}
        return super().gql(query, variables)


@pytest.fixture(autouse=True)
def fresh_caches():
    people._owners.clear()
    people._stand_ins.clear()
    yield


def owned(gid, studio=None, performers=()):
    return {**gallery(gid, f"{gid}.zip", 10), "studio": {"id": studio} if studio else None,
            "performers": [{"id": p} for p in performers]}


def settings(**kw):
    config.save_settings({**config.get_settings().__dict__, **kw})


def shelf(client, now=NOW):
    return [g["id"] for g in reading_dashboard.continue_reading(client, now=now)["items"]]


def finishes():
    return [tuple(r) for r in db.conn().execute("SELECT gallery_id, at, how FROM reading_finishes ORDER BY at")]


def test_each_finish_is_logged_once_and_mark_unread_forgets_them(stash):
    client = Galleries([gallery("1", "a.zip", 10), gallery("2", "b.zip", 5)])
    library.save_position(client, "1", "s1", 9, 10, 1, True, now=100)
    library.save_position(client, "1", "s1", 9, 10, 1, True, now=130)   # still on the last page: the same read
    library.save_position(client, "1", "s2", 3, 10, 1, False, now=200)  # reading it again…
    library.save_position(client, "1", "s2", 9, 10, 1, True, now=300)   # …and finishing again
    library.mark_read(client, "2", now=400)
    library.mark_read(client, "2", now=500)                             # already finished: not again
    assert finishes() == [("1", 100, "read"), ("1", 300, "read"), ("2", 400, "marked")]
    library.mark_unread("1")
    assert finishes() == [("2", 400, "marked")]


def test_continue_reading_lists_partway_galleries_newest_first(stash):
    client = Galleries([gallery(i, f"{i}.zip", 10) for i in "1234"])
    library.save_position(client, "1", "a", 3, 10, 1, False, now=NOW - 300)
    library.save_position(client, "2", "b", 5, 10, 1, False, now=NOW - 100)
    library.save_position(client, "3", "c", 9, 10, 1, True, now=NOW - 200)   # finished: not on it
    library.save_position(client, "4", "d", 9, 10, 1, True, now=NOW - 500)
    library.save_position(client, "4", "e", 2, 10, 1, False, now=NOW - 50)   # …but a reread is
    assert shelf(client) == ["4", "2", "1"]
    item = reading_dashboard.continue_reading(client, now=NOW)["items"][0]
    assert (item["at"], item["progress"]["rereading"], item["progress"]["page"]) == (NOW - 50, True, 2)


def test_taking_one_off_keeps_its_place_until_it_is_read_again(stash):
    client = Galleries([gallery("1", "a.zip", 10), gallery("2", "b.zip", 10)])
    library.save_position(client, "1", "a", 4, 10, 1, False, now=NOW - 100)
    library.save_position(client, "2", "b", 6, 10, 1, False, now=NOW - 90)
    api = TestClient(app)
    assert api.post("/api/reading/1/shelf", json={"hidden": True}).json() == {"ok": True}
    assert shelf(client) == ["2"]
    assert library.progress(["1"])["1"]["page"] == 4                          # nothing else changed
    assert [g["id"] for g in library.galleries(client, {"status": "reading"})["items"]] == ["1", "2"]
    api.post("/api/reading/1/shelf", json={"hidden": False})                  # Undo
    assert shelf(client) == ["2", "1"]
    reading_dashboard.hide("1", now=NOW)
    library.save_position(client, "1", "c", 5, 10, 1, False, now=NOW + 60)    # read again: back
    assert shelf(client, now=NOW + 60) == ["1", "2"]


def test_galleries_left_too_long_drop_off_unless_the_setting_is_zero(stash):
    client = Galleries([gallery("1", "a.zip", 10), gallery("2", "b.zip", 10)])
    library.save_position(client, "1", "a", 4, 10, 1, False, now=NOW - 61 * DAY)
    library.save_position(client, "2", "b", 4, 10, 1, False, now=NOW - 59 * DAY)
    assert config.get_settings().continue_days == 60
    assert shelf(client) == ["2"]
    settings(continue_days=0)
    assert shelf(client) == ["2", "1"]


def test_recently_finished_lists_each_gallery_at_its_last_finish(stash):
    client = Galleries([gallery(i, f"{i}.zip", 10) for i in "123"])
    library.save_position(client, "1", "a", 9, 10, 1, True, now=100)
    library.mark_read(client, "2", now=200)
    library.save_position(client, "1", "b", 0, 10, 1, False, now=300)
    library.save_position(client, "1", "b", 9, 10, 1, True, now=400)       # finished again: first now
    library.save_position(client, "3", "c", 9, 10, 1, True, now=500)
    library.save_position(client, "3", "d", 1, 10, 1, False, now=600)      # being reread: on Continue instead
    items = reading_dashboard.recently_finished(client)["items"]
    assert [(g["id"], g["at"], g["progress"]["reads"]) for g in items] == [("1", 400, 2), ("2", 200, 1)]


def test_statistics_count_the_range_in_the_readers_time_zone(stash):
    client = Owned([owned("1", "s1", ["p1"]), owned("2", "s2", ["p1", "p2"]), owned("3")])
    c = db.conn()
    sit = lambda sid, gid, at, secs, pages: c.execute(
        "INSERT INTO reading_sessions (id, gallery_id, started, ended, first_page, last_page, turns, pages_read, seconds) "
        "VALUES (?, ?, ?, ?, 0, 0, 0, ?, ?)", (sid, gid, at, at + secs, pages, secs))
    sit("a", "1", NOW - 3600, 1200, 30)            # today
    sit("b", "2", NOW - DAY, 600, 10)              # yesterday
    sit("c", "1", NOW - 2 * DAY, 300, 5)           # the day before
    sit("d", "2", NOW - 20 * DAY, 900, 12)         # in the 30 days, not the 7
    sit("e", "3", NOW - 10 * DAY, 100, 1)          # the 7 days before (for the comparison)
    # 23:30 UTC the day before yesterday is 01:30 yesterday two hours east: yesterday there.
    sit("f", "3", datetime(2026, 12, 14, 23, 30, tzinfo=timezone.utc).timestamp(), 60, 2)
    library.save_position(client, "1", "x", 9, 10, 0, True, now=NOW - 1800)
    c.execute("DELETE FROM reading_sessions WHERE id = 'x'")

    s = reading_dashboard.stats(client, "7d", 0, now=NOW)
    assert s["totals"] == {"seconds": 2160, "pages": 47, "finished": 1, "days": 3}
    assert s["before"] == {"seconds": 100, "pages": 1, "finished": 0, "days": 1}
    assert (s["from"], s["to"], s["per"], len(s["buckets"]), s["streak"]) == ("2026-12-10", "2026-12-16", "day", 7, 3)
    assert [round(b["seconds"]) for b in s["buckets"][-3:]] == [360, 600, 1200]
    assert [(e["id"], e["seconds"], e["read_galleries"]) for e in s["studios"]] == [("s1", 1500, 1), ("s2", 600, 1)]
    assert [(e["id"], e["seconds"]) for e in s["performers"]] == [("p1", 2100), ("p2", 600)]
    east = reading_dashboard.stats(client, "7d", 120, now=NOW)
    assert [round(b["seconds"]) for b in east["buckets"][-3:]] == [300, 660, 1200]

    month = reading_dashboard.stats(client, "30d", 0, now=NOW)
    assert (month["totals"]["seconds"], len(month["buckets"])) == (3160, 30)
    year = reading_dashboard.stats(client, "12m", 0, now=NOW)
    assert year["per"] == "week" and year["buckets"][0]["date"] < "2025-12-22"
    assert sum(b["seconds"] for b in year["buckets"]) == 3160
    everything = reading_dashboard.stats(client, "all", 0, now=NOW)
    assert (everything["before"], everything["from"], everything["totals"]["finished"]) == (None, "2026-11-26", 1)


def test_galleries_read_more_than_once_are_the_most_reread(stash):
    client = Galleries([gallery("1", "a.zip", 10), gallery("2", "b.zip", 10)])
    for at in (100, 300, 500):
        library.save_position(client, "1", f"s{at}", 0, 10, 1, False, now=at)
        library.save_position(client, "1", f"s{at}", 9, 10, 1, True, now=at + 50)
    library.mark_read(client, "2", now=50)
    reread = reading_dashboard.stats(client, "7d", 0, now=NOW)["reread"]
    assert [(g["id"], g["progress"]["reads"]) for g in reread] == [("1", 3)]


def test_upgrading_logs_galleries_already_finished_once(monkeypatch, tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""CREATE TABLE reading_progress (gallery_id TEXT PRIMARY KEY, path TEXT, checksum TEXT,
        page INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0, finished INTEGER NOT NULL DEFAULT 0,
        reads INTEGER NOT NULL DEFAULT 0, in_progress INTEGER NOT NULL DEFAULT 0, first_read REAL, last_read REAL, prefs TEXT);
        INSERT INTO reading_progress (gallery_id, page, pages, finished, reads, last_read)
        VALUES ('1', 9, 10, 1, 2, 5), ('2', 3, 10, 0, 0, 6);""")
    c.commit()
    c.close()
    if getattr(db._local, "conn", None) is not None:
        db._local.conn.close()
        db._local.conn = None
    monkeypatch.setattr(db, "DB_PATH", old)
    monkeypatch.setattr(db, "_initialised", False)
    assert finishes() == [("1", 5, "earlier")]
    assert db.conn().execute("SELECT shelf_hidden_at FROM reading_progress WHERE gallery_id = '2'").fetchone()[0] is None


def test_the_dashboard_follows_its_settings(stash):
    api = TestClient(app)
    assert api.get("/library/dashboard", follow_redirects=False).status_code == 200
    d = api.get("/api/library/dashboard").json()
    assert d["continue"]["items"] == [] and d["finished"]["items"] == [] and d["stats"] is True
    api.post("/api/settings", json={"dashboard_continue": False, "dashboard_stats": False})
    d = api.get("/api/library/dashboard").json()
    assert (d["continue"], d["finished"] is not None, d["stats"]) == (None, True, False)
    api.post("/api/settings", json={"library_dashboard": False})
    r = api.get("/library/dashboard", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/library")
    assert api.post("/api/settings", json={"continue_days": "-1"}).status_code == 400
    assert api.post("/api/settings", json={"continue_days": "30"}).json()["continue_days"] == 30
