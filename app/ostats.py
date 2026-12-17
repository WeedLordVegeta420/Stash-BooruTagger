"""O counts over time, for the Library Dashboard.

Stash keeps a dated O history for scenes only: an image just has its count. So the app keeps its
own log (o_events), from the time it starts watching:
- a 💦 pressed in the reader is logged then, with the gallery being read;
- every CHECK_SECONDS (and before the Dashboard's statistics are shown) the O count of every
  image with one is compared with the last check (o_seen): a change made elsewhere, in Stash
  itself, is logged when it's found, with the image's first gallery.
The first check only notes the counts as they are (nothing before it is dated). Nothing is watched
while the O counter is turned off in Settings.
"""
from __future__ import annotations

import threading
import time

from . import db
from .config import get_settings
from .stash import StashClient

CHECK_SECONDS = 15 * 60
FRESH_SECONDS = 120          # the Dashboard checks first unless one ran this recently
STARTED = "o_watch.started"  # app_state: when the first check noted the counts (the log starts there)
CHECKED = "o_watch.checked"

O_IMAGES_Q = """{ findImages(filter: {per_page: -1}, image_filter: {o_counter: {value: 0, modifier: GREATER_THAN}}) {
    images { id o_counter galleries { id } } } }"""

_lock = threading.Lock()


def _state(key: str) -> float | None:
    row = db.conn().execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return float(row[0]) if row else None


def _set_state(key: str, value: float) -> None:
    db.conn().execute("INSERT OR REPLACE INTO app_state (key, value) VALUES (?, ?)", (key, str(value)))


def started() -> float | None:
    return _state(STARTED)


def check(client: StashClient, now: float | None = None) -> int:
    """Compare every image's O count with the last check and log the changes. Returns how many."""
    if not get_settings().o_counter:
        return 0
    now = now or time.time()
    images = client.gql(O_IMAGES_Q)["findImages"]["images"]
    current = {i["id"]: (i["o_counter"], (i.get("galleries") or [{}])[0].get("id")) for i in images}
    c = db.conn()
    with _lock:
        first = started() is None
        seen = {r[0]: (r[1], r[2]) for r in c.execute("SELECT image_id, count, gallery_id FROM o_seen")}
        events = []
        if not first:
            for image_id, (n, gallery) in current.items():
                old = seen.get(image_id, (0, None))[0]
                if n != old:
                    events.append((now, image_id, gallery, n - old, "stash"))
            for image_id, (old, gallery) in seen.items():
                if image_id not in current and old:
                    events.append((now, image_id, gallery, -old, "stash"))
        c.execute("BEGIN")
        try:
            c.executemany("INSERT INTO o_events (at, image_id, gallery_id, delta, source) VALUES (?, ?, ?, ?, ?)", events)
            c.execute("DELETE FROM o_seen")
            c.executemany("INSERT INTO o_seen (image_id, count, gallery_id) VALUES (?, ?, ?)",
                          [(i, n, g) for i, (n, g) in current.items()])
            if first:
                _set_state(STARTED, now)
            _set_state(CHECKED, now)
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return len(events)


def check_if_stale(client: StashClient, now: float | None = None) -> None:
    now = now or time.time()
    last = _state(CHECKED)
    if last is None or now - last > FRESH_SECONDS:
        check(client, now)


def pressed(image_id: str, gallery_id: str | None, delta: int, count: int, now: float | None = None) -> None:
    """A 💦 pressed (or undone) in the reader: logged now, and noted as seen so the next check
    doesn't log it again. (Before the first check, the check will see it in the count.)"""
    if started() is None:
        return
    c = db.conn()
    with _lock:
        c.execute("INSERT INTO o_events (at, image_id, gallery_id, delta, source) VALUES (?, ?, ?, ?, 'reader')",
                  (now or time.time(), image_id, gallery_id, delta))
        if count > 0:
            c.execute("""INSERT INTO o_seen (image_id, count, gallery_id) VALUES (?, ?, ?)
                         ON CONFLICT(image_id) DO UPDATE SET count = excluded.count""", (image_id, count, gallery_id))
        else:
            c.execute("DELETE FROM o_seen WHERE image_id = ?", (image_id,))


def totals() -> dict:
    """The O counts as last checked: in all, and how many images have any."""
    n, total = db.conn().execute("SELECT COUNT(*), COALESCE(SUM(count), 0) FROM o_seen").fetchone()
    return {"total": total, "images": n}


def added(start: float, end: float) -> int:
    return db.conn().execute("SELECT COALESCE(SUM(delta), 0) FROM o_events WHERE at >= ? AND at < ?",
                             (start, end)).fetchone()[0]


def events_since(start: float) -> list:
    return db.conn().execute("SELECT at, gallery_id, delta FROM o_events WHERE at >= ?", (start,)).fetchall()


class Watcher:
    """Checks every CHECK_SECONDS in a thread of its own."""

    def __init__(self, client_factory=None):
        self.client_factory = client_factory
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="o-watch", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(5):
            try:
                if get_settings().o_counter:
                    last = _state(CHECKED)
                    if last is None or time.time() - last >= CHECK_SECONDS:
                        client = (self.client_factory or (lambda: StashClient(get_settings())))()
                        try:
                            check(client)
                        finally:
                            client.close()
            except Exception:  # noqa: BLE001 - Stash away or busy: try again next time
                pass
            self._stop.wait(60)

    def stop(self) -> None:
        self._stop.set()


watcher = Watcher()
