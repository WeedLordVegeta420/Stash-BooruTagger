"""Model tags -> Stash names, and matching predictions against Stash (app/matching.py)."""
import pytest

from app.config import Settings
from app.matching import (character_name, display_name, fingerprint, image_summary, is_clip,
                          match_predictions)
from conftest import SERIES, make_image, pred


# ---- naming ------------------------------------------------------------------------
@pytest.mark.parametrize("tag,category,opts,expected", [
    ("long_hair", "general", {}, "long hair"),
    ("long_hair", "general", {"underscores_to_spaces": False}, "long_hair"),
    ("long_hair", "general", {"title_case": True}, "Long Hair"),
    ("frozen_(disney)", "general", {"title_case": True}, "Frozen (Disney)"),
    ("nier:automata", "general", {"title_case": True}, "Nier:Automata"),
    ("1girl", "general", {"title_case": True}, "1girl"),
    ("long_hair", "general", {"tag_prefix": "booru:"}, "booru:long hair"),
    ("^_^", "general", {"title_case": True}, "^_^"),     # kaomoji keep their underscores
    ("x_x", "general", {}, "x_x"),
    ("o_o", "general", {}, "o_o"),
    ("a_b", "general", {}, "a_b"),                       # 3 characters or fewer: kept as is
    ("general", "rating", {}, "rating:general"),
    ("rating:explicit", "rating", {}, "rating:explicit"),
])
def test_display_name(tag, category, opts, expected):
    assert display_name(tag, category, Settings(**opts)) == expected


@pytest.mark.parametrize("tag,expected", [
    ("rem_(re:zero)", ("Rem", "re:zero")),
    ("hatsune_miku", ("Hatsune Miku", "")),
    ("saber_(fate)", ("Saber", "fate")),
    ("artoria_pendragon_(lancer)_(fate)", ("Artoria Pendragon (Lancer)", "fate")),
    ("korra", ("Korra", "")),
])
def test_character_name(tag, expected):
    assert character_name(tag) == expected


def test_fingerprint_prefers_md5_then_oshash_then_file_stats():
    img = make_image(1, md5="abc")
    assert fingerprint({"visual_files": [img["file"]]}) == "md5:abc"
    img["file"]["fingerprints"] = [{"type": "phash", "value": "p"}, {"type": "oshash", "value": "o"}]
    assert fingerprint({"visual_files": [img["file"]]}) == "oshash:o"
    img["file"]["fingerprints"] = []
    assert fingerprint({"visual_files": [img["file"]]}) == "/lib/1.png|1000|2026-01-01"


def test_fingerprint_of_rendered_image(stash):
    stash.add_image(7, md5="ff")
    assert fingerprint(stash.get_image("7")) == "md5:ff"


def test_image_summary_and_clips(stash):
    p = stash.add_performer("Rem", "re:zero")
    stash.add_image(1, performers=[p])
    stash.add_image(2, clip=True)
    one = image_summary(stash.get_image("1"))
    assert one["title"] == "1.png"
    assert one["performers"] == [{"id": p, "name": "Rem (re:zero)"}]
    assert not one["is_clip"]
    assert is_clip(stash.get_image("2"))


# ---- match_predictions ----------------------------------------------------------------
def summary(stash, image_id):
    return image_summary(stash.get_image(str(image_id)))


def test_tags_matched_by_name_and_alias(stash):
    long_hair = stash.add_tag("Long Hair")
    smile = stash.add_tag("Smiling", aliases=["smile"])
    stash.add_image(1, tags=[smile])
    items = match_predictions([pred("long_hair", 0.9), pred("smile", 0.8), pred("cat_ears", 0.7)],
                              summary(stash, 1), Settings(), stash)
    by_name = {it["name"]: it for it in items}
    assert by_name["long_hair"]["match_id"] == long_hair and by_name["long_hair"]["display"] == "Long Hair"
    assert by_name["smile"]["match_id"] == smile and by_name["smile"]["on_image"]
    assert by_name["cat_ears"]["match_id"] is None and by_name["cat_ears"]["display"] == "cat ears"
    assert all(it["threshold"] == 0.35 for it in items)


def test_blacklist_matches_underscore_and_space_forms(stash):
    stash.add_image(1)
    s = Settings(blacklist=["simple background", "WHITE_BACKGROUND"])
    items = match_predictions([pred("simple_background", 0.9), pred("white_background", 0.9), pred("solo", 0.9)],
                              summary(stash, 1), s, stash)
    assert [it["name"] for it in items] == ["solo"]


def test_two_model_tags_matching_one_stash_tag_are_shown_once(stash):
    stash.add_tag("Cat Ears", aliases=["nekomimi"])
    stash.add_image(1)
    items = match_predictions([pred("cat_ears", 0.9), pred("nekomimi", 0.5)], summary(stash, 1), Settings(), stash)
    assert [(it["name"], it["score"]) for it in items] == [("cat_ears", 0.9)]


