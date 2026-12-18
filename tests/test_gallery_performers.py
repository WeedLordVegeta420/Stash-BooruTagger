"""Accepting a performer below auto-apply when most of the image's gallery has it (batch.py: the
gallery_performers rule), in jobs and when re-checking a review queue."""
import json

import pytest

from app import batch, db
from conftest import SERIES, pred

M = "wd-vit-tagger-v3"
LOOSE = {"review_min_confident": 0}  # (auto-apply performers at 0.95, the character threshold 0.85)
REM = "rem_(re:zero)"


def run(rules=None, mode="auto_review") -> int:
    job_id = batch.create_job(mode, "all", "", M, {**LOOSE, **(rules or {})}, None)
    batch.runner._run(job_id)
    return job_id


def recheck(job_id) -> dict:
    batch.set_status(job_id, "recheck")
    batch.runner._run(job_id)
    return batch.job_row(job_id)


def items(job_id) -> dict[str, dict]:
    return {it["image_id"]: it for it in batch.job_items(job_id, None, 1000, 0)["items"]}


@pytest.fixture
def library(stash, model, settings):
    """Gallery 7: images 1-3 have Rem in Stash, 4 gets her in the job (0.97), 5 is a straggler (0.9),
    9 is a weak guess (0.5). Gallery 8: image 6 (0.9), whose other pages have no performers."""
    settings(suggest_series=False)
    rem = stash.add_performer("Rem", "Re:Zero")
    for i in (1, 2, 3):
        stash.add_image(i, performers=[rem], galleries=[7])
        model.preds[str(i)] = [pred(REM, 0.99, "character")]
    for i, score in ((4, 0.97), (5, 0.9), (9, 0.5)):
        stash.add_image(i, galleries=[7])
        model.preds[str(i)] = [pred(REM, score, "character")]
    stash.add_image(6, galleries=[8])
    model.preds["6"] = [pred(REM, 0.9, "character")]
    for i in (10, 11, 12):
        stash.add_image(i, galleries=[8])
        model.preds[str(i)] = []
    return rem


def test_a_straggler_gets_the_performer_most_of_its_gallery_has(library, stash):
    job = run()
    res = items(job)
    # Image 5: 4 of its gallery's 5 other pages have Rem (image 4 from this very job): 80%
    assert res["5"]["status"] == "applied" and stash.performer_names(5) == {"Rem"}
    assert res["5"]["plan"]["performers"] == [{"id": library, "name": "Rem (Re:Zero)", "score": 0.9, "gallery": 0.8}]
    # Image 6's gallery has no Rem: waiting for review as before; image 9 scored too low
    assert res["6"]["status"] == "queued" and res["6"]["reasons"] == ["Uncertain character: Rem (Re:Zero) (90%)"]
    assert stash.performer_names(9) == set()
    assert batch.job_row(job)["stats"]["gallery_performers"] == 1


def test_off_or_a_higher_threshold_leaves_the_straggler_for_review(library, stash):
    for rules in ({"gallery_performers": False}, {"gallery_performer_threshold": 0.92}):
        job = run(rules)
        assert items(job)["5"]["status"] == "queued", rules
        assert stash.performer_names(5) == set()


def test_the_new_rule_is_on_by_default_and_blank_means_the_character_threshold(library, settings):
    rules = batch.Rules.defaults()
    assert rules.gallery_performers is True and rules.gallery_performer_threshold is None
    settings(batch_gallery_performers=False, batch_gallery_performer_threshold="0.7")
    rules = batch.Rules.defaults()
    assert rules.gallery_performers is False and rules.gallery_performer_threshold == 0.7
    assert batch.Rules.from_dict({"gallery_performer_threshold": ""}).gallery_performer_threshold is None


def test_its_series_comes_along(library, stash, settings):
    settings(suggest_series=True)
    series = stash.add_tag("re:zero")
    SERIES[REM] = [{"name": "re:zero", "frequency": 0.99}]
    run()
    assert stash.performer_names(5) == {"Rem"} and series in stash.images["5"]["tag_ids"]
    assert series not in stash.images["6"]["tag_ids"]  # (left for review with its character)


def test_a_dry_run_shows_it_and_writes_nothing(library, stash):
    job = run(mode="dry_run")
    assert items(job)["5"]["plan"]["performers"][0]["gallery"] == 0.8
    assert stash.performer_names(5) == stash.performer_names(4) == set()


def test_a_small_gallery_doesnt_count(stash, model, settings):
    settings(suggest_series=False)
    rem = stash.add_performer("Rem", "Re:Zero")
    stash.add_image(1, performers=[rem], galleries=[7])
    stash.add_image(2, performers=[rem], galleries=[7])
    stash.add_image(3, galleries=[7])
    model.preds.update({"1": [], "2": [], "3": [pred(REM, 0.9, "character")]})
    job = run()
    assert items(job)["3"]["status"] == "queued"  # 2 other pages: too few to go by


def test_rechecking_accepts_stragglers_once_the_gallery_has_them(library, stash, model):
    for i in (1, 2, 3):  # (Rem isn't on them yet, and the model doesn't see her there)
        stash.images[str(i)]["performer_ids"] = []
        model.preds[str(i)] = []
    job = run()
    assert items(job)["5"]["status"] == "queued"  # 1 of 5 other pages: image 4
    for i in (1, 2, 3):  # added by hand, or by another job
        stash.images[str(i)]["performer_ids"] = [library]
    done = recheck(job)
    assert items(job)["5"]["status"] == "applied" and stash.performer_names(5) == {"Rem"}
    assert done["stats"]["last_recheck"]["applied"] == 1


def test_a_job_from_before_the_rule_gets_it_when_rechecked(library, stash):
    job = run({"gallery_performers": False})
    assert items(job)["5"]["status"] == "queued"
    # A job saved before the rule existed has no such rule: it's on when re-checked
    c = db.conn()
    frozen = json.loads(c.execute("SELECT rules_json FROM jobs WHERE id = ?", (job,)).fetchone()[0])
    for k in ("gallery_performers", "gallery_performer_threshold"):
        frozen["rules"].pop(k)
    c.execute("UPDATE jobs SET rules_json = ? WHERE id = ?", (json.dumps(frozen), job))
    recheck(job)
    assert items(job)["5"]["status"] == "applied"
