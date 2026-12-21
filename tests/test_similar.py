"""Similar images and galleries, from Stash's tags and performers and the model's tag scores."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

import json

from app import config, db, images, library, similar
from app.main import app

MODEL = "wd-eva02-large-tagger-v3"


def tags(chars=(), content=()):
    out = [{"name": "1girl", "category": "general", "score": 0.99}]  # on every image: says nothing
    out += [{"name": c, "category": "character", "score": 0.95} for c in chars]
    out += [{"name": c, "category": "general", "score": 0.9} for c in content]
    out += [{"name": "explicit", "category": "rating", "score": 0.9}]
    return out


# The model's view: id -> (gallery, characters, content)
PREDICTED = {
    "1": ("10", ["rem"], ["maid", "apron", "kitchen"]),
    "2": ("10", ["rem"], ["maid", "apron", "kitchen"]),
    "3": ("20", ["rem"], ["beach", "swimsuit", "sunset"]),
    "4": ("30", [], ["maid", "apron", "kitchen"]),
    "5": ("40", ["emilia"], ["beach", "swimsuit", "sunset"]),
    "6": ("50", ["ram"], ["forest", "night", "rain"]),
    "7": ("60", [], ["city", "night", "rain"]),
    "8": ("60", [], ["city", "rain", "umbrella"]),
}
# Stash: tags (id -> name), performers, and what's assigned
TAGS = {"100": "Maid", "101": "Apron", "102": "Kitchen", "103": "Re:Zero", "104": "BooruTagged", "105": "Favorite",
        "106": "Rating:Explicit", "107": "Beach"}
PERFORMERS = {"500": "Rem", "501": "Ram"}
ASSIGNED = {  # image -> (gallery, tag ids, performer ids): tagged by hand, never seen by the model
    "20": ("70", ["100", "101", "102", "104", "105"], ["500"]),
    "21": ("80", ["107", "106"], []),
    "1": ("10", ["104"], ["500"]),  # (also predicted: the same Rem, once)
}
OWN = {"90": (["100", "101", "102"], [])}  # a gallery with its own tags, none of its pages known


class Client:
    """Stash, as far as the index needs it."""

    def __init__(self):
        self.looked_up = 0

    def tag_index(self, refresh=False):
        return {n.lower(): {"id": i, "name": n} for i, n in TAGS.items()}

    def lookup_tag(self, name):
        return self.tag_index().get(name.strip().lower().replace("_", " "))

    def lookup_performer(self, name, qualifier="", raw=""):
        return next(({"id": i, "name": n} for i, n in PERFORMERS.items() if n.lower() == name.lower()), None)

    def _gallery(self, i):
        return (PREDICTED.get(i) or ASSIGNED.get(i) or ("",))[0]

    def get_images(self, ids, fields=""):
        self.looked_up += len(ids)
        out = []
        for i in ids:
            if i in PREDICTED or i in ASSIGNED:
                t, p = (ASSIGNED[i][1], ASSIGNED[i][2]) if i in ASSIGNED else ([], [])
                out.append({"id": i, "galleries": [{"id": self._gallery(i)}], "tags": [{"id": x} for x in t],
                            "performers": [{"id": x} for x in p]})
        return out

    def gql(self, query, v=None):
        v = v or {}
        if "findImages" in query and "count" in query:
            field = next(iter(v["i"]))
            n = sum(1 for _, t, p in ASSIGNED.values() if (t if field == "tag_count" else p))
            return {"findImages": {"count": n}}
        if "findGalleries" in query and "count" in query:
            field = next(iter(v["i"]))
            return {"findGalleries": {"count": sum(1 for t, p in OWN.values() if (t if field == "tag_count" else p))}}
        if "findImages" in query and "image_filter: $i" in query:
            field = next(iter(v["i"]))
            rows = [{"id": i, "tags": [{"id": x} for x in t], "performers": [{"id": x} for x in p], "galleries": [{"id": g}]}
                    for i, (g, t, p) in sorted(ASSIGNED.items(), key=lambda x: int(x[0])) if (t if field == "tag_count" else p)]
            return {"findImages": {"images": rows if v["f"]["page"] == 1 else []}}  # (in id order, as Stash sends them)
        if "findGalleries" in query:
            field = next(iter(v["i"]))
            rows = [{"id": g, "tags": [{"id": x} for x in t], "performers": [{"id": x} for x in p]}
                    for g, (t, p) in OWN.items() if (t if field == "tag_count" else p)]
            return {"findGalleries": {"galleries": rows if v["f"]["page"] == 1 else []}}
        if "findGallery(" in query:
            t, p = OWN.get(v["id"], ([], []))
            return {"findGallery": {"tags": [{"id": x} for x in t], "performers": [{"id": x} for x in p]}}
        if "galleries: {value: $g" in query:
            g = v["g"][0]
            ids = [i for i in {**PREDICTED, **ASSIGNED} if self._gallery(i) == g]
            return {"findImages": {"images": self.get_images(ids)}}
        raise AssertionError(query)


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setattr(similar, "INDEX_HOME", tmp_path / "similar-index")
    monkeypatch.setattr(similar, "LEGACY_PATH", tmp_path / "similar-index.npz")
    monkeypatch.setattr(similar, "_index", None)
    monkeypatch.setattr(similar, "_mapper", [None])
    monkeypatch.setattr(similar, "_live", {})
    config.save_settings({**config.get_settings().__dict__, "model": MODEL, "marker_tag": "BooruTagged",
                          "underscores_to_spaces": True, "title_case": True, "tag_prefix": ""})
    db.put_series({"rem": [{"name": "re:zero", "frequency": 1}], "ram": [{"name": "re:zero", "frequency": 1}]})
    db.put_predictions(MODEL, [(i, "fp", tags(ch, co)) for i, (_, ch, co) in PREDICTED.items()])
    client = Client()
    similar.rebuild(client)
    assert similar.status()["state"] == "idle", similar.status()
    return client


def ids(r):
    return r["ids"]


def test_same_characters_leaves_out_its_own_gallery(index):
    r = similar.similar_images(index, "1", "characters", 0, 10)
    assert r["state"] == "ok"
    assert "2" not in ids(r)                         # its own gallery: left out
    assert {"3", "20"} <= set(ids(r)[:2])            # Rem, by the model (3) and by hand (20)
    assert "6" in ids(r)                             # Ram: another character, the same series
    assert ids(r).index("3") < ids(r).index("6")
    assert "5" not in ids(r) and "4" not in ids(r)


def test_model_tags_and_assigned_tags_are_one(index):
    # Image 20 was tagged by hand (Maid, Apron, Kitchen): the model's maid/apron/kitchen images find it...
    # (1, 2, 4 and 20 all have just maid, apron and kitchen: equally alike, in no special order)
    assert set(similar.similar_images(index, "4", "content", 0, 10)["ids"][:3]) == {"1", "2", "20"}
    # ... and it finds them (and the marker tag and Favorite don't count).
    r = similar.similar_images(index, "20", "content", 0, 10)
    assert set(r["ids"][:3]) == {"1", "2", "4"}
    assert {"1", "2", "3"} <= set(similar.similar_images(index, "20", "characters", 0, 10)["ids"])  # Rem, by the model


def test_similar_content_needs_enough_to_go_on(index):
    assert similar.similar_images(index, "1", "content", 0, 10)["ids"][0] in ("4", "20")
    assert similar.similar_images(index, "3", "content", 0, 10)["ids"][0] == "5"  # beach, swimsuit, sunset
    assert similar.similar_images(index, "4", "characters", 0, 10)["state"] == "no_characters"
    assert similar.similar_images(index, "21", "content", 0, 10)["state"] == "no_tags"   # just Beach (and a rating)
    assert similar.similar_images(index, "99", "content", 0, 10)["state"] == "nothing"


def test_galleries(index):
    assert similar.similar_galleries(index, "10", "content", 0, 10)["ids"][0] in ("30", "70", "90")
    r = similar.similar_galleries(index, "10", "characters", 0, 10)
    assert r["ids"][0] in ("20", "70") and "10" not in r["ids"] and r["analysed"] == 2
    # A gallery known only by its own tags is found, and finds others.
    assert "90" in similar.similar_galleries(index, "30", "content", 0, 10)["ids"]
    assert set(similar.similar_galleries(index, "90", "content", 0, 10)["ids"][:3]) == {"10", "30", "70"}


def test_a_gallery_page_uses_its_tags_as_they_are_now(index, monkeypatch):
    # Gallery 30's one page shows no character: nothing like it by characters...
    assert similar.similar_galleries(index, "30", "characters", 0, 10)["state"] == "no_characters"
    # ... until Rem is put on it by hand, after the index was built.
    monkeypatch.setitem(OWN, "30", ([], ["500"]))
    assert similar.similar_galleries(index, "30", "characters", 0, 10)["state"] == "no_characters"  # (kept a little)
    monkeypatch.setattr(similar, "_live", {})
    r = similar.similar_galleries(index, "30", "characters", 0, 10)
    assert r["state"] == "ok" and {"10", "20", "70"} <= set(r["ids"])


def test_an_image_analysed_or_tagged_after_the_build_still_finds_others(index):
    db.put_predictions(MODEL, [("9", "fp", tags(["rem"], ["kitchen", "maid", "apron"]))])
    PREDICTED["9"] = ("95", [], [])
    try:
        assert set(similar.similar_images(index, "9", "content", 0, 10)["ids"][:4]) == {"1", "2", "4", "20"}
    finally:
        del PREDICTED["9"]


def test_the_index_is_saved_and_rebuilt_when_stale(index, monkeypatch):
    first = similar._newest()
    assert first is not None and (first / "meta.json").exists() and not (first / "work").exists()
    assert not (similar.INDEX_HOME / "building").exists()
    monkeypatch.setattr(similar, "_index", None)
    ix = similar.index()  # (from the files, read from disk as needed)
    assert isinstance(ix.spaces["content"].post_img, np.memmap)
    assert ix.meta["images"] == 10 and ix.meta["galleries"] == 9
    assert not similar.stale(ix, index)
    assert similar.stale(ix, index, model="another-model")
    ix.meta["built"] -= similar.REBUILD_SECONDS + 1
    assert not similar.stale(ix, index)  # a day old, but nothing changed
    db.put_predictions(MODEL, [("100", "fp", tags([], ["x"]))])
    assert similar.stale(ix, index)
    ix.meta["built"] -= similar.REBUILD_ANYWAY
    assert similar.stale(ix)              # a week old: anyway
    # Galleries are looked up in Stash once (those read with their tags not at all).
    before = index.looked_up
    PREDICTED["100"] = ("99", [], ["x"])
    try:
        similar.rebuild(index)
    finally:
        del PREDICTED["100"]
    assert index.looked_up == before + 1
    assert similar._newest() != first and similar.index().meta["images"] == 11


def test_routes_and_the_images_view(index, monkeypatch):
    monkeypatch.setattr("app.main.stash", lambda: index)
    monkeypatch.setattr(images, "cards_of", lambda client, i, s=None: [{"id": x, "score": y} for x, y in zip(i, s or [])])
    monkeypatch.setattr(library, "cards_of", lambda client, i, s=None: [{"id": x, "score": y} for x, y in zip(i, s or [])])
    api = TestClient(app)
    r = api.get("/api/similar/image/1?by=characters&limit=5").json()
    assert r["state"] == "ok" and r["items"][0]["id"] in ("3", "20") and r["index"]["images"] == 10
    r = api.get("/api/similar/gallery/10?by=content").json()
    assert r["items"] and r["analysed"] == 2
    assert api.get("/api/similar/image/1?by=nonsense").status_code == 400
    assert api.get("/api/similar/status").json()["index"]["galleries"] == 9
    page = api.get("/api/library/images?similar=4&by=content").json()
    assert page["state"] == "ok" and page["items"][0]["id"] in ("1", "20")
    assert api.get("/api/library/images/count?similar=4&by=content").json()["count"] == len(similar.similar_images(index, "4", "content", 0, 600)["ids"])


def test_the_galleries_view_lists_galleries_like_one(index, monkeypatch):
    monkeypatch.setattr("app.main.stash", lambda: index)
    monkeypatch.setattr(library, "cards_of", lambda client, i, s=None: [{"id": x, "score": y} for x, y in zip(i, s or [])])
    api = TestClient(app)
    whole = similar.similar_galleries(index, "10", "characters", 0, 600)
    page = api.get("/api/library/galleries?similar=10&by=characters&per_page=30").json()
    assert page["state"] == "ok" and page["similar_to"]["id"] == "10"
    assert [g["id"] for g in page["items"]] == whole["ids"] and page["count"] == whole["count"] and page["pages"] == 1
    assert api.get("/api/library/galleries?similar=10&by=content&page=9").json()["page"] == 1  # (past the end)
    assert api.get("/api/library/galleries?similar=10&by=nonsense").status_code == 400
    assert api.get("/api/library/galleries?similar=99999&by=content").json()["state"] == "nothing"


def results(client):
    return {(i, k): (r["ids"], r["scores"]) for i in ("1", "3", "4", "20", "6")
            for k in similar.KINDS for r in [similar.similar_images(client, i, k, 0, 20)]} | {
           (g, k): (r["ids"], r["scores"]) for g in ("10", "30", "90")
           for k in similar.KINDS for r in [similar.similar_galleries(client, g, k, 0, 20)]}


def test_a_build_in_many_small_passes_gives_the_same_index(index, monkeypatch):
    whole = results(index)
    monkeypatch.setattr(similar, "BUILD_CHUNK", 3)   # (a few entries read at a time...)
    monkeypatch.setattr(similar, "BUILD_BLOCK", 4)   # (... and a few tags' worth put in place each pass)
    similar.rebuild(index)
    assert similar.status()["state"] == "idle", similar.status()
    assert results(index) == whole


def test_an_index_saved_before_0_8_is_used_until_the_first_new_build(index, monkeypatch):
    ix = similar.index()
    arrays = {n: np.array(getattr(ix, n)) for n in similar.Index.ARRAYS}  # (copies: nothing left mapping the files)
    arrays["meta"] = np.frombuffer(json.dumps(ix.meta).encode(), dtype=np.uint8)
    for k, s in ix.spaces.items():
        arrays[f"{k}_vocab"] = np.frombuffer(json.dumps(s.vocab).encode(), dtype=np.uint8)
        arrays.update({f"{k}_{f}": np.array(getattr(s, f)) for f in similar.Index.SPACE_ARRAYS})
    whole = results(index)
    np.savez(similar.LEGACY_PATH, **arrays)
    similar._index = None  # (not monkeypatch: it would keep the old index, and its files, open)
    del ix, s
    import gc
    gc.collect()
    import shutil
    shutil.rmtree(similar.INDEX_HOME)
    old = similar.index()
    assert old.folder is None and results(index) == whole  # (the old file, as it was)
    assert similar.stale(old, index)  # (and replaced at the first check)
    similar.rebuild(index)
    assert similar.index().folder is not None and not similar.LEGACY_PATH.exists()
