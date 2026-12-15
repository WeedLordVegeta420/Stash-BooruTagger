"""The Tag details page: listing tags/performers without a description or image, Danbooru
suggestions (performers only by confirmed character), image choices, and filling empty fields."""
import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import danbooru, db, details
from app.main import app
from conftest import SERIES, WIKI, pred


@pytest.fixture(autouse=True)
def fresh_index(monkeypatch):
    monkeypatch.setattr(details, "_index_state", None)
    monkeypatch.setattr(details, "_index_checked", 0.0)
    monkeypatch.setattr(danbooru, "_characters", {})


@pytest.fixture
def characters(monkeypatch):
    """Danbooru's character tags by name: characters["fern"] = [{"name": ..., "posts": ...}]."""
    found: dict[str, list[dict]] = {}
    monkeypatch.setattr(danbooru, "character_tags", lambda name: found.get(danbooru.booru_name(name), []))
    return found


@pytest.fixture
def pictures(monkeypatch, stash):
    """Stash serves every image as a 300x200 PNG."""
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "red").save(buf, "PNG")
    monkeypatch.setattr(type(stash), "fetch_if_image", lambda self, url: (buf.getvalue(), "image/png"))


def wiki_page(text):
    return {"text": text, "url": "https://danbooru.donmai.us/wiki_pages/x"}


def predicted(image_id, *preds):
    db.put_predictions("wd-test", [(str(image_id), f"md5-{image_id}", list(preds))])


# ---- listing ---------------------------------------------------------------------------
def test_lists_entries_missing_either_most_used_first(stash):
    a = stash.add_tag("Cat Ears")
    b = stash.add_tag("Smile")
    full = stash.add_tag("Done")
    stash.tags[full].update(description="ok", image="x")
    stash.tags[b]["description"] = "has one"
    stash.add_image(1, tags=[b])
    res = details.list_entries(stash, "tag", "either")
    assert [it["id"] for it in res["items"]] == [b, a]
    assert res["items"][0] == {"id": b, "name": "Smile", "images": 1, "has_text": True, "has_image": False,
                               "skipped": False}
    assert [it["id"] for it in details.list_entries(stash, "tag", "description")["items"]] == [a]
    assert details.list_entries(stash, "tag", "image", "cat")["count"] == 1


def test_skipped_entries_are_marked_and_counted(stash):
    a = stash.add_tag("Cat Ears")
    stash.add_tag("Smile")
    db.set_detail_skip("tag", a, True)
    res = details.list_entries(stash, "tag", "either")
    assert res["skipped"] == 1 and [it["skipped"] for it in res["items"]].count(True) == 1
    db.set_detail_skip("tag", a, False)
    assert details.list_entries(stash, "tag", "either")["skipped"] == 0
    assert db.detail_skips("performer") == set()


def test_an_existing_image_is_shown_through_the_app(stash):
    p = stash.add_performer("Rem", "Re:Zero")
    stash.performers[p]["image"] = "x"
    item = details.summary("performer", stash.get_details("performer", p))
    assert item["name"] == "Rem (Re:Zero)" and item["has_image"]
    assert item["image_url"] == f"/api/info/image?kind=performer&id={p}&t=7"


# ---- Danbooru names and descriptions ------------------------------------------------------
def test_booru_keys(stash, settings):
    settings(tag_prefix="AI: ")
    assert details.booru_keys("tag", {"name": "AI: Cat Ears", "aliases": ["nekomimi"]}) == ["cat_ears", "nekomimi"]
    perf = {"name": "Rem", "disambiguation": "Re:Zero", "alias_list": ["rem_(re:zero)", "Remu"]}
    assert details.booru_keys("performer", perf) == ["rem_(re:zero)", "rem"]


def test_tag_description_from_the_wiki(stash):
    WIKI["cat_ears"] = wiki_page("Ears of a cat.")
    found = details.suggest_text("tag", {"name": "Cat Ears", "aliases": []})
    assert found["booru"] == "cat_ears" and found["text"].startswith("Ears of a cat.")


def test_performer_bare_name_needs_a_danbooru_character(stash, characters):
    WIKI["fern"] = wiki_page("A plant.")
    WIKI["fern_(sousou_no_frieren)"] = wiki_page("The deuteragonist.")
    fern = {"name": "Fern", "disambiguation": "Frieren", "alias_list": []}
    assert details.suggest_text("performer", fern) is None  # never the plant
    characters["fern"] = [{"name": "fern_(sousou_no_frieren)", "posts": 9000}]
    assert details.suggest_text("performer", fern)["booru"] == "fern_(sousou_no_frieren)"


def test_performer_alias_from_the_model_wins(stash, characters):
    WIKI["rem_(re:zero)"] = wiki_page("Oni maid.")
    found = details.suggest_text("performer", {"name": "Rem", "disambiguation": "", "alias_list": ["rem_(re:zero)"]})
    assert found["booru"] == "rem_(re:zero)"


