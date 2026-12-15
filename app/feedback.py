"""Learning from reviews: what you keep or reject in the tagger, per model and tag, turned
into per-tag thresholds and recommendations (never applied without a click).

Decisions (one per image per suggestion, the latest save wins):
  accepted   suggestion ticked by default and kept
  added_low  suggestion below its threshold that you ticked
  rejected   suggestion ticked by default that you unticked
  removed    tag/performer already on the image (e.g. auto-applied by a job) that you removed
  missed     tag you added by hand that the model didn't suggest above its threshold
"""
from __future__ import annotations

import time
from collections import defaultdict
from statistics import median

from . import db
from .config import Settings, get_settings, save_settings

KINDS = ("tag", "performer", "series")
DECISIONS = ("accepted", "added_low", "rejected", "removed", "missed")
KEPT = ("accepted", "added_low")
DROPPED = ("rejected", "removed")

MIN_DECISIONS = 10        # recommendations need at least this many kept + dropped decisions
NEVER_RATE = 0.8          # dropped at least this often -> Never suggest
TARGET_KEPT = 0.9         # a raised threshold should keep this share of what it lets through
AUTO_THRESHOLD = 0.85     # batch default; dropping tags this confident questions auto-apply
NO_AUTO_MIN = 3
NO_AUTO_RATE = 0.3
LOWER_MIN = 5             # ticked below the threshold this often -> lower it
MISSED_MIN = 3


def key(kind: str, tag: str) -> str:
    return f"{kind}:{tag.lower()}"


def item_kind(item: dict) -> str:
    """Feedback kind of a matched suggestion (see matching.match_predictions)."""
    if item["kind"] == "performer":
        return "performer"
    return "series" if item.get("category") == "copyright" else "tag"


