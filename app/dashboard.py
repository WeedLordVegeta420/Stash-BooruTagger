"""The dashboard: tagging progress over the whole library, and what's waiting on the other pages.

Everything is counted from Stash and the app's own database; nothing is stored. What takes Stash
long on a large library is kept for a while and done one at a time: the image counts (CACHE_SECONDS),
and the cards that list every tag or performer (HEAVY, CARD_SECONDS, or until the app changes a tag
or performer), so opening the page, or coming back to it, doesn't swamp Stash."""
from __future__ import annotations

import threading
import time

from . import batch, details, duplicates, feedback, hierarchy, missing, taggroups
from .config import get_settings
from .stash import StashClient, structure_generation

# How "done" is measured: the image list mode that holds the images still to do.
MEASURES = {
    "tagged": {"label": "At least one tag", "todo_mode": "untagged",
               "done": "tagged", "todo": "without tags"},
    "organized": {"label": "Marked organized", "todo_mode": "unorganized",
                  "done": "organized", "todo": "not organized"},
    "marker": {"label": "Has the marker tag", "todo_mode": "unmarked",
               "done": "with the marker tag", "todo": "without it"},
}
CACHE_SECONDS = 300
CARD_SECONDS = 600
HEAVY = ("details", "hierarchy", "duplicates")

_cache: dict[tuple, tuple[float, int]] = {}
_lock = threading.Lock()
_heavy = threading.Lock()  # one slow Stash count at a time
_cards: dict[str, tuple[float, int, dict]] = {}  # card -> (when, structure generation, result)


def _count(key: tuple, fn, refresh: bool) -> tuple[int, float]:
    """A count, and when it was counted: kept CACHE_SECONDS unless refreshed."""
    with _lock:
        hit = _cache.get(key)
    if hit and not refresh and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1], hit[0]
    with _heavy:
        value, at = fn(), time.time()
    with _lock:
        _cache[key] = (at, value)
    return value, at


def progress(client: StashClient, measure: str, refresh: bool = False) -> dict:
    s = get_settings()
    m = MEASURES[measure]
    exclude = None
    if measure == "marker":
        if not s.marker_tag:
            raise ValueError("No marker tag is set in Settings.")
        tag = client.lookup_tag(s.marker_tag)
        exclude = tag["id"] if tag else None
    total, total_at = _count(("all",), lambda: client.count_images("all", ""), refresh)
    # Without the marker tag in Stash yet, no image has it ("unmarked" would count every image).
    if measure == "marker" and exclude is None:
        todo, todo_at = total, total_at
    else:
        todo, todo_at = _count((measure, s.marker_tag if measure == "marker" else ""),
                               lambda: client.count_images(m["todo_mode"], "", exclude), refresh)
    todo = min(todo, total)  # the two counts may be a few minutes apart
    return {"measure": measure, "label": m["label"], "done_label": m["done"], "todo_label": m["todo"],
            "todo_mode": m["todo_mode"], "total": total, "done": total - todo, "todo": todo,
            "updated": min(total_at, todo_at), "marker_tag": s.marker_tag}


# ---- what's waiting on the other pages ---------------------------------------------------------
def _review(client: StashClient) -> dict:
    r = batch.review_jobs()
    return {"images": r["all"], "jobs": len(r["jobs"])}


def _missing(client: StashClient) -> dict:
    p = missing.page(None, client, "missing", "", "", 1, 1)
    return {"missing": p["missing"], "handled": p["handled"], "waiting": p["waiting"]}


def _details(client: StashClient) -> dict:
    out = {}
    for kind in ("tag", "performer"):
        items = [it for it in details.list_entries(client, kind, "either")["items"] if not it["skipped"]]
        out[kind] = {"entries": len(items), "no_text": sum(not it["has_text"] for it in items),
                     "no_image": sum(not it["has_image"] for it in items)}
    return out


def _hierarchy(client: StashClient) -> dict:
    # Only what's already saved from Danbooru: opening the page fetches the rest.
    return {"parents": hierarchy.build(client)["todo"], "parents_complete": hierarchy.status(client, start=False)["ready"],
            "groups": taggroups.build(client)["todo"], "groups_complete": taggroups.status(client, start=False)["ready"]}


def _duplicates(client: StashClient) -> dict:
    out = {"complete": duplicates.status(client, start=False)["ready"]}
    for kind in ("tag", "performer"):
        groups = [g for g in duplicates.build(client, kind)["groups"] if not g["dismissed"]]
        out[kind] = {"groups": len(groups), "likely": sum(g["strong"] for g in groups)}
    return out


def _accuracy(client: StashClient) -> dict:
    model = get_settings().model
    return {"model": model, "recommendations": sum(1 for e in feedback.analyse(model) if e.get("recommendation"))}


TODO = {"review": _review, "missing": _missing, "details": _details, "hierarchy": _hierarchy,
        "duplicates": _duplicates, "accuracy": _accuracy}


def todo(client: StashClient, card: str, refresh: bool = False) -> dict:
    if card not in HEAVY:
        return TODO[card](client)  # (counted in the app's own database: quick)
    hit = _cards.get(card)
    if not refresh and hit and hit[1] == structure_generation() and time.time() - hit[0] < CARD_SECONDS:
        return hit[2]
    with _heavy:
        hit = _cards.get(card)  # (counted while this one waited its turn?)
        if not refresh and hit and hit[1] == structure_generation() and time.time() - hit[0] < CARD_SECONDS:
            return hit[2]
        generation = structure_generation()
        result = TODO[card](client)
        _cards[card] = (time.time(), generation, result)
        return result
