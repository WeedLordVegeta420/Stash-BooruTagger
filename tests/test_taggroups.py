"""Tag hierarchy from Danbooru's tag groups: parsing the group pages, the suggestions built from
them, and applying them, with each group's (and heading's) parent tag kept as a Stash alias."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app import danbooru, db, hierarchy, missing, taggroups
from app.main import app

INDEX = """h4. Body
* [[Tag group:Hair styles]]
* [[tag group:Hair color|Hair colour]]
h4. Help
* [[tag groups]]
"""

HAIR_STYLES = """[expand=Table of Contents]
* 1. "Length":#dtext-length
* [[not_a_tag]]
[/expand]
Existing tags describing a character's [[hair]] style.
h4#length. Length and volume
* !post #5397131: [[very short hair]]  - hair that does not go past the jaw
* [[long hair]] - from the shoulders to the waist, see [[very long hair]]
h4. Hairstyles
h6. Ponytails
* [[ponytail]]
** [[high ponytail]]
* [[side ponytail|Side ponytails]]
h6. Braids
[table][tr][td][[braid]][/td][td][[french braid]][/td][/tr][/table]
h6. How to tag braids
* [[braid]] + [[ribbon]] -> [[braid]]
* If it's tied, use [[tied hair]] instead.
h4. See also
* [[tag group:hair color]]
* [[hair ribbon]]
"""


def test_index_lists_the_groups_in_order_with_their_category():
    assert taggroups.parse_index(INDEX) == [
        {"page": "tag_group:hair_styles", "title": "hair styles", "category": "Body"},
        {"page": "tag_group:hair_color", "title": "hair color", "category": "Body"}]


def test_group_page_becomes_sections_of_listed_tags():
    g = taggroups.parse_group(HAIR_STYLES)
    assert g["sections"] == [
        {"path": ["Length and volume"], "tags": ["very_short_hair", "long_hair"]},
        {"path": ["Hairstyles", "Ponytails"], "tags": ["ponytail", "high_ponytail", "side_ponytail"]},
        {"path": ["Hairstyles", "Braids"], "tags": ["braid", "french_braid"]},
    ]  # not the contents, the intro sentence, help headings, examples or See also
    assert g["see_also"] == ["tag_group:hair_color"]


def test_aliases_mark_the_group_and_its_headings():
    assert taggroups.alias_for("tag_group:hair_styles") == "tag group:hair styles"
    assert taggroups.alias_for("tag_group:hair_styles", ["Hairstyles", "Ponytails"]) == \
        "tag group:hair styles/hairstyles/ponytails"
    # A Stash tag holding one isn't looked up on Danbooru by it.
    assert hierarchy.tag_keys({"name": "Hair Style", "aliases": ["tag group:hair styles", "hairdo"]}, "") == \
        ["hair_style", "hairdo"]


def saved(**groups):
    """Save tag group pages as if fetched: saved(hair_styles=HAIR_STYLES)."""
    db.put_links(taggroups.INDEX_KIND, {taggroups.INDEX_PAGE: [
        {"page": f"tag_group:{k}", "title": k.replace("_", " "), "category": "Body"} for k in groups]})
    db.put_links(taggroups.GROUP_KIND, {f"tag_group:{k}": taggroups.parse_group(v) for k, v in groups.items()})


def only(stash):
    return taggroups.build(stash)["groups"]


# ---- the suggestions ---------------------------------------------------------------------------
def test_groups_hold_only_the_users_tags_and_name_matches_are_suggested(stash):
    saved(hair_styles=HAIR_STYLES, hair_color="h4. Colors\n* [[blonde hair]]\n")
    style = stash.add_tag("Hair Style")
    pony = stash.add_tag("Ponytail")
    side = stash.add_tag("Side Ponytail")
    long_ = stash.add_tag("Long Hair")
    stash.add_image(1, tags=[side, long_])
    [g] = only(stash)  # hair color lists none of the user's tags
    assert (g["page"], g["name"], g["mapped"], g["suggested"]) == (
        "tag_group:hair_styles", "Hair styles", None, {"id": style, "name": "Hair Style"})
    nodes = {tuple(n["path"]): n for n in g["nodes"]}
    assert set(nodes) == {("Length and volume",), ("Hairstyles",), ("Hairstyles", "Ponytails")}
    ponies = nodes[("Hairstyles", "Ponytails")]
    # Ponytail is the heading's own parent (named like it), so it isn't one of its tags.
    assert ponies["suggested"] == {"id": pony, "name": "Ponytail"} and ponies["own"] is True
    assert [c["name"] for c in ponies["tags"]] == ["Side Ponytail"]
    assert nodes[("Length and volume",)]["own"] is False  # a single tag goes up
    assert nodes[("Hairstyles",)]["tags"] == [] and nodes[("Hairstyles",)]["own"] is False
    assert (g["todo"], g["score"], g["done"]) == (2, 2, False)


def test_a_tag_already_below_the_groups_tag_is_placed(stash):
    saved(hair_styles=HAIR_STYLES)
    style = stash.add_tag("Hair Style", aliases=["tag group:hair styles"])
    tied = stash.add_tag("Tied Hair")
    stash.tags[tied]["parent_ids"] = [style]
    braid = stash.add_tag("French Braid")
    stash.tags[braid]["parent_ids"] = [tied]
    [g] = only(stash)
    assert g["mapped"] == {"id": style, "name": "Hair Style"} and g["suggested"] is None
    [braid_row] = [c for n in g["nodes"] for c in n["tags"]]
    assert g["done"] is True and braid_row["linked"] is True


# ---- applying ---------------------------------------------------------------------------------
def test_apply_creates_the_parents_with_their_aliases_and_links_the_tags(stash):
    saved(hair_styles=HAIR_STYLES)
    side = stash.add_tag("Side Ponytail")
    braid = stash.add_tag("French Braid")
    long_ = stash.add_tag("Long Hair")
    res = taggroups.apply(stash, "tag_group:hair_styles", {"id": None, "name": "Hair Styles"},
                          [{"path": ["Hairstyles", "Ponytails"], "id": None, "name": "Ponytails"},
                           {"path": ["Hairstyles", "Braids"], "id": None, "name": "Braids"}],
                          [{"id": side, "path": ["Hairstyles", "Ponytails"]}, {"id": long_, "path": ["Length and volume"]}],
                          [braid])
    top, pony = stash.tag_id("Hair Styles"), stash.tag_id("Ponytails")
    assert res["created"] == ["Hair Styles", "Ponytails"] and res["added"] == 3
    assert stash.tag_id("Braids") is None  # no ticked tags under it: not created
    assert stash.tags[top]["aliases"] == ["tag group:hair styles"]
    assert stash.tags[pony]["aliases"] == ["tag group:hair styles/hairstyles/ponytails"]
    assert stash.tags[pony]["parent_ids"] == [top]
    assert stash.tags[side]["parent_ids"] == [pony]
    assert stash.tags[long_]["parent_ids"] == [top]  # its heading has no parent tag of its own
    assert stash.tags[braid]["parent_ids"] == []
    [g] = only(stash)
    assert g["mapped"]["id"] == top
    assert next(c for n in g["nodes"] for c in n["tags"] if c["id"] == braid)["unticked"] is True


def test_choosing_another_tag_moves_the_alias(stash):
    saved(hair_styles=HAIR_STYLES)
    old = stash.add_tag("Hair", aliases=["tag group:hair styles", "hairdo"])
    new = stash.add_tag("Hairstyle")
    long_ = stash.add_tag("Long Hair")
    taggroups.apply(stash, "tag_group:hair_styles", {"id": new}, [], [{"id": long_, "path": ["Length and volume"]}], [])
    assert stash.tags[old]["aliases"] == ["hairdo"]
    assert stash.tags[new]["aliases"] == ["tag group:hair styles"]


def test_links_that_would_make_a_loop_are_left_out(stash):
    saved(hair_styles=HAIR_STYLES)
    long_ = stash.add_tag("Long Hair")
    style = stash.add_tag("Hair Style")
    stash.tags[style]["parent_ids"] = [long_]  # odd, but the user's
    res = taggroups.apply(stash, "tag_group:hair_styles", {"id": style}, [],
                          [{"id": long_, "path": ["Length and volume"]}], [])
    assert res["added"] == 0 and res["left_out"][0]["name"] == "Long Hair"
    assert stash.tags[long_]["parent_ids"] == []


def test_api_lists_and_applies(stash):
    saved(hair_styles=HAIR_STYLES)
    long_ = stash.add_tag("Long Hair")
    api = TestClient(app)
    assert api.get("/api/hierarchy/groups/status").json()["ready"] is True
    [g] = api.get("/api/hierarchy/groups").json()["groups"]
    r = api.post("/api/hierarchy/groups/apply", json={
        "page": g["page"], "group": {"name": "Hair Styles"},
        "placements": [{"id": long_, "path": ["Length and volume"]}]})
    assert r.status_code == 200 and r.json()["parent"]["name"] == "Hair Styles"


# ---- fetching -------------------------------------------------------------------------------------
class FakeWiki:
    def __init__(self):
        self.pages = []

    def get(self, url, params=None):
        page = url.rsplit("/", 1)[1].removesuffix(".json").replace("%3A", ":")
        if "antecedent" in str(params):
            return httpx.Response(200, json=[], request=httpx.Request("GET", url))
        self.pages.append(page)
        body = {"tag_groups": INDEX, "tag_group:hair_styles": HAIR_STYLES}.get(page)
        if body is None:
            return httpx.Response(404, request=httpx.Request("GET", url))
        return httpx.Response(200, json={"body": body}, request=httpx.Request("GET", url))


def test_pages_are_fetched_once_in_the_background(stash, monkeypatch):
    wiki = FakeWiki()
    monkeypatch.setattr(danbooru, "_http", wiki)
    monkeypatch.setattr(danbooru, "_throttle", lambda: True)
    stash.add_tag("Long Hair")
    assert taggroups.status(stash)["ready"] is False
    for _ in range(500):
        if not taggroups.status(stash, start=False)["running"]:
            break
        import time
        time.sleep(0.01)
    st = taggroups.status(stash, start=False)
    assert st["ready"] is True and st["error"] is None
    assert wiki.pages == ["tag_groups", "tag_group:hair_styles", "tag_group:hair_color"]
    assert len(only(stash)) == 1  # hair color has no page: saved as missing, not asked again
    taggroups.status(stash)
    assert len(wiki.pages) == 3


# ---- new tags under their group's parent -----------------------------------------------------
def test_new_tags_go_under_the_deepest_mapped_heading_when_the_setting_is_on(stash, settings):
    saved(hair_styles=HAIR_STYLES)
    top = stash.add_tag("Hair Style", aliases=["tag group:hair styles"])
    pony = stash.add_tag("Ponytail", aliases=["tag group:hair styles/hairstyles/ponytails"])
    assert taggroups.with_group_parents(stash, "high_ponytail", None) is None  # setting off
    s = settings(place_new_tags_in_groups=True)
    assert taggroups.with_group_parents(stash, "high_ponytail", None, s) == [pony]
    assert taggroups.with_group_parents(stash, "french_braid", ["7"], s) == ["7", top]
    assert taggroups.with_group_parents(stash, "smile", None, s) is None


def test_creating_a_missing_tag_places_it(stash, settings):
    saved(hair_styles=HAIR_STYLES)
    top = stash.add_tag("Hair Style", aliases=["tag group:hair styles"])
    settings(place_new_tags_in_groups=True, danbooru_tag_descriptions=False)
    [r] = missing.create(stash, [{"kind": "tag", "name": "long hair", "booru": "long_hair"}])
    assert r["result"] == "created"
    assert stash.tags[stash.tag_id("long hair")]["parent_ids"] == [top]
