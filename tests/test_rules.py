"""The batch rules (batch.decide): what a job applies, creates or queues for one image."""
import pytest

from app.batch import Rules, decide, status_for
from app.config import Settings

S = Settings()  # threshold 0.35, character_threshold 0.85


def tag(name, score, match_id=None, on_image=False, category="general", **kw):
    return {"name": name, "display": name.replace("_", " "), "kind": "tag", "category": category,
            "score": score, "match_id": match_id, "on_image": on_image, **kw}


def perf(name, score, match_id=None, on_image=False, **kw):
    return {"name": name, "display": name.title(), "kind": "performer", "category": "character",
            "score": score, "match_id": match_id, "on_image": on_image,
            "new_name": name.title(), "new_disambiguation": "", **kw}


def rules(**kw):
    return Rules(**{"review_min_confident": 0, **kw})


# ---- existing tags ---------------------------------------------------------------
def test_existing_tag_applied_at_auto_threshold():
    plan = decide([tag("long_hair", 0.85, "1"), tag("smile", 0.849, "2")], rules(), S)
    assert [t["id"] for t in plan["tags"]] == ["1"]
    assert plan["added"] == 1
    assert plan["reasons"] == []


def test_tag_already_on_image_is_not_added_but_counts_as_confident():
    items = [tag("a", 0.9, "1", on_image=True), tag("b", 0.9, "2"), tag("c", 0.9, "3")]
    plan = decide(items, Rules(review_min_confident=3), S)
    assert [t["id"] for t in plan["tags"]] == ["2", "3"]
    assert plan["added"] == 2
    assert plan["reasons"] == []  # 1 on image + 2 added = 3 confident


def test_too_few_confident_tags_queues():
    plan = decide([tag("a", 0.9, "1"), tag("b", 0.5, "2")], Rules(review_min_confident=3), S)
    assert plan["reasons"] == ["Only 1 confident tag"]
    plan = decide([], Rules(review_min_confident=3), S)
    assert plan["reasons"] == ["Only 0 confident tags"]


def test_min_confident_zero_turns_the_check_off():
    assert decide([], rules(), S)["reasons"] == []


# ---- missing tags ----------------------------------------------------------------
def test_confident_missing_tag_is_queued_with_its_booru_name():
    plan = decide([tag("cat_ears", 0.9)], rules(), S)
    assert plan["new_tags"] == []
    assert plan["reasons"] == ["New tag: cat ears (90%)"]
    assert plan["missing"] == [{"kind": "tag", "name": "cat ears", "booru": "cat_ears"}]


def test_unconfident_missing_tag_is_ignored():
    plan = decide([tag("cat_ears", 0.84)], rules(), S)
    assert plan["reasons"] == [] and plan["missing"] == []


def test_missing_tag_created_at_auto_create_threshold():
    plan = decide([tag("cat_ears", 0.95), tag("dog_ears", 0.9)], rules(auto_create_threshold=0.95), S)
    assert [t["name"] for t in plan["new_tags"]] == ["cat ears"]
    assert plan["new_tags"][0]["booru"] == "cat_ears"
    assert plan["reasons"] == ["New tag: dog ears (90%)"]


def test_auto_create_never_goes_below_the_auto_threshold():
    plan = decide([tag("cat_ears", 0.7)], rules(auto_threshold=0.85, auto_create_threshold=0.5), S)
    assert plan["new_tags"] == []


def test_missing_tags_dropped_when_creation_is_off():
    s = Settings(create_missing_tags=False)
    plan = decide([tag("cat_ears", 0.99)], rules(auto_create_threshold=0.5), s)
    assert plan["new_tags"] == [] and plan["reasons"] == []


def test_review_new_off_does_not_queue_missing_tags():
    plan = decide([tag("cat_ears", 0.9)], rules(review_new=False), S)
    assert plan["reasons"] == [] and plan["missing"] == []


# ---- performers & series ---------------------------------------------------------
def test_existing_performer_needs_character_auto_threshold():
    plan = decide([perf("rem", 0.95, "p1")], rules(), S)
    assert plan["performers"] == [{"id": "p1", "name": "Rem", "score": 0.95}]


def test_uncertain_character_is_queued():
    plan = decide([perf("rem", 0.9, "p1")], rules(), S)
    assert plan["performers"] == []
    assert plan["reasons"] == ["Uncertain character: Rem (90%)"]


