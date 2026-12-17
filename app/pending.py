"""Galleries with something waiting: images in the review queue, or gallery tags to add.

Both live in the app's database, not in Stash, so Stash can't filter galleries by them; this
works out the gallery ids for the Library's filter.

- Review: the galleries of the images waiting in writing jobs' review queues (dry runs' queues
  aren't counted, as in the Tagging page's review queue). Which galleries an image is in is looked
  up in Stash once and kept (image_galleries).
- Gallery tags: galleries the gallery tag rule would add to, as last checked (gallery_pending): a
  gallery job, or the gallery's page, records what each gallery it looks at still lacks.
"""
from __future__ import annotations

import json
import threading
import time

from . import db
from .stash import StashClient

KINDS = ("review", "tags")
LOOKUP_CHUNK = 500

_lock = threading.Lock()
_cache: dict = {"version": None, "by_gallery": {}}  # review queue version -> {gallery id: images waiting}

_WAITING = """SELECT DISTINCT i.image_id FROM job_items i JOIN jobs j ON j.id = i.job_id
    WHERE i.status = 'queued' AND i.reviewed IS NULL AND j.mode != 'dry_run' AND j.status != 'undone'
    AND j.kind = 'images'"""


def _galleries_of(client: StashClient, image_ids: list[str]) -> dict[str, list[str]]:
    """Each image's galleries, looking up in Stash (and keeping) the ones not known yet."""
    c = db.conn()
    known: dict[str, list[str]] = {}
    for i in range(0, len(image_ids), LOOKUP_CHUNK):
        chunk = image_ids[i:i + LOOKUP_CHUNK]
        for row in c.execute(f"SELECT image_id, gallery_ids FROM image_galleries WHERE image_id IN ({','.join('?' * len(chunk))})",
                             chunk):
            known[row[0]] = json.loads(row[1])
    todo = [i for i in image_ids if i not in known]
    for i in range(0, len(todo), LOOKUP_CHUNK):
        chunk = todo[i:i + LOOKUP_CHUNK]
        found = {img["id"]: [g["id"] for g in img.get("galleries") or []]
                 for img in client.get_images(chunk, fields="id galleries { id }")}
        rows = [(x, json.dumps(found.get(x, [])), time.time()) for x in chunk]  # deleted: no galleries
        c.executemany("INSERT OR REPLACE INTO image_galleries (image_id, gallery_ids, at) VALUES (?, ?, ?)", rows)
        known.update({x: found.get(x, []) for x in chunk})
    return known


def review_by_gallery(client: StashClient) -> dict[str, int]:
    """{gallery id: images waiting for review}, worked out again only when the queue changes."""
    version = db.queue_version()[0]
    with _lock:
        if _cache["version"] == version:
            return _cache["by_gallery"]
    waiting = [r[0] for r in db.conn().execute(_WAITING)]
    counts: dict[str, int] = {}
    for gallery_ids in _galleries_of(client, waiting).values():
        for g in gallery_ids:
            counts[g] = counts.get(g, 0) + 1
    with _lock:
        _cache.update(version=version, by_gallery=counts)
    return counts


def review_images_in(client: StashClient, gallery_id: str) -> list[str]:
    """The gallery's images waiting for review."""
    waiting = [r[0] for r in db.conn().execute(_WAITING)]
    return [i for i, gs in _galleries_of(client, waiting).items() if gallery_id in gs]


def tags_waiting() -> dict[str, int]:
    """{gallery id: tags and performers the gallery tag rule would still add}, as last checked."""
    return {r[0]: r[1] for r in db.conn().execute("SELECT gallery_id, pending FROM gallery_pending WHERE pending > 0")}


def record_tags(results: list[tuple[str, int | None]]) -> None:
    """What galleries still lack after a check: [(gallery id, how many; None = no longer in Stash)]."""
    if not results:
        return
    now = time.time()
    c = db.conn()
    c.executemany("DELETE FROM gallery_pending WHERE gallery_id = ?", [(g,) for g, n in results if n is None])
    c.executemany("INSERT OR REPLACE INTO gallery_pending (gallery_id, pending, checked) VALUES (?, ?, ?)",
                  [(g, n, now) for g, n in results if n is not None])


def gallery_ids(client: StashClient, kind: str) -> set[str]:
    return set(review_by_gallery(client) if kind == "review" else tags_waiting())

