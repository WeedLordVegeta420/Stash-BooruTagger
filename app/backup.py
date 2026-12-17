"""Backups of the app's own data: its settings (config.json, Stash API key included) and its database
(predictions, jobs, reading history, the 💦 log, undo logs). A backup is one .zip in the backup
folder, made in the background (the database can be gigabytes); automatic ones on a schedule keep
the newest few. Restoring checks the file, backs up what it replaces, then copies it in.

Stash's own database is Stash's to back up: backup_stash() asks it to, into its own backup folder."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import config, db, __version__
from .config import get_settings
from .stash import StashClient

NAME = re.compile(r"^boorutagger-(manual|auto|before-restore|upload)-(\d{8}-\d{6})\.zip$")
REQUIRED_TABLES = {"predictions", "jobs", "job_items", "reading_progress"}
LAST_AUTO = "backup.last_auto"          # app_state key: when the last automatic backup finished
CHECK_SECONDS = 600                     # how often the scheduler looks

_lock = threading.Lock()
_state: dict = {"running": None, "step": "", "started": None, "finished": None, "error": None, "result": None}


def folder() -> Path:
    s = get_settings().backup_dir.strip()
    return Path(s) if s else db.DB_PATH.parent / "backups"


def listing() -> list[dict]:
    """The backups in the folder, newest first."""
    d = folder()
    out = []
    if d.is_dir():
        for p in d.iterdir():
            m = NAME.match(p.name)
            if m and p.is_file():
                st = p.stat()
                out.append({"name": p.name, "kind": m.group(1), "size": st.st_size,
                            "created": datetime.strptime(m.group(2), "%Y%m%d-%H%M%S").timestamp()})
    return sorted(out, key=lambda b: b["created"], reverse=True)


def path_of(name: str) -> Path | None:
    """A backup's file, only for names a backup has (nothing else in or outside the folder)."""
    if not NAME.match(name):
        return None
    p = folder() / name
    return p if p.is_file() else None


def state() -> dict:
    with _lock:
        return dict(_state)


def _begin(what: str) -> bool:
    with _lock:
        if _state["running"]:
            return False
        _state.update(running=what, step="Starting", started=time.time(), finished=None, error=None, result=None)
        return True


def _step(text: str) -> None:
    with _lock:
        _state["step"] = text


def _end(error: str | None = None, result: dict | None = None) -> None:
    with _lock:
        _state.update(running=None, step="", finished=time.time(), error=error, result=result)


def _stamp(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time()).strftime("%Y%m%d-%H%M%S")


# ---- making one --------------------------------------------------------------------------------
def make(kind: str = "manual", now: float | None = None) -> Path:
    """Write a backup now (in this thread): a consistent copy of the database, and the settings file."""
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    name = f"boorutagger-{kind}-{_stamp(now)}.zip"
    target, snap = d / (name + ".part"), d / (name + ".db.part")
    try:
        _step("Copying the database")
        src = sqlite3.connect(db.DB_PATH, timeout=60)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)  # one consistent snapshot, while the app keeps running
        finally:
            dst.close()
            src.close()
        _step("Compressing")
        settings = config.CONFIG_PATH.read_bytes() if config.CONFIG_PATH.exists() else b"{}"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.writestr("manifest.json", json.dumps({"app": "Stash BooruTagger", "version": __version__,
                                                    "created": now or time.time(), "kind": kind}, indent=2))
            z.writestr("config.json", settings)
            z.write(snap, "boorutagger.db")
        os.replace(target, d / name)
    finally:
        for p in (target, snap):
            p.unlink(missing_ok=True)
    return d / name


def prune(keep: int) -> list[str]:
    """Delete automatic backups beyond the newest `keep` (others are only deleted by hand)."""
    gone = []
    for b in [b for b in listing() if b["kind"] == "auto"][max(keep, 1):]:
        (folder() / b["name"]).unlink(missing_ok=True)
        gone.append(b["name"])
    return gone


def start_backup(kind: str = "manual") -> bool:
    """Make a backup in the background. False when a backup or restore is already under way."""
    if not _begin("backup"):
        return False

    def run():
        try:
            if kind == "auto":
                _set_last_auto(time.time())  # (a failed one is tried again at the next due time, not at once)
            p = make(kind)
            if kind == "auto":
                prune(get_settings().backup_keep)
            _end(result={"name": p.name, "size": p.stat().st_size})
        except Exception as e:  # noqa: BLE001 - shown on the Settings page
            _end(error=f"The backup failed: {e}")

    threading.Thread(target=run, name="backup", daemon=True).start()
    return True