def test_uncertain_character_check_can_be_turned_off():
    plan = decide([perf("rem", 0.9, "p1")], rules(review_uncertain_characters=False), S)
    assert plan["reasons"] == []


def test_unlikely_character_is_ignored():
    plan = decide([perf("rem", 0.5, "p1")], rules(), S)
    assert plan["reasons"] == [] and plan["performers"] == []


def test_new_performer_queued_from_the_character_threshold():
    plan = decide([perf("rem", 0.85)], rules(), S)
    assert plan["reasons"] == ["New performer: Rem (85%)"]
    assert plan["missing"] == [{"kind": "performer", "name": "Rem", "booru": "rem"}]


def test_new_performer_created_with_alias():
    plan = decide([perf("rem", 0.97)], rules(auto_create_threshold=0.9), S)
    assert plan["new_performers"] == [{"name": "Rem", "disambiguation": "", "alias": "rem",
                                       "display": "Rem", "score": 0.97}]


def test_new_performers_dropped_when_creation_is_off():
    plan = decide([perf("rem", 0.99)], rules(auto_create_threshold=0.5), Settings(create_missing_performers=False))
    assert plan["new_performers"] == [] and plan["reasons"] == []


def test_series_follow_the_character_thresholds():
    items = [tag("re:zero", 0.96, "s1", category="copyright"), tag("fate", 0.9, "s2", category="copyright")]
    plan = decide(items, rules(), S)
    assert [t["id"] for t in plan["tags"]] == ["s1"]


def test_missing_series_is_labelled_as_series():
    plan = decide([tag("re:zero", 0.96, category="copyright")], rules(), S)
    assert plan["reasons"] == ["New series tag: re:zero (96%)"]
    assert plan["missing"][0]["kind"] == "series"
    plan = decide([tag("re:zero", 0.96, category="copyright")], rules(auto_create_threshold=0.95), S)
    assert plan["new_tags"][0]["series"] is True


# ---- per-tag rules learned from reviews ----------------------------------------------
def test_own_threshold_raises_the_auto_bar():
    plan = decide([tag("smile", 0.9, "1", own_threshold=0.95)], rules(), S)
    assert plan["tags"] == []
    plan = decide([tag("smile", 0.96, "1", own_threshold=0.95)], rules(), S)
    assert len(plan["tags"]) == 1


def test_own_threshold_below_the_job_threshold_does_not_lower_it():
    plan = decide([tag("smile", 0.8, "1", own_threshold=0.5)], rules(), S)
    assert plan["tags"] == []


def test_no_auto_tag_is_never_applied_or_created():
    plan = decide([tag("smile", 0.99, "1", no_auto=True), tag("new", 0.99, no_auto=True)],
                  rules(auto_create_threshold=0.5), S)
    assert plan["tags"] == [] and plan["new_tags"] == []
    assert plan["reasons"] == []  # nor queued as "new tag": it would never be auto-applied anyway


def test_no_auto_tag_on_image_does_not_count_as_confident():
    plan = decide([tag("a", 0.99, "1", on_image=True, no_auto=True)], Rules(review_min_confident=1), S)
    assert plan["reasons"] == ["Only 0 confident tags"]


def test_own_threshold_raises_the_review_bar_for_characters():
    plan = decide([perf("rem", 0.9, "p1", own_threshold=0.92)], rules(), S)
    assert plan["reasons"] == []  # below its own review bar: not even uncertain


# ---- status & rules parsing ------------------------------------------------------
@pytest.mark.parametrize("reasons,added,mode,expected", [
    (["x"], 1, "auto_review", "queued"),
    (["x"], 1, "dry_run", "queued"),
    (["x"], 1, "auto_only", "applied"),
    (["x"], 0, "auto_only", "skipped"),
    ([], 2, "auto_review", "applied"),
    ([], 0, "auto_review", "skipped"),
])
def test_status_for(reasons, added, mode, expected):
    assert status_for({"reasons": reasons, "added": added}, mode) == expected


def test_rules_from_dict_coerces_form_values():
    r = Rules.from_dict({"auto_threshold": "0.9", "auto_create_threshold": "", "review_min_confident": "5",
                         "review_new": 0, "unknown": 1})
    assert r.auto_threshold == 0.9
    assert r.auto_create_threshold is None
    assert r.review_min_confident == 5
    assert r.review_new is False
    assert Rules.from_dict({"auto_create_threshold": "0.97"}).auto_create_threshold == 0.97
    assert Rules.from_dict({}) == Rules()
