"""Tag hierarchy: Danbooru implications and renames (fetched once, saved), parent suggestions built
from them and the user's Stash tags, and applying them (links only ever added, never loops)."""
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import danbooru, db, hierarchy
from app.main import app
from app.stash import StashError
from conftest import WIKI


def implies(**links):
    """Save Danbooru answers as if fetched: implies(cat_ears=["animal_ears"])."""
    db.put_links("implications", links)


def renamed(**links):
    db.put_links("renames", links)


def everything_fetched(stash):
    """Save "nothing" for every name the page would ask about, so the list is complete."""
    while True:
        asked = {}

        def fetch(kind, names):
            asked.setdefault(kind, []).extend(names)
            db.put_links(kind, {n: [] if kind == "implications" else None for n in names})
        hierarchy._walk(stash.tags_with_links(), "", fetch)
        if not asked:
            return


def group(result, key):
    return next(g for g in result["groups"] if g["key"] == key)


# ---- Danbooru: fetched once, saved, refreshed when old ------------------------------------------
class FakeHttp:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None):
        names = params["search[antecedent_name_comma]"].split(",")
        self.calls.append((url.rsplit("/", 1)[1], names))
        if "implications" in url:
            rows = [{"antecedent_name": "cat_ears", "consequent_name": "animal_ears"}] if "cat_ears" in names else []
        else:
            rows = [{"antecedent_name": "nekomimi", "consequent_name": "cat_ears"}] if "nekomimi" in names else []
        return httpx.Response(200, json=rows, request=httpx.Request("GET", url))