# ---- recording ------------------------------------------------------------------------
def record(model: str, entries: list[dict]) -> int:
    rows = []
    now = time.time()
    for e in entries:
        if e.get("decision") not in DECISIONS or e.get("kind") not in KINDS or not e.get("tag"):
            continue
        score = e.get("score")
        rows.append((model, e["kind"], e["tag"].lower(), str(e["image_id"]),
                     float(score) if score is not None else None, e["decision"], now))
    if rows:
        db.conn().executemany(
            "INSERT OR REPLACE INTO feedback (model, kind, tag, image_id, score, decision, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows)
    return len(rows)


def history(model: str, keys: list[tuple[str, str]]) -> dict[str, dict]:
    """{"kind:tag": {"kept": n, "dropped": n}} for suggestions shown in the tagger."""
    if not keys:
        return {}
    out: dict[str, dict] = {}
    tags = sorted({t.lower() for _, t in keys})
    for i in range(0, len(tags), 500):
        chunk = tags[i:i + 500]
        rows = db.conn().execute(
            f"""SELECT kind, tag, decision, COUNT(*) AS n FROM feedback
                WHERE model = ? AND tag IN ({','.join('?' * len(chunk))}) GROUP BY kind, tag, decision""",
            (model, *chunk)).fetchall()
        for r in rows:
            h = out.setdefault(key(r["kind"], r["tag"]), {"kept": 0, "dropped": 0})
            if r["decision"] in KEPT:
                h["kept"] += r["n"]
            elif r["decision"] in DROPPED:
                h["dropped"] += r["n"]
    return out


# ---- per-tag rules ----------------------------------------------------------------------
def rules_for(s: Settings, model: str) -> dict[str, dict]:
    return (s.tag_rules or {}).get(model) or {}


def annotate(items: list[dict], model: str, s: Settings, with_history: bool = True) -> list[dict]:
    """Attach each suggestion's own threshold / no-auto rule (and your history with it)."""
    rules = rules_for(s, model)
    hist = history(model, [(item_kind(it), it["name"]) for it in items]) if with_history else {}
    for it in items:
        k = key(item_kind(it), it["name"])
        rule = rules.get(k) or {}
        it["own_threshold"] = rule.get("threshold")
        it["no_auto"] = bool(rule.get("no_auto"))
        if k in hist:
            it["history"] = hist[k]
    return items


def set_rule(model: str, k: str, threshold: float | None = ..., no_auto: bool | None = None) -> dict:
    """Change one tag's rule (threshold=... leaves it unchanged; None clears it)."""
    s = get_settings()
    all_rules = {m: dict(r) for m, r in (s.tag_rules or {}).items()}
    rules = all_rules.setdefault(model, {})
    rule = dict(rules.get(k) or {})
    if threshold is not ...:
        if threshold is None:
            rule.pop("threshold", None)
        else:
            rule["threshold"] = round(min(1.0, max(0.0, float(threshold))), 2)
    if no_auto is not None:
        if no_auto:
            rule["no_auto"] = True
        else:
            rule.pop("no_auto", None)
    if rule:
        rules[k] = rule
    else:
        rules.pop(k, None)
    if not rules:
        all_rules.pop(model, None)
    save_settings({"tag_rules": all_rules})
    return rule


def never_suggest(tag: str) -> bool:
    s = get_settings()
    if tag.lower() in (b.strip().lower().replace(" ", "_") for b in s.blacklist):
        return False
    save_settings({"blacklist": list(s.blacklist) + [tag]})
    return True


def dismiss(model: str, k: str, rec: str) -> None:
    db.conn().execute("INSERT OR REPLACE INTO feedback_dismissed (model, key, rec, at) VALUES (?, ?, ?, ?)",
                      (model, k, rec, time.time()))


# ---- analysis ---------------------------------------------------------------------------
def _base_threshold(kind: str, s: Settings) -> float:
    return max(s.threshold, s.character_threshold) if kind in ("performer", "series") else s.threshold


def _raise_to(decided: list[tuple[float, bool]], current: float) -> float | None:
    """Lowest threshold above `current` at which at least TARGET_KEPT of what passes is kept,
    if it cuts out at least two rejections and keeps at least three."""
    scored = sorted((sc, kept) for sc, kept in decided if sc is not None)
    for i, (t, _) in enumerate(scored):
        if t <= current + 0.05 or (i and scored[i - 1][0] == t):
            continue  # a threshold can't split decisions that had the same score
        above = scored[i:]
        kept = sum(k for _, k in above)
        cut = sum(not kp for sc, kp in scored[:i] if sc >= current)  # rejections it would prevent
        if kept >= 3 and kept / len(above) >= TARGET_KEPT and cut >= 2:
            return round(t - 0.005, 2)  # just under the first score it should keep
    return None


def analyse(model: str, s: Settings | None = None) -> list[dict]:
    """Per-tag stats and the recommendation (if any) for one model."""
    s = s or get_settings()
    rules = rules_for(s, model)
    hidden = {b.strip().lower().replace(" ", "_") for b in s.blacklist}
    dismissed = {(r["key"], r["rec"]) for r in db.conn().execute(
        "SELECT key, rec FROM feedback_dismissed WHERE model = ?", (model,))}
    rows = db.conn().execute("SELECT kind, tag, score, decision FROM feedback WHERE model = ?", (model,)).fetchall()
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(key(r["kind"], r["tag"]), {"kind": r["kind"], "tag": r["tag"],
                                                         "counts": defaultdict(int), "decided": []})
        g["counts"][r["decision"]] += 1
        if r["decision"] in KEPT or r["decision"] in DROPPED:
            g["decided"].append((r["score"], r["decision"] in KEPT))
    out = []
    for k, g in groups.items():
        c = g["counts"]
        kept, dropped = c["accepted"] + c["added_low"], c["rejected"] + c["removed"]
        n = kept + dropped
        kept_scores = [sc for sc, kp in g["decided"] if kp and sc is not None]
        drop_scores = [sc for sc, kp in g["decided"] if not kp and sc is not None]
        rule = rules.get(k) or {}
        entry = {
            "key": k, "kind": g["kind"], "tag": g["tag"], "counts": dict(c), "kept": kept, "dropped": dropped,
            "kept_rate": kept / n if n else None,
            "kept_range": [min(kept_scores), median(kept_scores), max(kept_scores)] if kept_scores else None,
            "dropped_range": [min(drop_scores), median(drop_scores), max(drop_scores)] if drop_scores else None,
            "rule": rule, "hidden": g["tag"] in hidden, "recommendation": None,
        }
        current = rule.get("threshold") or _base_threshold(g["kind"], s)
        rec = None
        if not entry["hidden"] and n >= MIN_DECISIONS and dropped / n >= NEVER_RATE:
            rec = {"rec": "never", "text": f"You dropped it {dropped} of {n} times"}
        elif not entry["hidden"] and n >= MIN_DECISIONS and (t := _raise_to(g["decided"], current)):
            above = [kp for sc, kp in g["decided"] if sc is not None and sc >= t]
            rec = {"rec": "threshold", "value": t,
                   "text": f"At ≥ {t:.2f} you kept {sum(above)} of {len(above)}; below it you mostly dropped it"}
        elif not rule.get("no_auto"):
            hi = [(sc, kp) for sc, kp in g["decided"] if sc is not None and sc >= AUTO_THRESHOLD]
            hi_drop = sum(not kp for _, kp in hi)  # rejected or removed despite high confidence
            if hi_drop >= NO_AUTO_MIN and hi_drop / max(1, len(hi)) >= NO_AUTO_RATE:
                rec = {"rec": "no_auto",
                       "text": f"Dropped {hi_drop} of {len(hi)} times even at ≥ {AUTO_THRESHOLD:.2f} confidence"}
        if rec is None and c["added_low"] >= LOWER_MIN:
            low = sorted(sc for sc, kp in g["decided"] if kp and sc is not None and sc < current)
            if low:
                t = max(0.05, int(low[0] * 20) / 20)  # round down to 0.05
                rec = {"rec": "lower", "value": t,
                       "text": f"You ticked it {c['added_low']} times below its threshold (from {low[0]:.2f})"}
        if rec and (k, rec["rec"]) not in dismissed:
            entry["recommendation"] = rec
        if c["missed"] >= MISSED_MIN:
            entry["blind_spot"] = f"Added by hand {c['missed']} times when the model didn't suggest it"
        out.append(entry)
    out.sort(key=lambda e: (e["recommendation"] is None, -(e["kept"] + e["dropped"] + e["counts"].get("missed", 0))))
    return out


def models_with_feedback() -> list[dict]:
    return [dict(r) for r in db.conn().execute(
        "SELECT model, COUNT(*) AS decisions, COUNT(DISTINCT image_id) AS images FROM feedback GROUP BY model")]
