"""Batch jobs: run the tagger over a filtered image list in the background.

A job pages through Stash by ascending image id, reuses saved predictions, downloads and
scores the rest on a thread pool + batched inference, then lets the rules decide per image
what would be auto-applied, created, or queued for review. Everything is recorded in SQLite
(job_items), so jobs resume after a restart.
"""
from __future__ import annotations

import json
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, fields, replace

from . import autorate, danbooru, db, feedback, gallerytags, media, ownertags, pending, storage, taggers, taggroups
from .config import Settings, get_settings
from .matching import find_tag, fingerprint, image_summary, match_predictions
from .stash import StashClient, StashError

MODES = ("dry_run", "auto_review", "auto_only")
ENABLED_MODES = MODES
FILTER_MODES = ("untagged", "unorganized", "unmarked", "noperformers", "all")
PAGE_SIZE = 200
DOWNLOAD_WORKERS = 16  # ~50-90 img/s from Stash when reading in id order
BATCH_SIZE = 8         # fastest GPU batch for WD ViT on an RTX 3080


@dataclass
class Rules:
    # None (left blank): never. Nothing is created without auto-applying it either.
    auto_threshold: float | None = 0.85             # existing general tags at/above this are applied
    auto_character_threshold: float | None = 0.95   # existing performers (and their series) at/above this
    auto_create_threshold: float | None = None      # create new tags/performers at/above this
    review_min_confident: int = 3            # queue if fewer confident tags than this (0 = off)
    # Queue when a confident tag (one that would be auto-applied if it existed) or a likely
    # performer (>= the character threshold) would have to be created.
    review_new: bool = True
    review_uncertain_characters: bool = True  # queue when a character is likely but below auto
    # Only characters and series: the model's general and rating tags are left alone entirely (not
    # applied, queued or counted), e.g. a second job with a model that knows newer characters.
    characters_only: bool = False
    no_marker: bool = False  # don't add the marker tag (Settings) to the images the job writes or checks
    # Accept a performer below auto-apply when most of the image's gallery has it (GALLERY_SHARE of
    # its other pages), if the model gave it at least gallery_performer_threshold (None: the
    # Settings character threshold). For the stragglers of a gallery whose other pages have it.
    gallery_performers: bool = True
    gallery_performer_threshold: float | None = None

    @classmethod
    def defaults(cls, s: Settings | None = None) -> "Rules":
        """A new job's rules: the defaults from Settings."""
        s = s or get_settings()
        return cls(auto_threshold=_score(s.batch_auto_threshold),
                   auto_character_threshold=_score(s.batch_auto_character_threshold),
                   auto_create_threshold=_score(s.batch_auto_create_threshold),
                   review_min_confident=s.batch_review_min_confident, review_new=s.batch_review_new,
                   review_uncertain_characters=s.batch_review_uncertain_characters,
                   gallery_performers=s.batch_gallery_performers,
                   gallery_performer_threshold=_score(s.batch_gallery_performer_threshold))

    @classmethod
    def from_dict(cls, data: dict, base: "Rules | None" = None) -> "Rules":
        """base: what a rule left out is (a job saved before a rule existed: the built-in value)."""
        r = replace(base) if base else cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            v = data[f.name]
            if f.name in BLANKABLE:
                v = None if v is None or str(v).strip() == "" else float(v)
            elif isinstance(getattr(r, f.name), bool):
                v = bool(v)
            elif isinstance(getattr(r, f.name), int):
                v = int(v)
            else:
                v = float(v)
            setattr(r, f.name, v)
        return r


OPTIONAL = ("auto_threshold", "auto_character_threshold", "auto_create_threshold")  # blank: never
BLANKABLE = OPTIONAL + ("gallery_performer_threshold",)  # (blank: the character threshold)
GALLERY_SHARE = 0.75     # the share of a gallery's other pages that must have the performer
GALLERY_MIN_OTHERS = 3   # ...of at least this many other pages


def is_character(item: dict) -> bool:
    """A character (as a performer, or a tag) or a series: what a characters-only job looks at."""
    return item["kind"] == "performer" or item.get("category") in ("character", "copyright")


def _score(v) -> float | None:
    """A threshold from Settings: blank (or unreadable) is None, never."""
    try:
        return float(v) if str(v).strip() else None
    except ValueError:
        return None


# ---- rules -----------------------------------------------------------------------
def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def decide(items: list[dict], rules: Rules, s: Settings, gallery: dict[str, float] | None = None) -> dict:
    """What the rules do with one image's matched suggestions (see matching.match_predictions).
    gallery: {performer id: share} for the performers most of the image's gallery has (see
    gallery_support); with the gallery_performers rule they're applied below auto-apply."""
    plan = {"tags": [], "new_tags": [], "performers": [], "new_performers": [], "reasons": [], "missing": []}
    confident = 0
    create = rules.auto_create_threshold
    accepted = {it["name"]: gallery[it["match_id"]] for it in items if gallery and gallery_candidate(it, rules, s)
                and it["match_id"] in gallery}  # model tag -> share: characters accepted for their gallery
    for it in items:
        score, name = it["score"], it["display"]
        if rules.characters_only and not is_character(it):
            continue
        if it["kind"] == "performer" or it["category"] == "copyright":  # (series follow their character)
            auto, review_at = rules.auto_character_threshold, s.character_threshold
        else:
            auto, review_at = rules.auto_threshold, s.threshold
        # need: to be applied; sure: to count as confident (the auto-apply threshold, or with
        # auto-apply off, the Settings threshold that pre-ticks a suggestion).
        need = float("inf") if auto is None else auto
        sure = review_at if auto is None else auto
        # Per-tag rules learned from reviews (see app/feedback.py): a tag's own threshold
        # raises every bar; "never auto-apply" leaves it for review only.
        own = it.get("own_threshold")
        if own is not None:
            need, sure, review_at = max(need, own), max(sure, own), max(review_at, own)
        if it.get("no_auto"):  # (this one tag, from Accuracy: not confident, and not queued as new either)
            need = sure = float("inf")
        if it["on_image"]:
            confident += score >= sure
            continue
        if it["kind"] == "performer":
            if it["match_id"]:
                if score >= need:
                    plan["performers"].append({"id": it["match_id"], "name": name, "score": score})
                elif it["name"] in accepted:
                    plan["performers"].append({"id": it["match_id"], "name": name, "score": score,
                                               "gallery": round(accepted[it["name"]], 3)})
                elif score >= review_at and rules.review_uncertain_characters:
                    plan["reasons"].append(f"Uncertain character: {name} ({_pct(score)})")
            elif s.create_missing_performers:
                if create is not None and score >= max(create, need):
                    plan["new_performers"].append({"name": it["new_name"], "disambiguation": it["new_disambiguation"],
                                                   "alias": it["name"], "display": name, "score": score})
                elif score >= review_at and rules.review_new:
                    plan["reasons"].append(f"New performer: {name} ({_pct(score)})")
                    plan["missing"].append({"kind": "performer", "name": name, "booru": it["name"]})
        else:
            series = it["category"] == "copyright"
            if it["match_id"]:
                if score >= need:
                    plan["tags"].append({"id": it["match_id"], "name": name, "score": score})
                elif series and accepted and set(it.get("via") or []) & set(accepted):  # (its character's)
                    plan["tags"].append({"id": it["match_id"], "name": name, "score": score, "gallery": True})
            elif s.create_missing_tags:
                if create is not None and score >= max(create, need):
                    plan["new_tags"].append({"name": name, "series": series, "score": score, "booru": it["name"]})
                elif score >= sure and rules.review_new:
                    plan["reasons"].append(f"New {'series ' if series else ''}tag: {name} ({_pct(score)})")
                    plan["missing"].append({"kind": "series" if series else "tag", "name": name, "booru": it["name"]})
    added = sum(len(plan[k]) for k in ("tags", "new_tags", "performers", "new_performers"))
    confident += added
    if rules.review_min_confident and not rules.characters_only and confident < rules.review_min_confident:
        plan["reasons"].append(f"Only {confident} confident tag{'s' if confident != 1 else ''}")
    plan["added"] = added
    return plan


