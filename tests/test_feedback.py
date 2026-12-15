"""Learning from reviews (app/feedback.py): recording decisions and the per-tag recommendations."""
import pytest

from app import config, feedback

M = "wd-vit-tagger-v3"


def record(tag, *decisions, kind="tag", start=0):
    """record("smile", ("accepted", 0.9), ("rejected", 0.4), ...) — one image per decision."""
    feedback.record(M, [{"kind": kind, "tag": tag, "image_id": start + i, "score": sc, "decision": d}
                        for i, (d, sc) in enumerate(decisions)])


def rec(tag, kind="tag"):
    entry = next(e for e in feedback.analyse(M) if e["key"] == f"{kind}:{tag}")
    return entry["recommendation"], entry


# ---- recording -----------------------------------------------------------------------
def test_record_skips_invalid_entries_and_lowercases():
    n = feedback.record(M, [
        {"kind": "tag", "tag": "Smile", "image_id": 1, "score": 0.9, "decision": "accepted"},
        {"kind": "tag", "tag": "x", "image_id": 1, "score": 0.9, "decision": "maybe"},
        {"kind": "studio", "tag": "x", "image_id": 1, "score": 0.9, "decision": "accepted"},
        {"kind": "tag", "tag": "", "image_id": 1, "score": 0.9, "decision": "accepted"},
        {"kind": "tag", "tag": "hand_made", "image_id": 1, "score": None, "decision": "missed"},
    ])
    assert n == 2
    assert feedback.history(M, [("tag", "SMILE")]) == {"tag:smile": {"kept": 1, "dropped": 0}}


def test_latest_decision_per_image_wins():
    record("smile", ("accepted", 0.9))
    record("smile", ("rejected", 0.9))
    assert feedback.history(M, [("tag", "smile")]) == {"tag:smile": {"kept": 0, "dropped": 1}}


def test_history_counts_kept_and_dropped():
    record("smile", ("accepted", 0.9), ("added_low", 0.2), ("rejected", 0.5), ("removed", 0.95), ("missed", None))
    assert feedback.history(M, [("tag", "smile"), ("tag", "other")]) == {"tag:smile": {"kept": 2, "dropped": 2}}
    assert feedback.history(M, []) == {}


# ---- recommendations ---------------------------------------------------------------------
def test_no_recommendation_below_the_minimum_decisions():
    record("smile", *[("rejected", 0.5)] * 9)
    assert rec("smile")[0] is None


def test_never_suggest_when_mostly_dropped():
    record("smile", *[("rejected", 0.5)] * 8, ("accepted", 0.9), ("accepted", 0.9))
    r, entry = rec("smile")
    assert r["rec"] == "never" and entry["kept_rate"] == 0.2


def test_hidden_tags_get_no_never_recommendation():
    config.save_settings({"blacklist": ["smile"]})
    record("smile", *[("rejected", 0.5)] * 10)
    r, entry = rec("smile")
    assert entry["hidden"] and (r is None or r["rec"] != "never")


def test_raise_threshold_to_just_under_the_first_kept_score():
    record("smile", *[("rejected", s) for s in (0.4, 0.45, 0.5, 0.55)],
           *[("accepted", s) for s in (0.7, 0.75, 0.8, 0.85, 0.9, 0.95)])
    r, entry = rec("smile")
    assert r["rec"] == "threshold" and 0.69 <= r["value"] < 0.7
    assert "kept 6 of 6" in r["text"]
    assert entry["kept_range"][0] == 0.7 and entry["dropped_range"][2] == 0.55


def test_no_raise_when_it_would_not_cut_two_rejections():
    record("smile", ("rejected", 0.4), *[("accepted", s) for s in (0.5, 0.6, 0.7, 0.8, 0.9, 0.9, 0.9, 0.9, 0.9)])
    assert rec("smile")[0] is None


CONFIDENT_BUT_DROPPED = [*[("accepted", s) for s in (0.86, 0.88, 0.9, 0.92, 0.94, 0.96, 0.98)],
                         *[("removed", s) for s in (0.87, 0.93, 0.97)]]  # no threshold separates them


def test_dont_auto_apply_when_dropped_even_when_confident():
    record("smile", *CONFIDENT_BUT_DROPPED)
    r, _ = rec("smile")
    assert r["rec"] == "no_auto"


