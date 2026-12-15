"""StashClient's in-memory tag/performer indexes and bulk updates (against the fake Stash)."""
import pytest

from app.stash import StashError


def test_lookup_tag_by_name_alias_and_underscore_forms(stash):
    t = stash.add_tag("Long Hair", aliases=["long_locks"])
    assert stash.lookup_tag("long hair")["id"] == t
    assert stash.lookup_tag("LONG_HAIR")["id"] == t
    assert stash.lookup_tag("  Long Locks ")["id"] == t
    assert stash.lookup_tag("short hair") is None


def test_real_tag_name_wins_over_another_tags_alias(stash):
    stash.add_tag("Kitty", aliases=["cat"])
    cat = stash.add_tag("Cat")
    assert stash.lookup_tag("cat") == {"id": cat, "name": "Cat"}


def test_created_tag_is_found_without_refetching(stash):
    stash.lookup_tag("anything")  # builds the index
    tag = stash.create_tag("Cat Ears", ["9"], "desc")
    assert stash.lookup_tag("cat_ears")["id"] == tag["id"]
    assert stash.tags[tag["id"]]["parent_ids"] == ["9"]
    assert stash.tags[tag["id"]]["description"] == "desc"


def test_destroyed_tag_leaves_the_index(stash):
    t = stash.add_tag("Smile")
    assert stash.lookup_tag("smile")
    stash.destroy_tag(t)
    assert stash.lookup_tag("smile") is None


def test_add_tag_alias_is_idempotent_and_indexed(stash):
    t = stash.add_tag("Smiling")
    stash.lookup_tag("x")
    stash.add_tag_alias(t, "smile")
    stash.add_tag_alias(t, "Smile")
    stash.add_tag_alias(t, "smiling")
    assert stash.tags[t]["aliases"] == ["smile"]
    assert stash.lookup_tag("smile")["id"] == t
    with pytest.raises(StashError):
        stash.add_tag_alias("nope", "x")


# ---- performers --------------------------------------------------------------------
def test_performer_found_by_raw_model_tag_alias(stash):
    p = stash.add_performer("Rem", aliases=["rem_(re:zero)"])
    stash.add_performer("Rem", "Other Show")
    assert stash.lookup_performer("Rem", "re:zero", "rem_(re:zero)")["id"] == p


def test_performer_found_by_name_and_disambiguation(stash):
    p = stash.add_performer("Rem", "re:zero")
    assert stash.lookup_performer("Rem", "re:zero", "rem_(re:zero)")["id"] == p


def test_single_performer_with_the_name_matches_whatever_the_series(stash):
    p = stash.add_performer("Korra")
    assert stash.lookup_performer("Korra", "", "korra")["id"] == p
    assert stash.lookup_performer("Korra", "something", "korra_(something)")["id"] == p


def test_series_picks_between_same_named_performers(stash):
    stash.add_performer("Saber", "Fate/stay night")
    extra = stash.add_performer("Saber", "Fate/Extra")
    assert stash.lookup_performer("Saber", "fate/extra", "saber_(fate/extra)")["id"] == extra


def test_ambiguous_performer_with_unknown_series_is_not_guessed(stash):
    stash.add_performer("Saber", "Fate/stay night")
    stash.add_performer("Saber", "Fate/Extra")
    assert stash.lookup_performer("Saber", "unrelated", "saber_(unrelated)") is None


def test_ambiguous_performer_without_series_is_not_guessed(stash):
    stash.add_performer("Saber", "Fate/stay night")
    stash.add_performer("Saber", "Fate/Extra")
    assert stash.lookup_performer("Saber", "", "saber") is None


def test_created_performer_is_found_by_its_alias(stash):
    stash.lookup_performer("x")
    p = stash.create_performer("Rem", "re:zero", ["rem_(re:zero)", "rem"])
    assert stash.performers[p["id"]]["alias_list"] == ["rem_(re:zero)"]  # alias equal to the name dropped
    assert stash.lookup_performer("Rem", "re:zero", "rem_(re:zero)")["id"] == p["id"]


def test_add_performer_alias(stash):
    p = stash.add_performer("Rem")
    stash.lookup_performer("x")
    stash.add_performer_alias(p, "rem_(re:zero)")
    assert stash.performers[p]["alias_list"] == ["rem_(re:zero)"]
    assert stash.lookup_performer("Rem2", "", "rem_(re:zero)")["id"] == p


def test_search_performers(stash):
    stash.add_performer("Asami Sato")
    stash.add_performer("Sato")
    stash.add_performer("Korra", aliases=["avatar korra"])
    assert [p["name"] for p in stash.search_performers("sato", 10)] == ["Sato", "Asami Sato"]
    assert [p["name"] for p in stash.search_performers("avatar", 10)] == ["Korra"]


# ---- images ------------------------------------------------------------------------
def test_bulk_update_adds_and_removes_in_separate_calls(stash):
    a, b, c = stash.add_tag("a"), stash.add_tag("b"), stash.add_tag("c")
    stash.add_image(1, tags=[a])
    stash.add_image(2, tags=[a, b])
    images = stash.bulk_update_images(["1", "2"], [c], [a], [], [], True)
    assert stash.tag_names(1) == {"c"} and stash.tag_names(2) == {"b", "c"}
    assert stash.images["1"]["organized"] is True
    assert stash.calls == ["bulkImageUpdate", "bulkImageUpdate"]
    assert {img["id"] for img in images} == {"1", "2"}


def test_bulk_update_with_nothing_to_change_just_reads(stash):
    stash.add_image(1)
    images = stash.bulk_update_images(["1"], [], [], [], [], None)
    assert stash.calls == [] and images[0]["id"] == "1"
    assert stash.bulk_update_images(["1"], [], [], [], [], None, fields="id") == []


def test_set_rating_and_clear(stash):
    stash.add_image(1)
    stash.add_image(2)
    stash.set_rating(["1", "2"], 150)
    assert stash.images["1"]["rating100"] == 100
    stash.set_rating(["1", "2"], None)
    assert stash.images["2"]["rating100"] is None
    assert stash.calls == ["bulkImageUpdate", "imageUpdate", "imageUpdate"]


def test_get_images_keeps_order_and_skips_deleted(stash):
    for i in (1, 2, 3):
        stash.add_image(i)
    assert [im["id"] for im in stash.get_images(["3", "9", "1"])] == ["3", "1"]
    assert stash.get_images([]) == []
    with pytest.raises(StashError):
        stash.get_image("9")


def test_find_images_after_pages_by_id(stash):
    t = stash.add_tag("t")
    for i in (5, 1, 3, 2):
        stash.add_image(i, tags=[t] if i == 3 else [])
    assert [im["id"] for im in stash.find_images_after(1, 2, "all", "")] == ["2", "3"]
    assert [im["id"] for im in stash.find_images_after(0, 10, "untagged", "")] == ["1", "2", "5"]
    assert [im["id"] for im in stash.find_images_after(0, 10, "unmarked", "", exclude_tag_id=t)] == ["1", "2", "5"]


@pytest.mark.parametrize("mode,exclude,expected", [
    ("untagged", None, {"tag_count": {"value": 0, "modifier": "EQUALS"}}),
    ("unorganized", None, {"organized": False}),
    ("all", None, {}),
    ("unmarked", "7", {"tags": {"value": ["7"], "modifier": "EXCLUDES", "depth": 0}}),
])
def test_image_filter(stash, mode, exclude, expected):
    assert stash.image_filter(mode, exclude) == expected