def gallery_candidate(it: dict, rules: Rules, s: Settings) -> bool:
    """A performer that its gallery could get accepted: existing, not on the image, below
    auto-apply, and scored at least the rule's threshold."""
    if not rules.gallery_performers or it["kind"] != "performer" or not it["match_id"] or it["on_image"]:
        return False
    if it.get("no_auto"):  # (never auto-apply, from Accuracy)
        return False
    need = float("inf") if rules.auto_character_threshold is None else rules.auto_character_threshold
    least = rules.gallery_performer_threshold
    least = s.character_threshold if least is None else least
    if it.get("own_threshold") is not None:
        least = max(least, it["own_threshold"])
    return least <= it["score"] < need


def gallery_support(client: StashClient, image_ids: list[str], planned: dict[str, set[str]]) -> dict[str, dict[str, float]]:
    """{image id: {performer id: share}}: the performers at least GALLERY_SHARE of the other pages of
    one of its galleries have (galleries of at least GALLERY_MIN_OTHERS other pages). Counted as the
    galleries are now in Stash, plus planned: what this page of the job is adding ({image id:
    performer ids})."""
    galleries_of = pending._galleries_of(client, image_ids)
    out: dict[str, dict[str, float]] = {}
    pages: dict[str, dict[str, set[str]]] = {}  # gallery -> {image id: performer ids}
    for image_id in image_ids:
        for g in galleries_of.get(image_id) or []:
            if g not in pages:
                data = client.gql(GALLERY_PERFORMERS_Q, {"f": {"per_page": -1},
                                                         "i": {"galleries": {"value": [g], "modifier": "INCLUDES"}}})["findImages"]["images"]
                pages[g] = {img["id"]: {p["id"] for p in img.get("performers") or []} | planned.get(img["id"], set())
                            for img in data}
            others = [perfs for i, perfs in pages[g].items() if i != image_id]
            if len(others) < GALLERY_MIN_OTHERS:
                continue
            for pid, n in Counter(p for perfs in others for p in perfs).items():
                share = n / len(others)
                if share >= GALLERY_SHARE and share > out.setdefault(image_id, {}).get(pid, 0):
                    out[image_id][pid] = share
    return out


GALLERY_PERFORMERS_Q = """query($f: FindFilterType, $i: ImageFilterType) {
  findImages(filter: $f, image_filter: $i) { images { id performers { id } } } }"""


def status_for(plan: dict, mode: str) -> str:
    if plan["reasons"] and mode != "auto_only":
        return "queued"
    return "applied" if plan["added"] else "skipped"


# ---- jobs ------------------------------------------------------------------------
def _settings_snapshot() -> dict:
    data = asdict(get_settings())
    data.pop("stash_api_key", None)
    return data