# ---- restoring ---------------------------------------------------------------------------------
def check(path: Path) -> dict:
    """Whether a file is a backup of this app: its manifest, settings and database. Raises ValueError."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ValueError("That isn't a backup file (not a .zip).") from None
    with z:
        names = set(z.namelist())
        if not {"manifest.json", "config.json", "boorutagger.db"} <= names:
            raise ValueError("That .zip isn't a Stash BooruTagger backup.")
        try:
            manifest = json.loads(z.read("manifest.json"))
            settings = json.loads(z.read("config.json"))
        except ValueError:
            raise ValueError("The backup's settings can't be read.") from None
        if manifest.get("app") != "Stash BooruTagger" or not isinstance(settings, dict):
            raise ValueError("That .zip isn't a Stash BooruTagger backup.")
    return {"manifest": manifest, "settings": settings}


def _check_db(path: Path) -> None:
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("The backup's database is damaged.")
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not REQUIRED_TABLES <= tables:
            raise ValueError("The backup's database isn't this app's.")
    except sqlite3.DatabaseError:
        raise ValueError("The backup's database can't be read.") from None
    finally:
        c.close()


def restore(path: Path) -> dict:
    """Replace the settings and database with a backup's (in this thread), after backing up both."""
    info = check(path)
    if db.conn().execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running', 'pending')").fetchone()[0]:
        raise ValueError("A batch job is running: pause or finish it first.")
    work = folder() / f"restore-{_stamp()}.part"
    try:
        _step("Unpacking")
        folder().mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path) as z, z.open("boorutagger.db") as src, open(work, "wb") as out:
            shutil.copyfileobj(src, out, 4 << 20)
        _step("Checking the database")
        _check_db(work)
        _step("Backing up what it replaces")
        before = make("before-restore")
        _step("Restoring the database")
        src = sqlite3.connect(work)
        dst = sqlite3.connect(db.DB_PATH, timeout=120, isolation_level=None)
        dst.row_factory = sqlite3.Row  # (as _migrate expects)
        try:
            src.backup(dst)  # page by page into the live file: the app's connections see it at once
            dst.executescript(db.SCHEMA)  # (a backup from an older version gets the newer tables)
            db._migrate(dst)
        finally:
            db.forget_vocab()  # (the restored predictions number their tags their own way)
            dst.close()
            src.close()
        _step("Restoring the settings")
        config.save_settings(info["settings"])  # (ones fixed by environment variables stay)
        return {"before": before.name, "version": info["manifest"].get("version")}
    finally:
        work.unlink(missing_ok=True)


def start_restore(path: Path, delete_after: bool = False) -> bool:
    if not _begin("restore"):
        return False

    def run():
        try:
            result = restore(path)
            db.queue_changed(major=True)
            _end(result=result)
        except ValueError as e:
            _end(error=str(e))
        except Exception as e:  # noqa: BLE001
            _end(error=f"The restore failed: {e}")
        finally:
            if delete_after:
                path.unlink(missing_ok=True)

    threading.Thread(target=run, name="restore", daemon=True).start()
    return True


def upload_path() -> Path:
    folder().mkdir(parents=True, exist_ok=True)
    return folder() / f"boorutagger-upload-{_stamp()}.zip"


# ---- Stash's own backup ------------------------------------------------------------------------
def backup_stash(client: StashClient) -> str | None:
    """Ask Stash to back up its database into its own backup folder; what it answers (its path)."""
    return client.gql("mutation { backupDatabase(input: {download: false}) }")["backupDatabase"]


# ---- the schedule ------------------------------------------------------------------------------
def _last_auto() -> float | None:
    r = db.conn().execute("SELECT value FROM app_state WHERE key = ?", (LAST_AUTO,)).fetchone()
    return float(r[0]) if r else None


def _set_last_auto(at: float) -> None:
    db.conn().execute("INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (LAST_AUTO, str(at)))


def next_auto(now: float | None = None) -> float | None:
    hours = get_settings().backup_every_hours
    if hours <= 0:
        return None
    last = _last_auto()
    return (now or time.time()) if last is None else last + hours * 3600


def due(now: float | None = None) -> bool:
    at = next_auto(now)
    return at is not None and (now or time.time()) >= at


class Scheduler:
    """Starts an automatic backup when one is due (checked every CHECK_SECONDS)."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="backup-schedule", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(30):
            try:
                if due():
                    start_backup("auto")
            except Exception:  # noqa: BLE001 - try again next time
                pass
            self._stop.wait(CHECK_SECONDS)

    def stop(self) -> None:
        self._stop.set()


scheduler = Scheduler()
