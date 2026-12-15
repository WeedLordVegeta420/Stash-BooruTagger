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
from dataclasses import asdict, dataclass, fields

from . import danbooru, db, media, taggers
from .config import Settings, get_settings
from .matching import fingerprint, image_summary, match_predictions
from .stash import StashClient

MODES = ("dry_run", "auto_review", "auto_only")
ENABLED_MODES = ("dry_run",)  # writing modes arrive with auto-apply
FILTER_MODES = ("untagged", "unorganized", "unmarked", "all")
PAGE_SIZE = 200
DOWNLOAD_WORKERS = 16  # ~50-90 img/s from Stash when reading in id order
BATCH_SIZE = 8         # fastest GPU batch for WD ViT on an RTX 3080


@dataclass
class Rules:
    auto_threshold: float = 0.85             # existing general tags at/above this are applied
    auto_character_threshold: float = 0.95   # existing performers (and their series) at/above this
    auto_create_threshold: float | None = None  # create new tags/performers at/above this (None = never)
    review_min_confident: int = 3            # queue if fewer confident tags than this (0 = off)
    # Queue when a confident tag (one that would be auto-applied if it existed) or a likely
    # performer (>= the character threshold) would have to be created.
    review_new: bool = True
    review_uncertain_characters: bool = True  # queue when a character is likely but below auto

    @classmethod
    def from_dict(cls, data: dict) -> "Rules":
        r = cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            v = data[f.name]
            if f.name == "auto_create_threshold":
                v = None if v in (None, "") else float(v)
            elif isinstance(getattr(r, f.name), bool):
                v = bool(v)
            elif isinstance(getattr(r, f.name), int):
                v = int(v)
            else:
                v = float(v)
            setattr(r, f.name, v)
        return r


# ---- rules -----------------------------------------------------------------------
def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def decide(items: list[dict], rules: Rules, s: Settings) -> dict:
    """What the rules do with one image's matched suggestions (see matching.match_predictions)."""
    plan = {"tags": [], "new_tags": [], "performers": [], "new_performers": [], "reasons": [], "missing": []}
    confident = 0
    create = rules.auto_create_threshold
    for it in items:
        score, name = it["score"], it["display"]
        if it["kind"] == "performer":
            need, review_at = rules.auto_character_threshold, s.character_threshold
        elif it["category"] == "copyright":  # series follow their character
            need, review_at = rules.auto_character_threshold, s.character_threshold
        else:
            need, review_at = rules.auto_threshold, s.threshold
        if it["on_image"]:
            confident += score >= need
            continue
        if it["kind"] == "performer":
            if it["match_id"]:
                if score >= need:
                    plan["performers"].append({"id": it["match_id"], "name": name, "score": score})
                elif score >= review_at and rules.review_uncertain_characters:
                    plan["reasons"].append(f"Uncertain character: {name} ({_pct(score)})")
            elif s.create_missing_performers:
                if create is not None and score >= max(create, need):
                    plan["new_performers"].append({"name": it["new_name"], "disambiguation": it["new_disambiguation"],
                                                   "alias": it["name"], "display": name, "score": score})
                elif score >= review_at and rules.review_new:
                    plan["reasons"].append(f"New performer: {name} ({_pct(score)})")
                    plan["missing"].append({"kind": "performer", "name": name})
        else:
            series = it["category"] == "copyright"
            if it["match_id"]:
                if score >= need:
                    plan["tags"].append({"id": it["match_id"], "name": name, "score": score})
            elif s.create_missing_tags:
                if create is not None and score >= max(create, need):
                    plan["new_tags"].append({"name": name, "series": series, "score": score})
                elif score >= need and rules.review_new:
                    plan["reasons"].append(f"New {'series ' if series else ''}tag: {name} ({_pct(score)})")
                    plan["missing"].append({"kind": "series" if series else "tag", "name": name})
    added = sum(len(plan[k]) for k in ("tags", "new_tags", "performers", "new_performers"))
    confident += added
    if rules.review_min_confident and confident < rules.review_min_confident:
        plan["reasons"].append(f"Only {confident} confident tag{'s' if confident != 1 else ''}")
    plan["added"] = added
    return plan


def status_for(plan: dict, mode: str) -> str:
    if plan["reasons"] and mode != "auto_only":
        return "queued"
    return "applied" if plan["added"] else "skipped"


# ---- jobs ------------------------------------------------------------------------
def _settings_snapshot() -> dict:
    data = asdict(get_settings())
    data.pop("stash_api_key", None)
    return data