@pytest.fixture
def http(monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr(danbooru, "_http", fake)
    monkeypatch.setattr(danbooru, "_throttle", lambda: True)
    return fake


def test_links_are_fetched_in_batches_and_saved_including_none(http, monkeypatch):
    monkeypatch.setattr(danbooru, "LINKS_BATCH", 2)
    names = ["cat_ears", "smile", "long_hair"]
    assert danbooru.links_to_fetch("implications", names) == names
    danbooru.fetch_links("implications", names)
    assert [len(c[1]) for c in http.calls] == [2, 1]
    assert danbooru.links("implications", names) == {"cat_ears": ["animal_ears"], "smile": [], "long_hair": []}
    assert danbooru.links_to_fetch("implications", names) == []  # all saved: not asked again


def test_old_answers_are_fetched_again_but_kept_meanwhile(http):
    danbooru.fetch_links("renames", ["nekomimi"])
    assert danbooru.links_to_fetch("renames", ["nekomimi"]) == []
    db.age_links()
    assert danbooru.links_to_fetch("renames", ["nekomimi"]) == ["nekomimi"]
    assert danbooru.links("renames", ["nekomimi"]) == {"nekomimi": "cat_ears"}
    assert danbooru.links_to_fetch("renames", ["a,b", "c"]) == ["c"]  # commas can't be asked about


def test_rate_limit_stops_without_losing_what_was_saved(http, monkeypatch):
    monkeypatch.setattr(danbooru, "LINKS_BATCH", 1)
    answers = iter([True, False])
    monkeypatch.setattr(danbooru, "_throttle", lambda: next(answers))
    with pytest.raises(danbooru.RateLimited):
        danbooru.fetch_links("implications", ["cat_ears", "smile"])
    assert danbooru.links("implications", ["cat_ears", "smile"]) == {"cat_ears": ["animal_ears"]}


def test_status_fetches_in_the_background_then_is_ready(stash, http):
    stash.add_tag("Nekomimi")
    stash.add_tag("Smile")
    st = hierarchy.status(stash)
    assert st["ready"] is False and st["running"] is True
    for _ in range(200):
        if not hierarchy.status(stash, start=False)["running"]:
            break
        time.sleep(0.01)
    st = hierarchy.status(stash, start=False)
    assert st["ready"] is True and st["error"] is None and st["done"] == st["total"]
    # nekomimi was renamed to cat_ears, which implies animal_ears, which was asked about too
    asked = {n for _, names in http.calls for n in names}
    assert {"nekomimi", "smile", "cat_ears", "animal_ears"} <= asked
    calls = len(http.calls)
    hierarchy.status(stash)
    assert len(http.calls) == calls  # nothing asked twice


# ---- building suggestions --------------------------------------------------------------------------
def test_children_grouped_under_an_existing_parent(stash):
    ears = stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    fox = stash.add_tag("Fox Ears")
    body = stash.add_tag("Body")
    stash.tags[fox]["parent_ids"] = [body]
    stash.add_image(1, tags=[cat])
    implies(cat_ears=["animal_ears"], fox_ears=["animal_ears"])
    g = group(hierarchy.build(stash), "animal_ears")
    assert (g["id"], g["name"], g["todo"], g["done"], g["score"]) == (ears, "Animal Ears", 2, False, 1)
    assert [(c["name"], c["linked"], c["also_under"]) for c in g["children"]] == [
        ("Cat Ears", False, []), ("Fox Ears", False, ["Body"])]


def test_a_missing_parent_is_new_and_named_like_the_app_names_tags(stash, settings):
    settings(tag_prefix="AI:", title_case=True)
    stash.add_tag("AI:Cat Ears")
    implies(cat_ears=["animal_ears"], animal_ears=["ears"])
    g = group(hierarchy.build(stash), "animal_ears")
    assert g["id"] is None and g["name"] == "AI:Animal Ears"
    assert g["danbooru_parents"] == [{"key": "ears", "id": None, "name": "AI:Ears"}]


def test_only_the_tags_own_name_counts_not_its_aliases(stash):
    stash.add_tag("Bikini", aliases=["cow_print_bikini"])
    implies(bikini=["swimsuit"], cow_print_bikini=["cow_print", "bikini"])
    keys = {g["key"] for g in hierarchy.build(stash)["groups"]}
    assert keys == {"swimsuit"}


def test_a_parent_is_recognised_by_alias_and_renames_are_followed(stash):
    parent = stash.add_tag("Kemonomimi", aliases=["animal_ears"])
    stash.add_tag("Nekomimi")
    renamed(nekomimi="cat_ears")
    implies(cat_ears=["animal_ears"])
    g = group(hierarchy.build(stash), "animal_ears")
    assert g["id"] == parent and [c["name"] for c in g["children"]] == ["Nekomimi"]


def test_linked_children_are_shown_and_a_full_group_is_done(stash):
    ears = stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    stash.tags[cat]["parent_ids"] = [ears]
    implies(cat_ears=["animal_ears"])
    g = group(hierarchy.build(stash), "animal_ears")
    assert g["done"] and g["children"][0]["linked"]


def test_loops_are_never_suggested(stash):
    ears = stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    stash.tags[ears]["parent_ids"] = [cat]  # the user put it the other way round
    implies(cat_ears=["animal_ears"], animal_ears=["animal_ears"])
    assert hierarchy.build(stash)["groups"] == []


def test_skips_and_unticked_children_are_remembered(stash):
    stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    fox = stash.add_tag("Fox Ears")
    stash.add_tag("Thighhighs")
    stash.add_tag("White Thighhighs")
    implies(cat_ears=["animal_ears"], fox_ears=["animal_ears"], white_thighhighs=["thighhighs"])
    db.set_hierarchy_unticked("animal_ears", [cat], [fox])
    db.set_hierarchy_skip("thighhighs", True)
    r = hierarchy.build(stash)
    g = group(r, "animal_ears")
    assert g["todo"] == 1 and [c["unticked"] for c in g["children"]] == [False, True]
    assert group(r, "thighhighs")["skipped"] and (r["todo"], r["skipped"]) == (1, 1)
    assert r["groups"][-1]["key"] == "thighhighs"  # skipped ones last


def test_groups_with_most_images_to_place_come_first(stash):
    for name in ("Animal Ears", "Cat Ears", "Thighhighs", "White Thighhighs"):
        stash.add_tag(name)
    stash.add_image(1, tags=[stash.tag_id("White Thighhighs")])
    implies(cat_ears=["animal_ears"], white_thighhighs=["thighhighs"])
    assert [g["key"] for g in hierarchy.build(stash)["groups"]] == ["thighhighs", "animal_ears"]


# ---- applying ---------------------------------------------------------------------------------------
def test_apply_adds_the_parent_and_keeps_other_parents(stash):
    ears = stash.add_tag("Animal Ears")
    body = stash.add_tag("Body")
    cat = stash.add_tag("Cat Ears")
    stash.tags[cat]["parent_ids"] = [body]
    res = hierarchy.apply(stash, "animal_ears", ears, "", [cat], [])
    assert res["added"] == 1 and not res["created"]
    assert stash.tags[cat]["parent_ids"] == [body, ears]
    assert hierarchy.apply(stash, "animal_ears", ears, "", [cat], [])["added"] == 0  # already there


def test_apply_creates_a_new_parent_with_its_description(stash):
    WIKI["animal_ears"] = {"text": "Ears of an animal.", "url": "u"}
    cat = stash.add_tag("Cat Ears")
    res = hierarchy.apply(stash, "animal_ears", None, "Animal Ears", [cat], [])
    pid = res["parent"]["id"]
    assert res["created"] and stash.tags[pid]["name"] == "Animal Ears"
    assert stash.tags[pid]["description"].startswith("Ears of an animal.")
    assert stash.tags[cat]["parent_ids"] == [pid]


def test_unticking_everything_creates_nothing(stash):
    cat = stash.add_tag("Cat Ears")
    res = hierarchy.apply(stash, "animal_ears", None, "Animal Ears", [], [cat])
    assert res["parent"] is None and stash.calls == [] and stash.tag_id("Animal Ears") is None
    assert ("animal_ears", cat) in db.hierarchy_unticked()


def test_apply_leaves_out_loops_and_places_the_parent(stash):
    ears = stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    body = stash.add_tag("Body")
    stash.tags[ears]["parent_ids"] = [cat]  # changed in Stash since the list was built
    res = hierarchy.apply(stash, "animal_ears", ears, "", [cat], [], also_parent_id=body)
    assert res["added"] == 0 and res["left_out"][0]["name"] == "Cat Ears"
    assert res["placed_under"] == "Body" and stash.tags[ears]["parent_ids"] == [cat, body]
    with pytest.raises(StashError):  # Cat Ears is above Animal Ears: it can't also be below it
        hierarchy.apply(stash, "animal_ears", cat, "", [], [], also_parent_id=ears)


# ---- API ------------------------------------------------------------------------------------------
def test_api(stash):
    ears = stash.add_tag("Animal Ears")
    cat = stash.add_tag("Cat Ears")
    implies(cat_ears=["animal_ears"])
    everything_fetched(stash)
    api = TestClient(app)
    assert api.get("/hierarchy").status_code == 200
    assert api.get("/api/hierarchy/status").json()["ready"] is True
    assert api.get("/api/hierarchy").json()["todo"] == 1
    assert api.post("/api/hierarchy/skip", json={"key": "animal_ears"}).json() == {"ok": True}
    assert api.get("/api/hierarchy").json()["skipped"] == 1
    api.post("/api/hierarchy/skip", json={"key": "animal_ears", "skipped": False})
    res = api.post("/api/hierarchy/apply", json={"key": "animal_ears", "parent_id": ears, "child_ids": [cat]}).json()
    assert res["added"] == 1
    assert api.get("/api/hierarchy").json()["done"] == 1