def create_job(mode: str, filter_mode: str, query: str, model: str, rules: dict, max_images: int | None,
               after: int = 0, upto: int | None = None, origin: str | None = None,
               gallery: str | None = None, gallery_name: str | None = None) -> int:
    """A tagging job. after/upto limit it to images with ids in (after, upto] (keeping new images
    tagged); origin "auto" marks a job the app started itself; gallery: only that gallery's images
    (started from its page)."""
    if mode not in ENABLED_MODES:
        raise ValueError(f"Mode {mode!r} is not available yet")
    if filter_mode not in FILTER_MODES:
        raise ValueError(f"Unknown image filter {filter_mode!r}")
    if model not in taggers.MODELS:
        raise ValueError(f"Unknown model {model!r}")
    s = get_settings()
    if filter_mode == "unmarked" and not s.marker_tag:
        raise ValueError("Set a marker tag in Settings to use this filter.")
    client = StashClient(s)
    try:
        exclude = _marker_id(client, s) if filter_mode == "unmarked" else None
        if upto is not None:
            total = client.count_images_between(filter_mode, exclude, after, upto)
        else:
            total = client.find_images(1, 1, filter_mode, query, "id", "ASC", exclude, gallery=gallery)["count"]
    finally:
        client.close()
    now = time.time()
    frozen = {"rules": asdict(Rules.from_dict(rules, Rules.defaults())), "settings": _settings_snapshot()}
    filt = {"mode": filter_mode, "q": query, **({"after": after, "upto": upto} if upto is not None else {}),
            **({"gallery": str(gallery), "gallery_name": gallery_name or f"Gallery {gallery}"} if gallery else {})}
    cur = db.conn().execute(
        """INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json, max_images, total_estimate,
           cursor_last_id, origin) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (now, now, mode, model, json.dumps(filt), json.dumps(frozen), max_images or None, total, after, origin),
    )
    runner.wake()
    return cur.lastrowid


def _marker_id(client: StashClient, s: Settings) -> str | None:
    tag = client.lookup_tag(s.marker_tag) if s.marker_tag else None
    return tag["id"] if tag else None


def job_row(job_id: int) -> dict | None:
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job_dict(row) if row else None


def gallery_job(gallery_id: str) -> dict | None:
    """The latest tagging job started for one gallery (from its page), if any."""
    row = db.conn().execute(
        "SELECT * FROM jobs WHERE kind = 'images' AND json_extract(filter_json, '$.gallery') = ? ORDER BY id DESC LIMIT 1",
        (str(gallery_id),)).fetchone()
    return _job_dict(row) if row else None


def list_jobs() -> list[dict]:
    return [_job_dict(r) for r in db.conn().execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 100")]


def _job_dict(row) -> dict:
    d = dict(row)
    d["filter"] = json.loads(d.pop("filter_json"))
    frozen = json.loads(d.pop("rules_json"))
    d["rules"] = frozen["rules"]
    d["stats"] = json.loads(d.pop("stats_json") or "{}")
    d["recheck"] = json.loads(d.pop("recheck_json") or "null")
    limits = [x for x in (d["max_images"], d["total_estimate"]) if x is not None]
    target = d["target"] = min(limits) if limits else None
    d["rate"] = d["processed"] / d["run_seconds"] if d["run_seconds"] > 0 else None
    live = runner.live(d["id"])
    if live:
        d.update(live)
    if d.get("rate") and target:
        d["eta_seconds"] = max(0, target - d["processed"]) / d["rate"]
    d["waiting"] = db.conn().execute(
        "SELECT COUNT(*) FROM job_items WHERE job_id = ? AND status = 'queued' AND reviewed IS NULL", (d["id"],)
    ).fetchone()[0] if d["queued"] else 0
    return d


def job_items(job_id: int, status: str | None, limit: int, offset: int) -> dict:
    where, args = "job_id = ?", [job_id]
    if status:
        where += " AND status = ?"
        args.append(status)
    rows = db.conn().execute(
        f"SELECT image_id, status, reasons, plan, error, processed_at, reviewed FROM job_items WHERE {where} "
        f"ORDER BY processed_at DESC, CAST(image_id AS INTEGER) DESC LIMIT ? OFFSET ?",
        (*args, limit, offset),
    ).fetchall()
    return {"items": [{
        "image_id": r["image_id"], "status": r["status"], "error": r["error"], "reviewed": r["reviewed"],
        "reasons": json.loads(r["reasons"] or "[]"), "plan": db.load_plan(r["plan"]),
        "trimmed": r["plan"] is None,   # (no plan kept: trimmed after the job finished, see storage.py)
    } for r in rows]}


# ---- review queue ------------------------------------------------------------------
# Queued images wait here (never in Stash) until they are saved in the tagger. "All jobs"
# means the writing jobs; a dry run's queue is only shown when that job is picked.
def _queue_where(job_id: int | None) -> tuple[str, list]:
    where = "i.status = 'queued' AND i.reviewed IS NULL"
    if job_id:
        return where + " AND i.job_id = ?", [job_id]
    return where + " AND j.mode != 'dry_run' AND j.status != 'undone'", []


def review_page(job_id: int | None, page: int, per_page: int, only: list[str] | None = None) -> tuple[int, list[str]]:
    """A page of the review queue (one job's, or every writing job's); only: just these images."""
    where, args = _queue_where(job_id)
    if only is not None:
        where += " AND i.image_id IN (SELECT value FROM json_each(?))"
        args = [*args, json.dumps(only)]
    base = f"FROM {db.QUEUE_ITEMS} JOIN jobs j ON j.id = i.job_id WHERE {where}"
    count = db.conn().execute(f"SELECT COUNT(DISTINCT i.image_id) {base}", args).fetchone()[0]
    rows = db.conn().execute(
        f"SELECT DISTINCT i.image_id {base} ORDER BY CAST(i.image_id AS INTEGER) LIMIT ? OFFSET ?",
        (*args, per_page, (max(page, 1) - 1) * per_page)).fetchall()
    return count, [r[0] for r in rows]


def review_jobs() -> dict:
    """Jobs with images still waiting for review."""
    rows = db.conn().execute(
        f"""SELECT j.id, j.mode, j.created, COUNT(*) AS waiting FROM {db.QUEUE_ITEMS} JOIN jobs j ON j.id = i.job_id
            WHERE i.status = 'queued' AND i.reviewed IS NULL AND j.status != 'undone'
            GROUP BY j.id ORDER BY j.id DESC""").fetchall()
    total = review_page(None, 1, 0)[0]
    return {"all": total, "jobs": [dict(r) for r in rows]}


def review_info(image_id: str, job_id: int | None = None) -> dict | None:
    """Why the image was queued, and what the rules would have applied (newest job first)."""
    where, args = _queue_where(job_id)
    row = db.conn().execute(
        f"""SELECT i.job_id, j.mode, j.model, j.rules_json, i.reasons, i.plan FROM job_items i INDEXED BY job_items_image
            JOIN jobs j ON j.id = i.job_id
            WHERE i.image_id = ? AND {where} ORDER BY i.job_id DESC LIMIT 1""", (image_id, *args)).fetchone()
    if row is None:
        return None
    rules = (json.loads(row["rules_json"] or "{}").get("rules") or {})
    return {"job_id": row["job_id"], "mode": row["mode"], "model": row["model"],
            "characters_only": bool(rules.get("characters_only")), "no_marker": bool(rules.get("no_marker")),
            "reasons": json.loads(row["reasons"] or "[]"), "plan": db.load_plan(row["plan"])}


def mark_auto(predictions: list[dict], plan: dict) -> None:
    """Flag the suggestions the job's rules would have applied by themselves."""
    ids = {("tag", t["id"]) for t in plan.get("tags", [])} | {("performer", p["id"]) for p in plan.get("performers", [])}
    names = {("tag", t["name"]) for t in plan.get("new_tags", [])} | \
            {("performer", p.get("display") or p["name"]) for p in plan.get("new_performers", [])}
    for p in predictions:
        if (p["kind"], p.get("match_id")) in ids or (not p.get("match_id") and (p["kind"], p["display"]) in names):
            p["auto"] = True


def mark_reviewed(image_ids: list[str]) -> int:
    if not image_ids:
        return 0
    cur = db.conn().execute(
        f"UPDATE job_items SET reviewed = ? WHERE status = 'queued' AND reviewed IS NULL "
        f"AND image_id IN ({','.join('?' * len(image_ids))})", (time.time(), *image_ids))
    if cur.rowcount:
        db.queue_changed()
    return cur.rowcount


TERMINAL = ("done", "cancelled", "paused", "failed")
RECHECKABLE = ("done", "cancelled", "paused")


def set_status(job_id: int, action: str, delete_created: bool = False) -> dict:
    job = job_row(job_id)
    if not job:
        raise KeyError(job_id)
    st = job["status"]
    if action == "pause" and st in ("running", "pending"):
        if st == "running":
            runner.request("pause")
        else:
            _update(job_id, status="paused")
    elif action == "resume" and st == "paused":
        _update(job_id, status="pending")
        runner.wake()
    elif action == "cancel" and st in ("running", "pending", "paused"):
        if st == "running":
            runner.request("cancel")
        elif job["recheck"]:  # cancelling a re-check gives the job back as it was
            _update(job_id, status=job["recheck"]["return"], recheck_json=None)
        else:
            _update(job_id, status="cancelled")
    elif action == "retry" and st in ("done", "cancelled", "paused") and job["failed"] and not job["recheck"]:
        _update(job_id, status="pending", retry_failed=1)
        runner.wake()
    elif action == "recheck" and st in RECHECKABLE and job["waiting"] and not job["retry_failed"]:
        _start_recheck(job)
        runner.wake()
    elif action == "undo" and st in TERMINAL and job["mode"] != "dry_run":
        stats = job["stats"]
        stats["undo_delete_created"] = bool(delete_created)
        stats["undo_return_status"] = st
        _update(job_id, status="undo_pending", stats_json=json.dumps(stats))
        runner.wake()
    else:
        if action == "undo" and job["mode"] == "dry_run":
            raise ValueError("A dry run wrote nothing, so there is nothing to undo")
        if action == "recheck" and st in RECHECKABLE:
            raise ValueError("Finish retrying the failed images first" if job["retry_failed"]
                             else "No images are waiting for review")
        if action == "recheck" and st in ("running", "pending"):
            raise ValueError("Pause the job to re-check its queue")
        raise ValueError(f"Can't {action} a {st} job")
    return job_row(job_id)


def delete_job(job_id: int) -> dict:
    """Remove a job and its per-image records. For a writing job that also drops its undo
    log and whatever it still has waiting in the review queue (the UI warns about both)."""
    job = job_row(job_id)
    if not job:
        raise KeyError(job_id)
    if job["status"] in ("pending", "running", "undo_pending", "undoing"):
        raise ValueError("Pause or cancel the job (or wait for its undo to finish) before deleting it")
    c = db.conn()
    c.execute("BEGIN")
    try:
        items = c.execute("DELETE FROM job_items WHERE job_id = ?", (job_id,)).rowcount
        c.execute("DELETE FROM queue_missing WHERE job_id = ?", (job_id,))
        c.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    db.queue_changed(major=True)
    return {"deleted": job_id, "items": items}


# An image waiting in a newer writing job's queue is that job's to re-check (with your latest rules).
_NEWER_WAITING = """EXISTS (SELECT 1 FROM job_items o JOIN jobs oj ON oj.id = o.job_id
    WHERE o.image_id = job_items.image_id AND o.job_id > job_items.job_id AND o.status = 'queued'
    AND o.reviewed IS NULL AND oj.mode != 'dry_run' AND oj.status != 'undone')"""


def _start_recheck(job: dict, newest_only: bool = False) -> int:
    """Queue a re-check of the job's waiting images; returns how many it covers. A paused
    re-check carries on where it stopped."""
    if job["recheck"]:
        _update(job["id"], status="pending")
        return job["recheck"]["total"]
    total = job["waiting"]
    if newest_only:
        total -= db.conn().execute(
            f"""SELECT COUNT(*) FROM job_items WHERE job_id = ? AND status = 'queued' AND reviewed IS NULL
                AND {_NEWER_WAITING}""", (job["id"],)).fetchone()[0]
    _update(job["id"], status="pending", recheck_json=json.dumps({
        "started": time.time(), "return": job["status"], "total": total, "newest_only": newest_only,
        "counts": {"applied": 0, "queued": 0, "skipped": 0, "failed": 0, "gone": 0}}))
    return total


def recheck_all(include_dry_runs: bool = False) -> dict:
    """Re-check every job with images waiting for review: writing jobs that haven't been undone
    (and dry runs if asked). An image waiting in several writing jobs is re-checked once, by the
    newest. Jobs that are running, or busy with something else, are left out and listed."""
    started, skipped, images = [], [], 0
    ids = [r[0] for r in db.conn().execute(
        "SELECT DISTINCT job_id FROM job_items WHERE status = 'queued' AND reviewed IS NULL ORDER BY job_id")]
    for job in map(job_row, ids):
        if not job["waiting"] or job["status"] == "undone" or (job["mode"] == "dry_run" and not include_dry_runs):
            continue
        st = job["status"]
        if job["recheck"] and st in ("pending", "running"):
            skipped.append({"id": job["id"], "reason": "is already being re-checked"})
        elif st in ("running", "pending"):
            skipped.append({"id": job["id"], "reason": "is running: pause it to include its queue"})
        elif st == "undo_pending" or st == "undoing":
            skipped.append({"id": job["id"], "reason": "is being undone"})
        elif job["retry_failed"]:
            skipped.append({"id": job["id"], "reason": "is retrying its failed images"})
        elif st not in RECHECKABLE:
            skipped.append({"id": job["id"], "reason": f"is {st}"})
        else:
            n = _start_recheck(job, newest_only=job["mode"] != "dry_run")
            if n:
                started.append(job["id"])
                images += n
            else:  # every waiting image is also waiting in a newer job: nothing for this one to do
                _update(job["id"], status=st, recheck_json=None)
    if started:
        runner.wake()
    return {"started": sorted(started), "images": images, "skipped": skipped}


def _update(job_id: int, **cols) -> None:
    cols["updated"] = time.time()
    db.conn().execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?", (*cols.values(), job_id))


# ---- runner ------------------------------------------------------------------------
class _Page:
    """One listed page whose downloads are already running in the pool."""

    def __init__(self, images: list[dict], fps: dict, preds: dict, futures: dict, listed_at: float):
        self.images, self.fps, self.preds, self.futures, self.listed_at = images, fps, preds, futures, listed_at


def _reason_kind(reason: str) -> str:
    return reason.split(":", 1)[0] if ":" in reason else "Few confident tags"


def _recount_queue(ctx: "_Ctx") -> None:
    """Why queued / most common missing, over the images still waiting (each counted once)."""
    c = db.conn()
    waiting = "i.job_id = ? AND i.status = 'queued' AND i.reviewed IS NULL"
    reasons: Counter = Counter()
    kinds: dict[str, set] = {}
    for image_id, reason in c.execute(
            f"SELECT i.image_id, r.value FROM job_items i, json_each(i.reasons) r WHERE {waiting}", (ctx.job_id,)):
        kinds.setdefault(image_id, set()).add(_reason_kind(reason))
    for ks in kinds.values():
        reasons.update(ks)
    missing = Counter({f"{kind}:{name}": n for kind, name, n in c.execute(
        f"""SELECT m.kind, m.name, COUNT(DISTINCT i.image_id)
            FROM {db.QUEUE_ITEMS} JOIN queue_missing m ON m.job_id = i.job_id AND m.image_id = i.image_id
            WHERE {waiting} GROUP BY 1, 2""", (ctx.job_id,))})
    ctx.reasons, ctx.missing = reasons, missing


class WritePaused(Exception):
    """Stash keeps refusing writes: pause the job instead of failing every image."""


MAX_WRITE_ERRORS = 10  # consecutive write failures before the job pauses
WRITE_WORKERS = 8      # Stash takes ~190 ms per image update but handles them in parallel (~30/s with 8)


class _Ctx:
    """State of the job being run, shared by the scoring loop and the writer thread."""

    def __init__(self, row, rules: Rules, s: Settings, client: StashClient, retry: bool):
        self.row, self.rules, self.s, self.client, self.retry = row, rules, s, client, retry
        # Re-checking the review queue: {"started", "return" (status afterwards), "total", "counts"}.
        self.recheck: dict | None = json.loads(row["recheck_json"]) if row["recheck_json"] else None
        self.job_id = row["id"]
        self.dry = row["mode"] == "dry_run"
        stats = json.loads(row["stats_json"] or "{}")
        self.stats = stats
        self.top = Counter(stats.get("top", {}))
        self.reasons = Counter(stats.get("reasons", {}))
        self.missing = Counter(stats.get("missing", {}))
        self.created = stats.get("created") or {"tags": {}, "performers": {}}
        self.counts = {k: row[k] for k in ("processed", "applied", "queued", "skipped", "failed")}
        self.cursor = row["cursor_last_id"]
        self.run_seconds = row["run_seconds"]
        self.marker_id: str | None = None
        self.write_errors = 0
        self.stop: str | None = None
        self.lock = threading.Lock()
        self.write_pool = ThreadPoolExecutor(WRITE_WORKERS, thread_name_prefix="batch-stash-write")

    def stats_json(self) -> str:
        self.stats.update(top=dict(self.top.most_common(40)), reasons=dict(self.reasons),
                          missing=dict(self.missing.most_common(60)), created=self.created)
        return json.dumps(self.stats)


class Runner:
    """Single background thread; processes one job at a time, oldest first.

    Pages are listed one ahead: while page N is scored and matched, page N+1 is already
    downloading (the download pool is the bottleneck), and page N-1 is being written to
    Stash by a separate writer thread."""

    def __init__(self):
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._request: str | None = None
        self._job_id: int | None = None
        self._log_job_id: int | None = None  # job the log belongs to (kept after it ends)
        self._log: deque[str] = deque(maxlen=60)
        self._window: deque[tuple[float, int]] = deque(maxlen=30)  # (time, processed) for the live rate
        self._phase = ""
        self._thread: threading.Thread | None = None

    def start(self):
        # Jobs interrupted by a server stop come back paused; an interrupted undo restarts.
        db.conn().execute("UPDATE jobs SET status = 'paused' WHERE status = 'running'")
        db.conn().execute("UPDATE jobs SET status = 'undo_pending' WHERE status = 'undoing'")
        self._thread = threading.Thread(target=self._loop, name="batch-runner", daemon=True)
        self._thread.start()

    def wake(self):
        self._wake.set()

    def request(self, what: str):
        with self._lock:
            self._request = what
        self._wake.set()

    def live(self, job_id: int) -> dict | None:
        with self._lock:
            if job_id not in (self._job_id, self._log_job_id):
                return None
            out = {"log": list(self._log)}
            if job_id != self._job_id:
                return out
            window = list(self._window)
            out["phase"] = self._phase
        if len(window) >= 2 and window[-1][0] > window[0][0]:
            out["rate"] = (window[-1][1] - window[0][1]) / (window[-1][0] - window[0][0])
        return out

    def _say(self, msg: str):
        with self._lock:
            self._log.appendleft(time.strftime("%H:%M:%S ") + msg)

    def _set_phase(self, phase: str):
        with self._lock:
            self._phase = phase

    def _begin(self, job_id: int, processed: int):
        with self._lock:
            self._job_id = self._log_job_id = job_id
            self._request = None
            self._log.clear()
            self._window.clear()
            self._window.append((time.time(), processed))

    def _loop(self):
        while True:
            if storage.busy():  # (the database is being compacted: wait for it)
                self._wake.wait(5)
                self._wake.clear()
                continue
            row = db.conn().execute(
                "SELECT id, kind, status FROM jobs WHERE status IN ('pending', 'undo_pending') ORDER BY id LIMIT 1").fetchone()
            if row is None:
                self._wake.wait(5)
                self._wake.clear()
                continue
            try:
                if row["kind"] == gallerytags.KIND:  # copying image tags to galleries
                    (gallerytags.undo if row["status"] == "undo_pending" else gallerytags.run)(self, row["id"])
                elif row["kind"] in ownertags.KINDS:  # ...to studios or performers
                    (ownertags.undo if row["status"] == "undo_pending" else ownertags.run)(self, row["id"], row["kind"])
                elif row["kind"] == autorate.KIND:  # rating galleries, performers and studios
                    (autorate.undo if row["status"] == "undo_pending" else autorate.run)(self, row["id"])
                elif row["status"] == "undo_pending":
                    self._undo(row["id"])
                else:
                    self._run(row["id"])
            except Exception as e:  # noqa: BLE001 - record and move on to the next job
                _update(row["id"], status="failed", error=f"{type(e).__name__}: {e}")
                self._say(f"Job failed: {type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._job_id = None
                    self._request = None
                    self._phase = ""

    # ---- running a job ---------------------------------------------------------
    def _run(self, job_id: int):
        row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        frozen = json.loads(row["rules_json"])
        rules = Rules.from_dict(frozen["rules"])
        # Naming/creation settings are frozen with the job; the connection comes from current settings.
        known = {f.name for f in fields(Settings)}
        now = get_settings()
        live = {"stash_url": now.stash_url, "stash_api_key": now.stash_api_key}
        if row["recheck_json"]:
            # A re-check finishes the job with its own rules and naming, but what you've hidden
            # or changed on the Tag accuracy page since must count.
            live.update(blacklist=now.blacklist, tag_rules=now.tag_rules)
        s = Settings(**{**asdict(now), **{k: v for k, v in frozen["settings"].items() if k in known}, **live})
        filt = json.loads(row["filter_json"])
        client = StashClient(s)
        ctx = _Ctx(row, rules, s, client, retry=bool(row["retry_failed"]))
        self._begin(job_id, ctx.counts["processed"])
        _update(job_id, status="running", error=None)
        what = ("Re-checking the review queue" if ctx.recheck else
                "Retrying failed images" if ctx.retry else "Started")
        self._say(f"{what}: job #{job_id} ({row['mode'].replace('_', ' ')}, model {row['model']})")

        if not ctx.recheck and not ctx.retry:
            # Counted again now, not when the job was made: jobs queued before it (or your own
            # changes) may have taken images out of its filter, or added some, meanwhile.
            self._set_phase("counting images")
            try:
                exclude = _marker_id(client, s) if filt["mode"] == "unmarked" else None
                left = client.count_images_after(ctx.cursor, filt["mode"], filt["q"], exclude, filt.get("upto"),
                                                 gallery=filt.get("gallery"))
                _update(job_id, total_estimate=ctx.counts["processed"] + left)
            except StashError:
                pass  # (the count from when it was made stands)

        self._set_phase("loading model")
        tagger = taggers.get_tagger(row["model"])
        self._say(f"Model on {tagger.device}")
        pool = ThreadPoolExecutor(DOWNLOAD_WORKERS, thread_name_prefix="batch-dl")
        writer = ThreadPoolExecutor(1, thread_name_prefix="batch-write")
        pending_write = None
        pages: deque[_Page] = deque()
        listed_cursor, listed_count, exhausted = ctx.cursor, ctx.counts["processed"], False
        retry_ids: list[str] = []
        recheck_after = 0  # last image id listed for the re-check
        if ctx.retry:
            retry_ids = [r["image_id"] for r in db.conn().execute(
                "SELECT image_id FROM job_items WHERE job_id = ? AND status = 'failed' ORDER BY CAST(image_id AS INTEGER)",
                (job_id,))]

        def list_next() -> None:
            nonlocal listed_cursor, listed_count, exhausted, recheck_after
            if exhausted:
                return
            if ctx.recheck:
                # Images still waiting that this re-check hasn't done yet (processed_at is reset when an
                # image is re-checked, so after a restart it carries on where it stopped).
                newer = f"AND NOT {_NEWER_WAITING}" if ctx.recheck.get("newest_only") else ""
                ids = [r[0] for r in db.conn().execute(
                    f"""SELECT image_id FROM job_items WHERE job_id = ? AND status = 'queued' AND reviewed IS NULL
                        AND processed_at < ? AND CAST(image_id AS INTEGER) > ? {newer}
                        ORDER BY CAST(image_id AS INTEGER) LIMIT ?""",
                    (job_id, ctx.recheck["started"], recheck_after, PAGE_SIZE))]
                if not ids:
                    exhausted = True
                    return
                recheck_after = int(ids[-1])
                try:
                    images = client.get_images(ids)
                except StashError as e:
                    raise WritePaused(f"Couldn't read images from Stash: {e}. Resume to carry on with the re-check.")
                found = {img["id"] for img in images}
                gone = [{"image_id": i, "status": "skipped", "gone": True, "error": "No longer in Stash"}
                        for i in ids if i not in found]
                if gone:
                    self._commit(ctx, gone, None)
                if images:
                    pages.append(self._submit(images, row["model"], client, tagger, pool))
                else:
                    list_next()
                return
            if ctx.retry:
                chunk, retry_ids[:] = retry_ids[:PAGE_SIZE], retry_ids[PAGE_SIZE:]
                if not chunk:
                    exhausted = True
                    return
                images, gone = [], []
                for image_id in chunk:
                    try:
                        images.append(client.get_image(image_id))
                    except StashError as e:
                        gone.append({"image_id": image_id, "status": "failed", "error": str(e)})
                if gone:
                    self._commit(ctx, gone, None)
                if images:
                    pages.append(self._submit(images, row["model"], client, tagger, pool))
                else:
                    list_next()
                return
            limit = PAGE_SIZE if not row["max_images"] else min(PAGE_SIZE, row["max_images"] - listed_count)
            if limit <= 0:
                exhausted = True
                return
            exclude = _marker_id(client, s) if filt["mode"] == "unmarked" else None
            images = client.find_images_after(listed_cursor, limit, filt["mode"], filt["q"], exclude, gallery=filt.get("gallery"))
            if filt.get("upto") is not None:  # (a range of ids: keeping new images tagged)
                within = [img for img in images if int(img["id"]) <= filt["upto"]]
                if len(within) < len(images):
                    exhausted = True  # past the range: this page is the last
                images = within
            if not images:
                exhausted = True
                return
            listed_cursor = int(images[-1]["id"])
            listed_count += len(images)
            pages.append(self._submit(images, row["model"], client, tagger, pool))

        try:
            self._set_phase("listing")
            list_next()
            while pages:
                with self._lock:
                    req = self._request
                if req:
                    if pending_write:
                        pending_write.result()
                    if ctx.recheck:
                        # Paused: Resume carries on with the re-check. Cancelled: the job goes back as it was.
                        if req == "pause":
                            self._end_recheck(ctx, "paused", finished=False, keep=True)
                        else:
                            self._end_recheck(ctx, ctx.recheck["return"], finished=False)
                        return
                    _update(job_id, status="paused" if req == "pause" else "cancelled",
                            **({"retry_failed": 0} if ctx.retry and req == "cancel" else {}))
                    self._say("Paused" if req == "pause" else "Cancelled")
                    return
                page = pages.popleft()
                list_next()  # start the next page's downloads before working on this one
                results, timing = self._finish(page, row, rules, s, client, tagger)
                if pending_write:
                    pending_write.result()  # one page in flight at most; re-raises write problems
                pending_write = writer.submit(self._write_and_commit, ctx, page, results, timing)
            if pending_write:
                pending_write.result()
            if ctx.recheck:
                self._end_recheck(ctx, ctx.recheck["return"], finished=True)
            elif ctx.retry:
                finished = ctx.stats.get("finished")
                _update(job_id, status="done" if finished else "paused", retry_failed=0)
                self._say(f"Retry finished; {ctx.counts['failed']} still failed")
            else:
                ctx.stats["finished"] = True
                _update(job_id, status="done", stats_json=ctx.stats_json())
                self._say(f"Finished: {ctx.counts['processed']} images")
        except WritePaused as e:
            if pending_write:
                try:
                    pending_write.result()
                except WritePaused:
                    pass
            if ctx.recheck:
                self._end_recheck(ctx, "paused", finished=False, keep=True)
            _update(job_id, status="paused", error=str(e))
            self._say(f"Paused: {e}")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            writer.shutdown(wait=True)
            ctx.write_pool.shutdown(wait=True)
            client.close()

    def _submit(self, images, model, client, tagger, pool) -> _Page:
        fps = {img["id"]: fingerprint(img) for img in images}
        preds = db.get_predictions(model, fps)  # saved predictions: no download needed

        def load(img):
            return taggers.preprocess_bytes(tagger, media.fetch_still(client, img))

        futures = {pool.submit(load, img): img["id"] for img in images if img["id"] not in preds}
        return _Page(images, fps, preds, futures, time.time())

    def _finish(self, page: _Page, row, rules, s, client, tagger) -> tuple[list[dict], str]:
        t0 = time.time()
        self._set_phase(f"downloading ({len(page.futures)} new, {len(page.preds)} saved)")
        errors: dict[str, str] = {}
        fresh: list[tuple[str, str, list[dict]]] = []
        batch_ids, batch_arrays = [], []
        infer_time = 0.0

        def flush():
            nonlocal infer_time
            t = time.time()
            for image_id, p in zip(batch_ids, taggers.predict_arrays(tagger, batch_arrays)):
                page.preds[image_id] = p
                fresh.append((image_id, page.fps[image_id], p))
            infer_time += time.time() - t
            batch_ids.clear()
            batch_arrays.clear()

        for fut in as_completed(page.futures):
            image_id = page.futures[fut]
            try:
                batch_arrays.append(fut.result())
                batch_ids.append(image_id)
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the job
                errors[image_id] = f"{type(e).__name__}: {e}"
                continue
            if len(batch_arrays) >= min(BATCH_SIZE, taggers.MODELS[row["model"]].batch if row["model"] in taggers.MODELS else BATCH_SIZE):
                flush()
        if batch_arrays:
            flush()
        if fresh:
            db.put_predictions(row["model"], fresh)
        t_wait = time.time() - t0 - infer_time

        self._set_phase("matching")
        t1 = time.time()
        results = []
        for img in page.images:
            image_id = img["id"]
            if image_id in errors:
                results.append({"image_id": image_id, "status": "failed", "error": errors[image_id]})
                continue
            # Series can only matter at or above the character threshold: skip Danbooru lookups below it.
            items = match_predictions(page.preds[image_id], image_summary(img), s, client,
                                      series_min=s.character_threshold)
            feedback.annotate(items, row["model"], s, with_history=False)
            plan = decide(items, rules, s)
            results.append({"image_id": image_id, "status": status_for(plan, row["mode"]),
                            "reasons": plan["reasons"], "plan": plan, "items": items})
        # Performers below auto-apply that most of the image's gallery has (counting what this page
        # is adding too): decided again with the gallery's support.
        waiting = [r["image_id"] for r in results if "items" in r
                   and any(gallery_candidate(it, rules, s) for it in r["items"])]
        if waiting:
            planned = {r["image_id"]: {p["id"] for p in r["plan"]["performers"]} for r in results if "plan" in r}
            try:
                support = gallery_support(client, waiting, planned)
            except StashError:
                support = {}  # (Stash couldn't say: decided without it)
            for r in results:
                if support.get(r["image_id"]):
                    plan = decide(r["items"], rules, s, support[r["image_id"]])
                    r.update(status=status_for(plan, row["mode"]), reasons=plan["reasons"], plan=plan)
        for r in results:
            r.pop("items", None)
        timing = (f"download wait {t_wait:.1f}s, inference {infer_time:.1f}s, "
                  f"matching {time.time() - t1:.1f}s")
        return results, timing

    # ---- writing to Stash --------------------------------------------------------
    def _resolve_tag(self, ctx: _Ctx, name: str, series: bool = False, booru: str | None = None) -> str:
        client, s = ctx.client, ctx.s
        tag = client.lookup_tag(name)
        if tag is None and booru is not None:  # another name of the same tag (Danbooru renames)?
            tag = find_tag(client, booru or danbooru.booru_source(name, s.tag_prefix), name, "general", s,
                           ask_danbooru=True)
        if tag is None:
            parents = None
            if series and s.series_parent_tag:
                parent = client.lookup_tag(s.series_parent_tag)
                if parent is None:
                    parent = client.create_tag(s.series_parent_tag)
                    ctx.created["tags"][parent["id"]] = parent["name"]
                parents = [parent["id"]]
            desc = None
            key = booru or danbooru.booru_source(name, s.tag_prefix)
            if booru is not None and s.danbooru_tag_descriptions:
                desc = danbooru.tag_description(key)
            if booru is not None:
                parents = taggroups.with_group_parents(client, key, parents, s)
            tag = client.create_tag(name, parents, desc)
            ctx.created["tags"][tag["id"]] = tag["name"]
            self._say(f"Created tag {tag['name']}")
        return tag["id"]

    def _resolve_performer(self, ctx: _Ctx, np_: dict) -> str:
        perf = ctx.client.lookup_performer(np_["name"], np_.get("disambiguation", ""), np_.get("alias", ""))
        if perf is None:
            perf = ctx.client.create_performer(np_["name"], np_.get("disambiguation", ""), [np_.get("alias", "")])
            label = f'{perf["name"]} ({perf["disambiguation"]})' if perf.get("disambiguation") else perf["name"]
            ctx.created["performers"][perf["id"]] = label
            self._say(f"Created performer {label}")
        return perf["id"]

    def _apply(self, ctx: _Ctx, page: _Page, results: list[dict]) -> str | None:
        """Add each auto-applied image's planned tags/performers (plus the marker tag) in Stash,
        recording exactly what was newly added so the job can be undone. Skipped images only
        get the marker tag (they were checked; there was nothing confident to add). Queued
        images are left untouched. Returns an error message if the job should pause."""
        images = {img["id"]: img for img in page.images}
        # 1. Work out each image's additions; tags/performers are looked up or created one at a time.
        todo = []
        for r in results:
            if r["status"] not in ("applied", "skipped") or r.get("gone"):
                continue
            plan, img = r["plan"], images[r["image_id"]]
            if r["status"] == "skipped":
                plan = {**plan, "tags": [], "new_tags": [], "performers": [], "new_performers": []}
            try:
                if ctx.s.marker_tag and not ctx.rules.no_marker and ctx.marker_id is None:
                    ctx.marker_id = self._resolve_tag(ctx, ctx.s.marker_tag)
                tag_ids = [t["id"] for t in plan["tags"]]
                tag_ids += [self._resolve_tag(ctx, t["name"], t.get("series", False), t.get("booru", ""))
                            for t in plan["new_tags"]]
                if ctx.marker_id:
                    tag_ids.append(ctx.marker_id)
                perf_ids = [x["id"] for x in plan["performers"]]
                perf_ids += [self._resolve_performer(ctx, x) for x in plan["new_performers"]]
            except StashError as e:
                r.update(status="failed", error=f"Creating a tag/performer in Stash failed: {e}")
                continue
            had_tags = {t["id"] for t in img.get("tags") or []}
            had_perfs = {x["id"] for x in img.get("performers") or []}
            new_tags = [t for t in dict.fromkeys(tag_ids) if t not in had_tags]
            new_perfs = [x for x in dict.fromkeys(perf_ids) if x not in had_perfs]
            todo.append((r, new_tags, new_perfs))

        # 2. Update the images in parallel.
        def write(job):
            r, new_tags, new_perfs = job
            if ctx.stop:
                r.update(status="failed", error="Not written: the job paused after repeated Stash errors")
                return
            try:
                if new_tags or new_perfs:
                    ctx.client.bulk_update_images([r["image_id"]], new_tags, [], new_perfs, [], None, fields="id")
            except StashError as e:
                r.update(status="failed", error=f"Writing to Stash failed: {e}")
                with ctx.lock:
                    ctx.write_errors += 1
                    if ctx.write_errors >= MAX_WRITE_ERRORS and not ctx.stop:
                        # The rest of the page is marked failed (Retry failed redoes it) and the job pauses.
                        ctx.stop = (f"Paused after {ctx.write_errors} failed writes to Stash in a row (last error: {e}). "
                                    "Once Stash is working again, use Retry failed, then Resume.")
                return
            r["added_tag_ids"], r["added_performer_ids"] = new_tags, new_perfs
            with ctx.lock:
                ctx.write_errors = 0

        list(ctx.write_pool.map(write, todo))
        stop, ctx.stop = ctx.stop, None
        return stop

    def _write_and_commit(self, ctx: _Ctx, page: _Page, results: list[dict], timing: str) -> None:
        stop = None
        if not ctx.dry:
            self._set_phase("writing to Stash")
            t = time.time()
            stop = self._apply(ctx, page, results)
            timing += f", writing {time.time() - t:.1f}s"
        self._commit(ctx, results, page, timing)  # always record what was written, for undo
        if stop:
            raise WritePaused(stop)

    def _commit(self, ctx: _Ctx, results: list[dict], page: _Page | None, timing: str = "") -> None:
        """Record a page's results and the job's progress in one transaction."""
        c = db.conn()
        prev = {}
        if ctx.retry or ctx.recheck:
            rows = c.execute(
                f"SELECT image_id, status, reviewed FROM job_items WHERE job_id = ? AND image_id IN ({','.join('?' * len(results))})",
                (ctx.job_id, *[r["image_id"] for r in results])).fetchall()
            prev = {r["image_id"]: r["status"] for r in rows}
            if ctx.recheck:
                # Saved in the tagger while this page was being re-checked: that review stands.
                done = {r["image_id"] for r in rows if r["reviewed"] is not None}
                results = [r for r in results if r["image_id"] not in done]
        c.execute("BEGIN")
        try:
            c.executemany(
                """INSERT OR REPLACE INTO job_items (job_id, image_id, status, reasons, plan, added_tag_ids,
                   added_performer_ids, error, processed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(ctx.job_id, r["image_id"], r["status"], json.dumps(r.get("reasons", [])),
                  db.dump_plan(r.get("plan")),
                  json.dumps(r["added_tag_ids"]) if r.get("added_tag_ids") else None,
                  json.dumps(r["added_performer_ids"]) if r.get("added_performer_ids") else None,
                  r.get("error"), time.time()) for r in results])
            db.save_queue_missing(c, ctx.job_id, results)
            for r in results:
                if r["image_id"] in prev:  # retrying: replace the old "failed" outcome
                    ctx.counts[prev[r["image_id"]]] -= 1
                else:
                    ctx.counts["processed"] += 1
                ctx.counts[r["status"]] += 1
                plan = r.get("plan") or {}
                if r["status"] == "applied":
                    for t in plan.get("tags", []) + plan.get("new_tags", []):
                        ctx.top[t["name"]] += 1
                    n = sum(1 for p in plan.get("performers", []) if p.get("gallery"))
                    if n:  # performers accepted because most of their gallery has them
                        ctx.stats["gallery_performers"] = ctx.stats.get("gallery_performers", 0) + n
                if ctx.recheck:
                    ctx.recheck["counts"]["gone" if r.get("gone") else r["status"]] += 1
                    continue  # the queue's reasons are recounted when the re-check ends
                if r["status"] == "queued":
                    ctx.reasons.update({_reason_kind(x) for x in r["reasons"]})
                    ctx.missing.update(f'{m["kind"]}:{m["name"]}' for m in plan.get("missing", []))
            if not ctx.dry and not ctx.rules.characters_only:
                # Images this job wrote no longer wait in older jobs' review queues. (Not a
                # characters-only job's: it never looked at their other tags. Re-checking the older
                # job sees the performers it added.)
                written = [r["image_id"] for r in results if r["status"] in ("applied", "skipped")]
                for i in range(0, len(written), 500):
                    chunk = written[i:i + 500]
                    c.execute(
                        f"""UPDATE job_items SET reviewed = ? WHERE status = 'queued' AND reviewed IS NULL
                            AND job_id != ? AND image_id IN ({','.join('?' * len(chunk))})""",
                        (time.time(), ctx.job_id, *chunk))
            if page is not None and not ctx.retry and not ctx.recheck:
                ctx.cursor = int(page.images[-1]["id"])
            now = time.time()
            with self._lock:
                last = self._window[-1][0] if self._window else now
            ctx.run_seconds += now - last
            c.execute(
                """UPDATE jobs SET cursor_last_id = ?, processed = ?, applied = ?, queued = ?, skipped = ?,
                   failed = ?, run_seconds = ?, stats_json = ?, updated = ?,
                   recheck_json = COALESCE(?, recheck_json) WHERE id = ?""",
                (ctx.cursor, ctx.counts["processed"], ctx.counts["applied"], ctx.counts["queued"],
                 ctx.counts["skipped"], ctx.counts["failed"], ctx.run_seconds, ctx.stats_json(), now,
                 json.dumps(ctx.recheck) if ctx.recheck else None, ctx.job_id))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        db.queue_changed()
        with self._lock:
            self._window.append((time.time(), ctx.counts["processed"]))
        if page is None:
            return
        if danbooru.rate_limited_for() > 0 and ctx.s.suggest_series:
            self._say(f"Danbooru rate limit: series lookups paused for {danbooru.rate_limited_for():.0f}s "
                      "(images in the meantime get no series suggestions)")
        tally = Counter(r["status"] for r in results)
        label = "re-checked" if ctx.recheck else "retried" if ctx.retry else "to #" + page.images[-1]["id"]
        self._say(f"{len(results)} images {label}: "
                  + ", ".join(f"{tally[k]} {k}" for k in ("applied", "queued", "skipped", "failed") if tally[k])
                  + (f" · {timing}" if timing else ""))

    # ---- re-check ----------------------------------------------------------------
    def _end_recheck(self, ctx: _Ctx, status: str, finished: bool, keep: bool = False) -> None:
        """Recount why the remaining images wait, record the outcome and give the job its status
        back. keep: the re-check was paused, and Resume carries on with it."""
        _recount_queue(ctx)
        counts = ctx.recheck["counts"]
        summary = {**counts, "at": time.time(), "finished": finished}
        ctx.stats["last_recheck"] = summary
        _update(ctx.job_id, status=status, stats_json=ctx.stats_json(),
                recheck_json=json.dumps(ctx.recheck) if keep else None)
        word = "Re-check finished" if finished else "Re-check paused" if keep else "Re-check cancelled"
        self._say(f"{word}: {counts['applied']} {'would be ' if ctx.dry else ''}applied, "
                  f"{counts['skipped']} with nothing to add, {counts['queued']} still waiting, "
                  f"{counts['gone']} no longer in Stash, {counts['failed']} failed")

    # ---- undo --------------------------------------------------------------------
    def _undo(self, job_id: int):
        """Remove exactly what the job added (grouped into bulk updates), then optionally delete
        tags/performers the job created if nothing uses them any more."""
        row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        stats = json.loads(row["stats_json"] or "{}")
        self._begin(job_id, 0)
        _update(job_id, status="undoing", error=None)
        self._say(f"Undoing job #{job_id}")
        client = StashClient(get_settings())
        try:
            rows = db.conn().execute(
                """SELECT image_id, added_tag_ids, added_performer_ids FROM job_items
                   WHERE job_id = ? AND (added_tag_ids IS NOT NULL OR added_performer_ids IS NOT NULL)
                   AND status != 'undone'""", (job_id,)).fetchall()
            groups: dict[tuple, list[str]] = {}
            for r in rows:
                key = (tuple(json.loads(r["added_tag_ids"] or "[]")), tuple(json.loads(r["added_performer_ids"] or "[]")))
                groups.setdefault(key, []).append(r["image_id"])
            done = 0
            done_lock = threading.Lock()
            # Stash spends ~190 ms per image whether or not images are batched, so small chunks
            # spread over several threads finish much sooner than big ones.
            chunks = [(tag_ids, perf_ids, image_ids[i:i + 10])
                      for (tag_ids, perf_ids), image_ids in groups.items() for i in range(0, len(image_ids), 10)]

            def remove(job):
                nonlocal done
                tag_ids, perf_ids, chunk = job
                try:
                    client.bulk_update_images(chunk, [], list(tag_ids), [], list(perf_ids), None, fields="id")
                except StashError as e:
                    if "not found" not in str(e).lower():
                        raise
                    for image_id in chunk:  # an image was deleted from Stash: do the rest one by one
                        try:
                            client.bulk_update_images([image_id], [], list(tag_ids), [], list(perf_ids), None,
                                                      fields="id")
                        except StashError:
                            pass
                db.conn().executemany("UPDATE job_items SET status = 'undone' WHERE job_id = ? AND image_id = ?",
                                      [(job_id, x) for x in chunk])
                with done_lock:
                    done += len(chunk)
                    self._set_phase(f"removing tags ({done}/{len(rows)} images)")

            with ThreadPoolExecutor(WRITE_WORKERS, thread_name_prefix="batch-undo") as pool:
                list(pool.map(remove, chunks))  # re-raises the first failure
            self._say(f"Removed this job's tags/performers from {done} images")
            deleted = {"tags": [], "performers": []}
            if stats.get("undo_delete_created"):
                created = stats.get("created") or {}
                self._set_phase("deleting unused created tags/performers")
                for tag_id, name in (created.get("tags") or {}).items():
                    if client.tag_in_use(tag_id) is False:
                        client.destroy_tag(tag_id)
                        deleted["tags"].append(name)
                for perf_id, name in (created.get("performers") or {}).items():
                    if client.performer_in_use(perf_id) is False:
                        client.destroy_performer(perf_id)
                        deleted["performers"].append(name)
                kept = sum(len(v) for v in created.values()) - len(deleted["tags"]) - len(deleted["performers"])
                self._say(f"Deleted {len(deleted['tags'])} tags and {len(deleted['performers'])} performers"
                          + (f"; kept {kept} that are still in use" if kept else ""))
            stats["undo"] = {"images": done, "deleted": deleted, "at": time.time()}
            _update(job_id, status="undone", stats_json=json.dumps(stats))
            db.queue_changed(major=True)
        except Exception as e:
            _update(job_id, status=stats.get("undo_return_status", "done"), error=f"Undo failed: {type(e).__name__}: {e}")
            self._say(f"Undo failed: {e}")
        finally:
            client.close()


runner = Runner()
