"""Duplicates: finding tags and performers that are probably the same, merging them (keeping what
Stash's own merge drops), and not creating new duplicates in the first place."""
import json

from fastapi.testclient import TestClient

from app import batch, danbooru, db, duplicates, missing
from app.main import app
from app.matching import find_tag


def groups(stash, kind="tag"):
    return {tuple(sorted(m["name"] for m in g["members"])): g for g in duplicates.build(stash, kind)["groups"]}


def renamed(**links):
    db.put_links("renames", links)


def posts(**counts):
    db.put_links("tags", counts)


# ---- finding them: tags ---------------------------------------------------------------------------
def test_names_danbooru_treats_as_one_tag_are_likely_duplicates(stash):
    stash.add_tag("China Dress")
    stash.add_tag("Chinese Dress")
    qipao = stash.add_tag("Qipao")
    stash.add_tag("Smile")
    renamed(china_dress="qipao", chinese_dress="qipao", qipao=None, smile=None)
    found = groups(stash)
    g = found[("China Dress", "Chinese Dress", "Qipao")]
    assert g["strong"] is True and g["keep"] == qipao  # Danbooru's current name
    assert g["reasons"] == ["Danbooru treats these names as one tag"]
    assert len(found) == 1


def test_spelling_and_plural_but_not_when_danbooru_has_both(stash):
    stash.add_tag("Reach Around")
    stash.add_tag("Reach-around")
    stash.add_tag("Sister")
    stash.add_tag("Sisters")
    stash.add_tag("Arm Up")
    stash.add_tag("Arms Up")
    stash.add_tag(":3")
    stash.add_tag(";3")
    stash.add_tag("Performer:fang")
    stash.add_tag("Performer:fangs")
    posts(arm_up=320000, arms_up=270000, sister=10, sisters=None, fang=100, fangs=200)
    found = groups(stash)
    assert set(found) == {("Reach Around", "Reach-around"), ("Sister", "Sisters")}
    assert found[("Reach Around", "Reach-around")]["reasons"] == ["Same name apart from case, spaces or underscores"]
    assert found[("Sister", "Sisters")]["reasons"] == ["Singular and plural of the same name"]
    assert found[("Sister", "Sisters")]["strong"] is False


def test_not_duplicates_is_remembered(stash):
    stash.add_tag("Sister")
    stash.add_tag("Sisters")
    [g] = groups(stash).values()
    api = TestClient(app)
    api.post("/api/duplicates/dismiss", json={"kind": "tag", "key": g["key"]})
    body = api.get("/api/duplicates?kind=tag").json()
    assert body["todo"] == 0 and body["dismissed"] == 1


# ---- finding them: performers -------------------------------------------------------------------
def test_performers_same_name_order_and_series(stash):
    nico = stash.add_performer("Yazawa Nico", "Love Live!")
    stash.add_performer("nico yazawa")
    stash.add_performer("Cissia", "Zenless Zone Zero")
    stash.add_performer("Cissia")
    stash.add_performer("Amber", "Genshin Impact")
    stash.add_performer("Amber", "Honkai Star Rail")
    stash.add_performer("Rem", "Re:Zero")
    stash.add_performer("Rem Chan", aliases=["rem_(re:zero)"])
    found = groups(stash, "performer")
    assert set(found) == {("Yazawa Nico", "nico yazawa"), ("Cissia", "Cissia"), ("Rem", "Rem Chan")}
    assert found[("Yazawa Nico", "nico yazawa")]["keep"] == nico  # the one with a series


def test_three_amber_s_one_without_a_series_isnt_guessed(stash):
    stash.add_performer("Amber", "Genshin Impact")
    stash.add_performer("Amber", "Honkai Star Rail")
    stash.add_performer("Amber")
    assert groups(stash, "performer") == {}


# ---- merging tags ---------------------------------------------------------------------------------
def test_merging_tags_keeps_what_stash_drops(stash):
    clothes, chinese = stash.add_tag("Clothes"), stash.add_tag("Chinese Clothes")
    keep = stash.add_tag("Qipao", aliases=["cheongsam"])
    stash.tags[keep]["parent_ids"] = [clothes]
    old = stash.add_tag("China Dress", aliases=["mandarin gown", "tag group:attire"])
    stash.tags[old]["parent_ids"] = [chinese]
    stash.tags[old]["description"] = "A dress."
    child = stash.add_tag("Side-slit Qipao")
    stash.tags[child]["parent_ids"] = [old]
    stash.add_image(1, tags=[old])
    stash.add_image(2, tags=[keep, old])
    res = duplicates.merge_tags(stash, keep, [old], "Qipao", old, None)
    assert old not in stash.tags and res["merged"] == ["China Dress"]
    q = stash.tags[keep]
    assert set(q["aliases"]) == {"cheongsam", "China Dress", "mandarin gown", "tag group:attire"}
    assert set(q["parent_ids"]) == {clothes, chinese}       # the merged tag's parent, kept
    assert stash.tags[child]["parent_ids"] == [keep]         # its child, moved over
    assert q["description"] == "A dress."
    assert stash.tag_names(1) == {"Qipao"} and stash.tag_names(2) == {"Qipao"}
    [entry] = duplicates.merge_log()
    assert entry["kind"] == "tag" and {b["name"] for b in entry["data"]["before"]} == {"Qipao", "China Dress"}


def test_renaming_the_kept_tag_to_a_merged_name(stash):
    a, b = stash.add_tag("Braids"), stash.add_tag("Braid")
    duplicates.merge_tags(stash, a, [b], "Braid", None, None)
    assert stash.tags[a]["name"] == "Braid" and stash.tags[a]["aliases"] == ["Braids"]


