"""Backups of the app's own data (Settings → Backup), and asking Stash for its own."""
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import backup, config, db
from app.main import app


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(backup, "_state", {"running": None, "step": "", "started": None, "finished": None,
                                           "error": None, "result": None})
    config.save_settings({"backup_dir": str(tmp_path / "bk"), "stash_api_key": "secret-key"})
    db.conn()  # (the database exists)
    yield


def note(text):
    db.conn().execute("INSERT INTO app_state (key, value) VALUES ('note', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (text,))


def noted():
    r = db.conn().execute("SELECT value FROM app_state WHERE key = 'note'").fetchone()
    return r[0] if r else None


def wait():
    for _ in range(200):
        if not backup.state()["running"]:
            return backup.state()
        time.sleep(0.05)
    raise AssertionError("still running")


def test_a_backup_holds_the_settings_and_a_copy_of_the_database():
    note("before")
    p = backup.make("manual")
    with zipfile.ZipFile(p) as z:
        assert set(z.namelist()) == {"manifest.json", "config.json", "boorutagger.db"}
        assert json.loads(z.read("config.json"))["stash_api_key"] == "secret-key"  # (the warning says so)
        assert json.loads(z.read("manifest.json"))["kind"] == "manual"
    assert [b["name"] for b in backup.listing()] == [p.name]
    assert not [f for f in p.parent.iterdir() if f.name.endswith(".part")]  # nothing left over


def test_restore_puts_back_the_database_and_settings_and_backs_up_first():
    note("old")
    p = backup.make("manual")
    note("new")
    config.save_settings({"o_counter": False})
    result = backup.restore(p)
    assert noted() == "old" and config.get_settings().o_counter is True
    kinds = sorted(b["kind"] for b in backup.listing())
    assert kinds == ["before-restore", "manual"] and result["before"].startswith("boorutagger-before-restore-")
    # The copy made first has what was replaced.
    assert backup.restore(backup.path_of(result["before"])) and noted() == "new"


def test_restore_checks_the_file_and_waits_for_running_jobs(tmp_path):
    bad = tmp_path / "x.zip"
    bad.write_text("not a zip")
    with pytest.raises(ValueError, match="not a .zip"):
        backup.check(bad)
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(ValueError, match="isn't a Stash BooruTagger backup"):
        backup.check(bad)
    with zipfile.ZipFile(bad, "w") as z:  # looks right, but the database is junk
        z.writestr("manifest.json", json.dumps({"app": "Stash BooruTagger"}))
        z.writestr("config.json", "{}")
        z.writestr("boorutagger.db", b"junk" * 100)
    with pytest.raises(ValueError, match="database"):
        backup.restore(bad)
    p = backup.make("manual")
    db.conn().execute("INSERT INTO jobs (status, mode, model, filter_json, rules_json, created, updated) VALUES ('running', 'apply', 'm', '{}', '{}', 1, 1)")
    with pytest.raises(ValueError, match="batch job is running"):
        backup.restore(p)


def test_automatic_backups_keep_the_newest_and_leave_the_rest(monkeypatch):
    assert backup.next_auto() is None  # off
    config.save_settings({"backup_every_hours": 24, "backup_keep": 2})
    assert backup.due()  # never made one: due now
    base = time.time() - 30 * 86400
    manual = backup.make("manual", now=base)
    autos = [backup.make("auto", now=base + t) for t in (1_000, 2_000, 3_000)]
    assert backup.prune(2) == [autos[0].name]
    assert {b["name"] for b in backup.listing()} == {manual.name, autos[1].name, autos[2].name}
    assert backup.start_backup("auto") and wait()["error"] is None
    assert not backup.due() and backup.next_auto() > time.time() + 23 * 3600
    assert len([b for b in backup.listing() if b["kind"] == "auto"]) == 2


def test_the_routes(monkeypatch, tmp_path):
    api = TestClient(app)
    note("one")
    assert api.post("/api/backup").status_code == 200
    wait()
    status = api.get("/api/backup").json()
    name = status["backups"][0]["name"]
    file = api.get(f"/api/backup/file/{name}")
    assert file.status_code == 200 and file.headers["content-type"] == "application/zip"
    # Only backups' own names: nothing else in the folder or outside it.
    assert api.get("/api/backup/file/..%2Fconfig.json").status_code == 404
    assert api.get("/api/backup/file/config.json").status_code == 404
    # Restore one in the folder, and one sent as a file.
    note("two")
    assert api.post(f"/api/backup/restore/{name}").status_code == 200
    assert wait()["error"] is None and noted() == "one"
    note("three")
    r = api.post("/api/backup/upload", content=file.content, headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and wait()["error"] is None and noted() == "one"
    assert not [b for b in backup.listing() if b["kind"] == "upload"]  # (the sent file isn't kept)
    assert api.post("/api/backup/upload", content=b"nope").status_code == 400
    assert api.delete(f"/api/backup/file/{name}").status_code == 200
    assert name not in [b["name"] for b in api.get("/api/backup").json()["backups"]]
    assert api.post("/api/settings", json={"backup_keep": 0}).status_code == 400


def test_stash_backs_up_its_own_database(monkeypatch):
    asked = []

    class Stash:
        def gql(self, q, v=None):
            asked.append(q)
            return {"backupDatabase": "/stash/backups/stash-go.sqlite.20261217.bak"}

    monkeypatch.setattr("app.main.stash", lambda: Stash())
    r = TestClient(app).post("/api/backup/stash")
    assert r.json() == {"result": "/stash/backups/stash-go.sqlite.20261217.bak"}
    assert "backupDatabase(input: {download: false})" in asked[0]