@pytest.mark.parametrize("disambiguation, expected", [
    ("League of Legends", "ahri_(league)"),        # the tag's qualifier shares a word
    ("Final Fantasy VII", "scarlet_(ff7)"),         # only its series on Danbooru does
    ("", "ahri_(league)"),                          # nearly all the posts
])
def test_character_key_chooses_among_same_named_characters(stash, characters, disambiguation, expected):
    characters["ahri"] = [{"name": "ahri_(league)", "posts": 4776}, {"name": "ahri_(fox)", "posts": 11}]
    characters["scarlet"] = [{"name": "scarlet_(nikke)", "posts": 1146}, {"name": "scarlet_(ff7)", "posts": 119}]
    SERIES["scarlet_(ff7)"] = [{"name": "final_fantasy_vii", "frequency": 0.9}]
    SERIES["scarlet_(nikke)"] = [{"name": "goddess_of_victory:_nikke", "frequency": 0.99}]
    name = expected.partition("_(")[0].capitalize()
    assert details.character_key({"name": name, "disambiguation": disambiguation}) == expected


def test_character_key_gives_up_when_unclear(stash, characters):
    characters["saber"] = [{"name": "saber_(fate)", "posts": 500}, {"name": "saber_(other)", "posts": 400}]
    assert details.character_key({"name": "Saber", "disambiguation": "Unknown Series"}) is None


class FakeHttp:
    def __init__(self, answers):
        self.answers = answers

    def get(self, url, params=None):
        import httpx
        key = "aliases" if "tag_aliases" in url else "tags"
        return httpx.Response(200, json=self.answers[key], request=httpx.Request("GET", url))


def test_character_tags_filters_names_and_follows_renames(monkeypatch):
    monkeypatch.setattr(danbooru, "_throttle", lambda: True)
    monkeypatch.setattr(danbooru, "_http", FakeHttp({"tags": [
        {"name": "fern_(sousou_no_frieren)", "post_count": 9000}, {"name": "fernando", "post_count": 5},
        {"name": "fern_(old)", "post_count": 3, "is_deprecated": True}], "aliases": []}))
    assert danbooru.character_tags("Fern") == [{"name": "fern_(sousou_no_frieren)", "posts": 9000}]
    monkeypatch.setattr(danbooru, "_http", FakeHttp({"tags": [{"name": "uraraka_ochako", "post_count": 0}],
                                                     "aliases": [{"consequent_name": "uraraka_ochaco"}]}))
    assert danbooru.character_tags("Uraraka Ochako") == [{"name": "uraraka_ochaco", "posts": 1}]


# ---- image choices ------------------------------------------------------------------------
def test_highest_confidence_shows_only_checked_images_surest_first(stash):
    t = stash.add_tag("Cat Ears")
    for i in (1, 2, 3, 4):
        stash.add_image(i)
    stash.add_image(5, clip=True)
    stash.add_image(6, tags=[t])          # in Stash, but never checked by the model
    predicted(1, pred("cat_ears", 0.5))
    predicted(2, pred("cat_ears", 0.95))
    predicted(3, pred("cat_ears", 0.2))   # too unsure to count
    predicted(5, pred("cat_ears", 0.99))  # a clip
    entry = stash.get_details("tag", t)
    assert details.candidates(stash, "tag", entry) == {
        "items": [{"id": "2", "score": 0.95}, {"id": "1", "score": 0.5}], "more": False}
    assert details.candidates(stash, "tag", entry, limit=1) == {"items": [{"id": "2", "score": 0.95}], "more": True}
    assert details.candidates(stash, "tag", entry, offset=1, limit=1)["items"] == [{"id": "1", "score": 0.5}]


def test_random_shows_images_in_stash_in_a_stable_order_per_seed(stash):
    t = stash.add_tag("Cat Ears")
    for i in range(1, 31):
        stash.add_image(i, tags=[t], clip=i % 10 == 0)
    stash.add_image(99)  # not tagged
    entry = stash.get_details("tag", t)
    first = details.candidates(stash, "tag", entry, "random", seed=1)
    ids = [c["id"] for c in first["items"]]
    assert len(ids) == details.CHOICES and first["more"] and all(c["score"] is None for c in first["items"])
    assert not {"10", "20", "30", "99"} & set(ids)
    again = details.candidates(stash, "tag", entry, "random", seed=1)["items"]
    assert [c["id"] for c in again] == ids                       # same seed: same order
    page2 = details.candidates(stash, "tag", entry, "random", seed=1, offset=details.CHOICES)["items"]
    assert not {c["id"] for c in page2} & set(ids)                # next page: new pictures
    other = details.candidates(stash, "tag", entry, "random", seed=2)["items"]
    assert [c["id"] for c in other] != ids                       # shuffled: a different set


def test_random_looks_past_pages_of_clips(stash, monkeypatch):
    monkeypatch.setattr(details, "SCAN_PAGE", 2)
    t = stash.add_tag("Animated")
    for i in range(1, 8):
        stash.add_image(i, tags=[t], clip=i != 4)
    assert details.candidates(stash, "tag", stash.get_details("tag", t), "random")["items"] == [{"id": "4", "score": None}]