def test_no_auto_not_recommended_again_once_set():
    feedback.set_rule(M, "tag:smile", no_auto=True)
    record("smile", *CONFIDENT_BUT_DROPPED)
    assert rec("smile")[0] is None


def test_no_raise_between_equal_scores():
    record("smile", *[("accepted", 0.9)] * 7, *[("removed", 0.9)] * 3)
    r, _ = rec("smile")
    assert r is None or r["rec"] != "threshold"


def test_lower_threshold_when_often_ticked_below_it():
    record("smile", *[("added_low", s) for s in (0.22, 0.25, 0.28, 0.3, 0.32)], *[("accepted", 0.6)] * 5)
    r, _ = rec("smile")
    assert r["rec"] == "lower" and r["value"] == 0.2


def test_performer_thresholds_start_from_the_character_threshold():
    # Kept at 0.5-0.8 counts as "below the threshold" for a performer (0.85), not for a tag (0.35).
    decisions = [("added_low", s) for s in (0.5, 0.6, 0.7, 0.75, 0.8)] + [("accepted", 0.9)] * 5
    record("rem", *decisions, kind="performer")
    assert rec("rem", "performer")[0]["rec"] == "lower"


def test_dismissed_recommendation_is_hidden():
    record("smile", *[("rejected", 0.5)] * 10)
    feedback.dismiss(M, "tag:smile", "never")
    assert rec("smile")[0] is None


def test_blind_spot_and_sorting():
    record("hat", *[("missed", None)] * 3)
    record("smile", *[("rejected", 0.5)] * 10)
    entries = feedback.analyse(M)
    assert entries[0]["key"] == "tag:smile"  # entries with a recommendation first
    hat = next(e for e in entries if e["key"] == "tag:hat")
    assert "3 times" in hat["blind_spot"]


def test_models_with_feedback():
    record("smile", ("accepted", 0.9), ("accepted", 0.9))
    assert feedback.models_with_feedback() == [{"model": M, "decisions": 2, "images": 2}]


# ---- rules -----------------------------------------------------------------------------
def test_set_rule_rounds_clamps_and_clears():
    assert feedback.set_rule(M, "tag:smile", threshold=1.7) == {"threshold": 1.0}
    assert feedback.set_rule(M, "tag:smile", threshold=0.6666) == {"threshold": 0.67}
    assert feedback.set_rule(M, "tag:smile", no_auto=True) == {"threshold": 0.67, "no_auto": True}
    assert feedback.set_rule(M, "tag:smile", threshold=None) == {"no_auto": True}
    assert config.get_settings().tag_rules == {M: {"tag:smile": {"no_auto": True}}}
    feedback.set_rule(M, "tag:smile", no_auto=False)
    assert config.get_settings().tag_rules == {}


def test_annotate_attaches_rules_and_history():
    feedback.set_rule(M, "series:re:zero", threshold=0.9)
    feedback.set_rule(M, "tag:smile", no_auto=True)
    record("smile", ("accepted", 0.9))
    items = [{"name": "Smile", "kind": "tag", "category": "general"},
             {"name": "re:zero", "kind": "tag", "category": "copyright"},
             {"name": "rem", "kind": "performer", "category": "character"}]
    feedback.annotate(items, M, config.get_settings())
    smile, series, rem = items
    assert smile["no_auto"] and smile["own_threshold"] is None and smile["history"] == {"kept": 1, "dropped": 0}
    assert series["own_threshold"] == 0.9 and not series["no_auto"]
    assert rem["own_threshold"] is None and "history" not in rem


def test_rules_are_per_model():
    feedback.set_rule("other-model", "tag:smile", threshold=0.9)
    items = [{"name": "smile", "kind": "tag", "category": "general"}]
    feedback.annotate(items, M, config.get_settings(), with_history=False)
    assert items[0]["own_threshold"] is None


@pytest.mark.parametrize("existing", [[], ["Smile"], ["smile"]])
def test_never_suggest_adds_once(existing):
    config.save_settings({"blacklist": existing})
    added = feedback.never_suggest("smile")
    assert added == (not existing)
    assert len(config.get_settings().blacklist) == 1