def create_job(mode: str, filter_mode: str, query: str, model: str, rules: dict, max_images: int | None) -> int:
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
        total = client.find_images(1, 1, filter_mode, query, "id", "ASC", exclude)["count"]
    finally:
        client.close()
    now = time.time()
    frozen = {"rules": asdict(Rules.from_dict(rules)), "settings": _settings_snapshot()}
    cur = db.conn().execute(
        """INSERT INTO jobs (created, updated, status, mode, model, filter_json, rules_json, max_images, total_estimate)
           VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?)""",
        (now, now, mode, model, json.dumps({"mode": filter_mode, "q": query}), json.dumps(frozen),
         max_images or None, total),
    )
    runner.wake()
    return cur.lastrowid


def _marker_id(client: StashClient, s: Settings) -> str | None:
    tag = client.lookup_tag(s.marker_tag) if s.marker_tag else None
    return tag["id"] if tag else None


def job_row(job_id: int) -> dict | None:
    row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job_dict(row) if row else None


def list_jobs() -> list[dict]:
    return [_job_dict(r) for r in db.conn().execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 100")]


def _job_dict(row) -> dict:
    d = dict(row)
    d["filter"] = json.loads(d.pop("filter_json"))
    frozen = json.loads(d.pop("rules_json"))
    d["rules"] = frozen["rules"]
    d["stats"] = json.loads(d.pop("stats_json") or "{}")
    limits = [x for x in (d["max_images"], d["total_estimate"]) if x is not None]
    target = d["target"] = min(limits) if limits else None
    d["rate"] = d["processed"] / d["run_seconds"] if d["run_seconds"] > 0 else None
    live = runner.live(d["id"])
    if live:
        d.update(live)
    if d.get("rate") and target:
        d["eta_seconds"] = max(0, target - d["processed"]) / d["rate"]
    return d


def job_items(job_id: int, status: str | None, limit: int, offset: int) -> dict:
    where, args = "job_id = ?", [job_id]
    if status:
        where += " AND status = ?"
        args.append(status)
    rows = db.conn().execute(
        f"SELECT image_id, status, reasons, plan, error, processed_at FROM job_items WHERE {where} "
        f"ORDER BY processed_at DESC, CAST(image_id AS INTEGER) DESC LIMIT ? OFFSET ?",
        (*args, limit, offset),
    ).fetchall()
    return {"items": [{
        "image_id": r["image_id"], "status": r["status"], "error": r["error"],
        "reasons": json.loads(r["reasons"] or "[]"), "plan": json.loads(r["plan"] or "{}"),
    } for r in rows]}


def set_status(job_id: int, action: str) -> dict:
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
        else:
            _update(job_id, status="cancelled")
    else:
        raise ValueError(f"Can't {action} a {st} job")
    return job_row(job_id)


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


class Runner:
    """Single background thread; processes one job at a time, oldest first.

    Pages are listed one ahead: while page N is scored, matched and saved, page N+1 is
    already downloading, so the download pool (the bottleneck) never sits idle."""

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
        # Jobs that were running when the server stopped come back paused.
        db.conn().execute("UPDATE jobs SET status = 'paused' WHERE status = 'running'")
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

    def _loop(self):
        while True:
            row = db.conn().execute(
                "SELECT id FROM jobs WHERE status = 'pending' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                self._wake.wait(5)
                self._wake.clear()
                continue
            try:
                self._run(row["id"])
            except Exception as e:  # noqa: BLE001 - record and move on to the next job
                _update(row["id"], status="failed", error=f"{type(e).__name__}: {e}")
                self._say(f"Job failed: {type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._job_id = None
                    self._request = None
                    self._phase = ""

    def _run(self, job_id: int):
        row = db.conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        frozen = json.loads(row["rules_json"])
        rules = Rules.from_dict(frozen["rules"])
        # Naming/creation settings are frozen with the job; the connection comes from current settings.
        known = {f.name for f in fields(Settings)}
        s = Settings(**{**asdict(get_settings()),
                        **{k: v for k, v in frozen["settings"].items() if k in known},
                        "stash_url": get_settings().stash_url, "stash_api_key": get_settings().stash_api_key})
        filt = json.loads(row["filter_json"])
        stats = json.loads(row["stats_json"] or "{}")
        top = Counter(stats.get("top", {}))
        reasons = Counter(stats.get("reasons", {}))
        missing = Counter(stats.get("missing", {}))
        counts = {k: row[k] for k in ("processed", "applied", "queued", "skipped", "failed")}
        cursor, run_seconds = row["cursor_last_id"], row["run_seconds"]
        with self._lock:
            self._job_id = self._log_job_id = job_id
            self._request = None
            self._log.clear()
            self._window.clear()
            self._window.append((time.time(), counts["processed"]))
        _update(job_id, status="running", error=None)
        self._say(f"Started job #{job_id} ({row['mode'].replace('_', ' ')}, model {row['model']})")

        client = StashClient(s)
        self._set_phase("loading model")
        tagger = taggers.get_tagger(row["model"])
        self._say(f"Model on {tagger.device}")
        pool = ThreadPoolExecutor(DOWNLOAD_WORKERS, thread_name_prefix="batch-dl")
        listed_cursor, listed_count, exhausted = cursor, counts["processed"], False
        pages: deque[_Page] = deque()

        def list_next() -> None:
            nonlocal listed_cursor, listed_count, exhausted
            limit = PAGE_SIZE if not row["max_images"] else min(PAGE_SIZE, row["max_images"] - listed_count)
            if exhausted or limit <= 0:
                exhausted = True
                return
            exclude = _marker_id(client, s) if filt["mode"] == "unmarked" else None
            images = client.find_images_after(listed_cursor, limit, filt["mode"], filt["q"], exclude)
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
                    _update(job_id, status="paused" if req == "pause" else "cancelled")
                    self._say("Paused" if req == "pause" else "Cancelled")
                    return
                page = pages.popleft()
                list_next()  # start the next page's downloads before working on this one
                results, timing = self._finish(page, row, rules, s, client, tagger)
                c = db.conn()
                c.execute("BEGIN")
                try:
                    c.executemany(
                        """INSERT OR REPLACE INTO job_items (job_id, image_id, status, reasons, plan, error, processed_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        [(job_id, r["image_id"], r["status"], json.dumps(r.get("reasons", [])),
                          json.dumps(r["plan"]) if r.get("plan") else None, r.get("error"), time.time())
                         for r in results])
                    for r in results:
                        counts["processed"] += 1
                        counts[r["status"]] += 1
                        plan = r.get("plan") or {}
                        for t in plan.get("tags", []) + plan.get("new_tags", []):
                            top[t["name"]] += 1
                        if r["status"] == "queued":
                            reasons.update({_reason_kind(x) for x in r["reasons"]})
                            missing.update(f'{m["kind"]}:{m["name"]}' for m in plan.get("missing", []))
                    cursor = int(page.images[-1]["id"])
                    now = time.time()
                    with self._lock:
                        last = self._window[-1][0] if self._window else now
                    run_seconds += now - last
                    c.execute(
                        """UPDATE jobs SET cursor_last_id = ?, processed = ?, applied = ?, queued = ?, skipped = ?,
                           failed = ?, run_seconds = ?, stats_json = ?, updated = ? WHERE id = ?""",
                        (cursor, counts["processed"], counts["applied"], counts["queued"], counts["skipped"],
                         counts["failed"], run_seconds,
                         json.dumps({"top": dict(top.most_common(40)), "reasons": dict(reasons),
                                     "missing": dict(missing.most_common(60))}),
                         now, job_id))
                    c.execute("COMMIT")
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
                with self._lock:
                    self._window.append((time.time(), counts["processed"]))
                if danbooru.rate_limited_for() > 0 and s.suggest_series:
                    self._say(f"Danbooru rate limit: series lookups paused for {danbooru.rate_limited_for():.0f}s "
                              "(images in the meantime get no series suggestions)")
                tally = Counter(r["status"] for r in results)
                self._say(f"{len(results)} images to #{cursor}: "
                          + ", ".join(f"{tally[k]} {k}" for k in ("applied", "queued", "skipped", "failed") if tally[k])
                          + f" · {timing}")
            _update(job_id, status="done")
            self._say(f"Finished: {counts['processed']} images")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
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
            if len(batch_arrays) >= BATCH_SIZE:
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
            plan = decide(items, rules, s)
            results.append({"image_id": image_id, "status": status_for(plan, row["mode"]),
                            "reasons": plan["reasons"], "plan": plan})
        timing = (f"download wait {t_wait:.1f}s, inference {infer_time:.1f}s, "
                  f"matching {time.time() - t1:.1f}s")
        return results, timing


runner = Runner()