def test_performer_candidates_only_from_character_predictions(stash):
    p = stash.add_performer("Raven", "DC")
    stash.add_image(1)
    stash.add_image(2)
    predicted(1, pred("raven", 0.9))  # the bird
    predicted(2, pred("raven_(dc)", 0.8, "character"))
    assert [c["id"] for c in details.candidates(stash, "performer", stash.get_details("performer", p))["items"]] == ["2"]


# ---- applying ----------------------------------------------------------------------------
def test_apply_fills_empty_fields_and_crops_the_image(stash, pictures):
    p = stash.add_performer("Rem")
    stash.add_image(1)
    res = details.apply(stash, "performer", p, text="Oni maid.", image_id="1")
    assert res["done"] == ["description", "image"] and res["has_image"] and res["text"] == "Oni maid."
    data = stash.performers[p]["image"]
    assert data.startswith("data:image/jpeg;base64,")
    assert Image.open(io.BytesIO(base64.b64decode(data.split(",", 1)[1]))).size == details.PERFORMER_SIZE


def test_apply_never_replaces_what_is_there(stash, pictures):
    t = stash.add_tag("Smile")
    stash.tags[t].update(description="Mine.", image="mine")
    stash.add_image(1)
    res = details.apply(stash, "tag", t, text="Danbooru's.", image_id="1")
    assert res["done"] == [] and stash.calls == []
    assert stash.tags[t]["description"] == "Mine." and stash.tags[t]["image"] == "mine"


def test_clips_cannot_be_used(stash, pictures):
    from app.stash import StashError
    t = stash.add_tag("Animated")
    stash.add_image(1, clip=True)
    with pytest.raises(StashError):
        details.apply(stash, "tag", t, image_id="1")


# ---- API -------------------------------------------------------------------------------------
def test_api_autofill_uses_only_confident_pictures(stash, pictures):
    WIKI["cat_ears"] = wiki_page("Ears of a cat.")
    a = stash.add_tag("Cat Ears")
    b = stash.add_tag("Obscure")
    stash.add_image(1)
    stash.add_image(2, tags=[b])  # has the tag, but auto-fill never just takes any image
    predicted(1, pred("cat_ears", 0.9))
    api = TestClient(app)
    plan = api.post("/api/details/plan", json={"kind": "tag", "ids": [a, b]}).json()
    assert plan == {"images": [{"id": a, "name": "Cat Ears", "image_id": "1", "score": 0.9}]}
    assert api.post("/api/details/plan", json={"kind": "tag", "ids": [a], "min_score": 0.95}).json() == {"images": []}
    res = api.post("/api/details/fill", json={"kind": "tag", "ids": [a, b, "404"], "text": True, "image": True}).json()
    by_id = {r["id"]: r for r in res["results"]}
    assert by_id[a]["ok"] and by_id[a]["done"] == ["description", "image"] and by_id[a]["skipped"] == []
    assert by_id[b]["ok"] and by_id[b]["done"] == [] and by_id[b]["skipped"] == ["description", "image"]
    assert not by_id["404"]["ok"]
    assert stash.tags[a]["description"].startswith("Ears of a cat.")


def test_api_lists_suggests_and_applies(stash, pictures):
    WIKI["cat_ears"] = wiki_page("Ears of a cat.")
    t = stash.add_tag("Cat Ears")
    stash.add_image(1, tags=[t])
    api = TestClient(app)
    assert api.get("/details").status_code == 200
    assert api.get("/api/details?kind=tag").json()["count"] == 1
    assert api.get("/api/details?kind=studio").status_code == 400
    assert api.get("/api/details?missing=nothing").status_code == 400
    assert api.get(f"/api/details/tag/{t}/suggest").json()["booru"] == "cat_ears"
    assert api.get(f"/api/details/tag/{t}").json()["has_text"] is False
    assert api.get(f"/api/details/tag/{t}/images").json() == {"items": [], "more": False}  # not checked by the model
    assert api.get(f"/api/details/tag/{t}/images?mode=random&seed=3").json() == {"items": [{"id": "1", "score": None}],
                                                                                  "more": False}
    assert api.get(f"/api/details/tag/{t}/images?mode=newest").status_code == 400
    assert api.get("/api/details/tag/404/images").status_code == 404
    crop = api.get("/api/details/tag/crop/1")
    assert crop.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(crop.content)).size == details.TAG_SIZE
    assert api.post("/api/details/skip", json={"kind": "tag", "id": t}).json() == {"ok": True}
    assert api.get("/api/details?kind=tag").json()["skipped"] == 1
    api.post("/api/details/skip", json={"kind": "tag", "id": t, "skipped": False})
    res = api.post("/api/details/apply", json={"kind": "tag", "id": t, "text": "Mine.", "image_id": "1"}).json()
    assert res["done"] == ["description", "image"]
    assert api.get("/api/details?kind=tag").json()["count"] == 0