def test_links_inside_the_group_and_loops_are_left_out(stash):
    braid = stash.add_tag("Braid")
    braids = stash.add_tag("Braids")
    stash.tags[braids]["parent_ids"] = [braid]          # one was under the other
    top = stash.add_tag("Hair")
    stash.tags[top]["parent_ids"] = [braids]            # odd: Hair under Braids ...
    stash.tags[braid]["parent_ids"] = [top]             # ... and Braid under Hair
    plan = duplicates.plan_tags(stash, braid, [braids])
    assert plan["parents"] == [] and plan["dropped"] == ["Hair (above and below)"]
    assert [c["name"] for c in plan["children"]] == ["Hair"]
    duplicates.merge_tags(stash, braid, [braids], "Braid", None, None)
    assert stash.tags[braid]["parent_ids"] == []
    assert stash.tags[top]["parent_ids"] == [braid]


def test_image_from_a_merged_tag(stash, monkeypatch):
    keep, old = stash.add_tag("Qipao"), stash.add_tag("China Dress")
    stash.tags[old]["image"] = "x"
    monkeypatch.setattr(stash, "fetch_bytes", lambda url: (b"PNG", "image/png"), raising=False)
    duplicates.merge_tags(stash, keep, [old], "", None, old)
    assert stash.tags[keep]["image"] == "data:image/png;base64,UE5H"


def test_the_apps_own_records_follow_the_merge(stash):
    keep, old = stash.add_tag("Braid"), stash.add_tag("Braids")
    db.set_hierarchy_unticked("hair", [], [old])
    db.set_detail_skip("tag", old, True)
    job = batch.create_job("auto_review", "all", "", "wd-vit-tagger-v3", {}, None)
    db.conn().execute("INSERT INTO job_items (job_id, image_id, status, added_tag_ids, processed_at) VALUES (?, '1', 'applied', ?, 0)",
                      (job, json.dumps([old, "77"])))
    db.conn().execute("UPDATE jobs SET stats_json = ? WHERE id = ?",
                      (json.dumps({"created": {"tags": {old: "Braids"}, "performers": {}}}), job))
    duplicates.merge_tags(stash, keep, [old], "Braid", None, None)
    assert db.hierarchy_unticked() == {("hair", keep)}
    assert db.detail_skips("tag") == set()
    # Undoing the job won't remove (or delete) Braid, which was there before it.
    row = db.conn().execute("SELECT added_tag_ids FROM job_items WHERE job_id = ?", (job,)).fetchone()
    assert json.loads(row[0]) == ["77"]
    stats = json.loads(db.conn().execute("SELECT stats_json FROM jobs WHERE id = ?", (job,)).fetchone()[0])
    assert stats["created"]["tags"] == {}


def test_a_name_used_by_another_tag_is_refused(stash):
    keep, old = stash.add_tag("Braid"), stash.add_tag("Braids")
    stash.add_tag("Plait", aliases=["hair braid"])
    r = TestClient(app).post("/api/duplicates/merge", json={
        "kind": "tag", "keep_id": keep, "merge_ids": [old], "name": "Hair Braid"})
    assert r.status_code >= 400 and "Plait" in r.text
    assert old in stash.tags  # nothing merged


# ---- merging performers -------------------------------------------------------------------------
def test_merging_performers_keeps_names_aliases_and_details(stash):
    keep = stash.add_performer("Yazawa Nico", "Love Live!", aliases=["yazawa_nico"])
    old = stash.add_performer("nico yazawa", aliases=["nico_nii"])
    stash.performers[old]["details"] = "Idol."
    stash.add_image(1, performers=[old])
    res = TestClient(app).post("/api/duplicates/merge", json={
        "kind": "performer", "keep_id": keep, "merge_ids": [old], "name": "Yazawa Nico",
        "disambiguation": "Love Live!", "description_from": old}).json()
    assert res["kept"]["name"] == "Yazawa Nico (Love Live!)"
    p = stash.performers[keep]
    assert set(p["alias_list"]) == {"yazawa_nico", "nico_nii", "nico yazawa"}
    assert p["details"] == "Idol." and p["disambiguation"] == "Love Live!"
    assert stash.performer_names(1) == {"Yazawa Nico"} and old not in stash.performers


# ---- not creating duplicates ------------------------------------------------------------------------
def test_a_model_tag_finds_the_tag_under_another_danbooru_name(stash, settings):
    s = settings(title_case=True)
    braid = stash.add_tag("Braid")
    hot = stash.add_tag("Hot Spring")
    renamed(braids="braid", onsen=None, hot_spring="onsen")
    assert find_tag(stash, "braids", "Braids", "general", s)["id"] == braid   # renamed to the user's
    assert find_tag(stash, "onsen", "Onsen", "general", s)["id"] == hot       # the user's was renamed
    assert find_tag(stash, "smile", "Smile", "general", s) is None


def test_creating_a_missing_tag_uses_the_existing_one(stash, settings, monkeypatch):
    settings(title_case=True, danbooru_tag_descriptions=False)
    braid = stash.add_tag("Braid")
    asked = []
    monkeypatch.setattr(danbooru, "fetch_links", lambda kind, names, progress=None: (
        asked.append(names), db.put_links(kind, {n: "braid" for n in names})))
    [r] = missing.create(stash, [{"kind": "tag", "name": "Braids", "booru": "braids"}])
    assert asked == [["braids"]] and r["result"] == "already exists" and r["existing"]["id"] == braid
    assert stash.tag_id("Braids") is None


def test_a_performer_is_found_with_the_name_the_other_way_round(stash):
    nico = stash.add_performer("Yazawa Nico", "Love Live!")
    assert stash.lookup_performer("Nico Yazawa", "love live!", "nico_yazawa_(love_live!)")["id"] == nico
