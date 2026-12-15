"""Settings parsing/persistence (app/config.py) and the predictions store (app/db.py)."""
import json

from app import config, db


# ---- settings ----------------------------------------------------------------------
def test_defaults_without_a_config_file():
    s = config.get_settings()
    assert s.threshold == 0.35 and s.blacklist == [] and s.tag_rules == {}


def test_save_merges_coerces_and_persists():
    s = config.save_settings({"threshold": "0.5", "title_case": 1, "stash_url": " http://x:9999/ ",
                              "blacklist": "simple_background, white background\n\n,  solo ", "bogus": 1})
    assert s.threshold == 0.5 and s.title_case is True
    assert s.stash_url == "http://x:9999"
    assert s.blacklist == ["simple_background", "white background", "solo"]
    on_disk = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
    assert on_disk["threshold"] == 0.5 and "bogus" not in on_disk
    # A second save keeps what the first set.
    assert config.save_settings({"marker_tag": "AI"}).threshold == 0.5


def test_settings_reload_from_disk(monkeypatch):
    config.save_settings({"model": "wd-swinv2-tagger-v3"})
    monkeypatch.setattr(config, "_settings", None)
    assert config.get_settings().model == "wd-swinv2-tagger-v3"


def test_malformed_values_fall_back_to_safe_types():
    s = config.save_settings({"tag_rules": "nonsense", "blacklist": ["a", "", " b "]})
    assert s.tag_rules == {} and s.blacklist == ["a", "b"]


def test_environment_overrides_the_file(monkeypatch):
    config.save_settings({"stash_url": "http://file:1"})
    monkeypatch.setenv("STASH_URL", "http://env:2/")
    monkeypatch.setenv("STASH_API_KEY", "k")
    monkeypatch.setattr(config, "_settings", None)
    s = config.get_settings()
    assert s.stash_url == "http://env:2" and s.stash_api_key == "k"


def test_environment_values_are_never_saved_to_the_file(monkeypatch):
    config.save_settings({"stash_url": "http://file:1", "stash_api_key": "file-key"})
    monkeypatch.setenv("STASH_URL", "http://stash:9999")
    monkeypatch.setenv("STASH_API_KEY", "env-key")
    monkeypatch.setattr(config, "_settings", None)
    # Saving other settings (the form sends every field) keeps the file's own Stash URL and key.
    s = config.save_settings({"threshold": 0.5, "stash_url": "http://typed:3", "stash_api_key": "typed"})
    assert (s.stash_url, s.stash_api_key, s.threshold) == ("http://stash:9999", "env-key", 0.5)
    stored = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
    assert (stored["stash_url"], stored["stash_api_key"], stored["threshold"]) == ("http://file:1", "file-key", 0.5)
    monkeypatch.delenv("STASH_URL")
    monkeypatch.delenv("STASH_API_KEY")
    monkeypatch.setattr(config, "_settings", None)
    assert config.get_settings().stash_url == "http://file:1"


def test_public_stash_address(monkeypatch):
    assert config.save_settings({"stash_public_url": "http://nas:9999/"}).stash_public_url == "http://nas:9999"
    monkeypatch.setenv("STASH_PUBLIC_URL", "http://env-nas:9999")
    monkeypatch.setattr(config, "_settings", None)
    assert config.get_settings().stash_public_url == "http://env-nas:9999"


# ---- predictions -------------------------------------------------------------------
PREDS = [{"name": "long_hair", "category": "general", "score": 0.91},
         {"name": "rem_(re:zero)", "category": "character", "score": 0.5},
         {"name": "general", "category": "rating", "score": 0.7}]


def test_prediction_round_trip():
    db.put_predictions("m", [("1", "md5:a", PREDS)])
    assert db.get_prediction("m", "1", "md5:a") == PREDS


def test_changed_file_or_other_model_is_a_miss():
    db.put_predictions("m", [("1", "md5:a", PREDS)])
    assert db.get_prediction("m", "1", "md5:b") is None
    assert db.get_prediction("other", "1", "md5:a") is None


def test_replacing_a_prediction():
    db.put_predictions("m", [("1", "md5:a", PREDS)])
    db.put_predictions("m", [("1", "md5:b", PREDS[:1])])
    assert db.get_prediction("m", "1", "md5:b") == PREDS[:1]
    assert db.stats()["predictions"] == 1


def test_get_predictions_in_bulk_checks_fingerprints_across_chunks():
    items = [(str(i), f"fp{i}", PREDS[:1]) for i in range(1200)]
    db.put_predictions("m", items)
    wanted = {str(i): f"fp{i}" for i in range(1200)}
    wanted["5"] = "changed"
    wanted["5000"] = "never saved"
    got = db.get_predictions("m", wanted)
    assert len(got) == 1199 and "5" not in got and got["1199"] == PREDS[:1]


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    import sqlite3
    import threading
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, updated REAL NOT NULL,
                   status TEXT NOT NULL, mode TEXT NOT NULL, model TEXT NOT NULL, filter_json TEXT NOT NULL,
                   rules_json TEXT NOT NULL, max_images INTEGER, cursor_last_id INTEGER NOT NULL DEFAULT 0,
                   total_estimate INTEGER, error TEXT)""")
    old.execute("""CREATE TABLE job_items (job_id INTEGER NOT NULL, image_id TEXT NOT NULL, status TEXT NOT NULL,
                   reasons TEXT, added_tag_ids TEXT, added_performer_ids TEXT, error TEXT,
                   processed_at REAL NOT NULL, PRIMARY KEY (job_id, image_id)) WITHOUT ROWID""")
    old.commit()
    old.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_local", threading.local())
    monkeypatch.setattr(db, "_initialised", False)
    cols = {r["name"] for r in db.conn().execute("PRAGMA table_info(jobs)")}
    assert {"processed", "stats_json", "retry_failed", "run_seconds"} <= cols
    cols = {r["name"] for r in db.conn().execute("PRAGMA table_info(job_items)")}
    assert {"plan", "reviewed"} <= cols
    db.conn().close()


def test_queue_version_counts_major_changes_separately():
    v, major = db.queue_version()
    db.queue_changed()
    db.queue_changed(major=True)
    assert db.queue_version() == (v + 2, major + 1)


def test_blur_images_defaults_off_and_saves():
    assert config.get_settings().blur_images is False
    assert config.save_settings({"blur_images": True}).blur_images is True