def test_ratings_and_characters_follow_settings(stash):
    stash.add_image(1)
    preds = [pred("general", 0.9, "rating"), pred("rem_(re:zero)", 0.9, "character")]
    assert match_predictions(preds, summary(stash, 1), Settings(include_ratings=False, include_characters=False),
                             stash) == []
    items = match_predictions(preds, summary(stash, 1), Settings(include_ratings=True, suggest_series=False), stash)
    assert {it["display"] for it in items} == {"rating:general", "Rem (re:zero)"}


def test_characters_become_performers(stash):
    rem = stash.add_performer("Rem", "Re:Zero")
    stash.add_image(1, performers=[rem])
    stash.add_image(2)
    s = Settings(suggest_series=False)
    items = match_predictions([pred("rem_(re:zero)", 0.9, "character"), pred("emilia_(re:zero)", 0.6, "character")],
                              summary(stash, 1), s, stash)
    rem_item, emilia = items
    assert rem_item["kind"] == "performer" and rem_item["match_id"] == rem and rem_item["on_image"]
    assert rem_item["display"] == "Rem (Re:Zero)" and rem_item["threshold"] == 0.85
    assert emilia["match_id"] is None
    assert (emilia["new_name"], emilia["new_disambiguation"], emilia["display"]) == ("Emilia", "re:zero", "Emilia (re:zero)")


def test_series_suggested_for_characters(stash):
    korra_series = stash.add_tag("Legend of Korra")
    stash.add_image(1)
    SERIES["korra"] = [{"name": "the_legend_of_korra", "frequency": 0.99}]
    SERIES["asami_sato"] = [{"name": "the_legend_of_korra", "frequency": 0.98},
                            {"name": "avatar_legends", "frequency": 0.7}]
    # The model returns predictions most confident first.
    items = match_predictions([pred("asami_sato", 0.95, "character"), pred("smile", 0.92),
                               pred("korra", 0.9, "character")],
                              summary(stash, 1), Settings(blacklist=["avatar legends"]), stash)
    series = [it for it in items if it.get("category") == "copyright"]
    assert len(series) == 1  # one entry per series, avatar_legends hidden
    s = series[0]
    assert s["match_id"] == korra_series and s["display"] == "Legend of Korra"
    assert s["score"] == 0.95 and sorted(s["via"]) == ["asami_sato", "korra"]
    assert s["threshold"] == 0.85
    assert [it["score"] for it in items] == sorted((it["score"] for it in items), reverse=True)


def test_series_not_looked_up_below_series_min(stash):
    stash.add_image(1)
    SERIES["korra"] = [{"name": "the_legend_of_korra", "frequency": 0.99}]
    items = match_predictions([pred("korra", 0.5, "character")], summary(stash, 1), Settings(), stash,
                              series_min=0.85)
    assert not [it for it in items if it.get("category") == "copyright"]


def test_new_series_name_uses_the_shortest_candidate(stash):
    stash.add_image(1)
    SERIES["saber"] = [{"name": "fate_(series)", "frequency": 0.9}]
    items = match_predictions([pred("saber", 0.9, "character")], summary(stash, 1), Settings(title_case=True), stash)
    series = [it for it in items if it.get("category") == "copyright"][0]
    assert series["match_id"] is None and series["display"] == "Fate"
    assert series["name"] == "fate_(series)"


def test_series_the_model_suggested_directly_is_not_duplicated(stash):
    fate = stash.add_tag("fate (series)")
    stash.add_image(1)
    SERIES["saber"] = [{"name": "fate_(series)", "frequency": 0.9}]
    items = match_predictions([pred("saber", 0.9, "character"), pred("fate_(series)", 0.4)],
                              summary(stash, 1), Settings(), stash)
    assert [it["match_id"] for it in items].count(fate) == 1


def test_a_series_found_through_a_character_matches_the_tag_under_another_danbooru_name(stash, monkeypatch):
    from app import danbooru
    konosuba = stash.add_tag("Konosuba")
    stash.add_image(1)
    SERIES["darkness_(konosuba)"] = [{"name": "kono_subarashii_sekai_ni_shukufuku_wo!", "frequency": 0.99}]
    monkeypatch.setattr(danbooru, "same_tag_names",
                        lambda name: ["konosuba"] if name == "kono_subarashii_sekai_ni_shukufuku_wo!" else [])
    # On its own (a WD model) and alongside the model's own series tag (PixAI, Camie): one Konosuba.
    for extra in ([], [pred("kono_subarashii_sekai_ni_shukufuku_wo!", 0.99)]):
        items = match_predictions([pred("darkness_(konosuba)", 0.95, "character"), *extra],
                                  summary(stash, 1), Settings(title_case=True), stash)
        tags = [it for it in items if it["kind"] == "tag"]
        assert [it["match_id"] for it in tags] == [konosuba], tags
