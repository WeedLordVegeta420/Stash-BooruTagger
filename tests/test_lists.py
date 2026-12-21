"""The app's lists of galleries (app/lists.py): series, collections and Want to Read."""
import pytest
from fastapi.testclient import TestClient

from app import library, lists, main


def test_a_series_keeps_its_order_and_its_galleries_are_in_one_series():
    a = lists.create("series", "  Fate   Doujins ")
    assert a["name"] == "Fate Doujins" and a["ordered"]
    with pytest.raises(lists.ListError):
        lists.create("series", "fate doujins")          # names are one per kind, case aside
    assert lists.add(a["id"], ["3", "1", "2"]) == ["3", "1", "2"]
    assert lists.add(a["id"], ["4"], at=1) == ["3", "4", "1", "2"]
    assert lists.add(a["id"], ["2"], at=0) == ["2", "3", "4", "1"]   # one already there moves
    b = lists.create("series", "Other")
    lists.add(b["id"], ["4", "9"])
    assert lists.item_ids(a["id"]) == ["2", "3", "1"]                # 4 left the first series
    s = lists.series_of("3")
    assert (s["name"], s["part"], s["parts"], s["prev"], s["next"]) == ("Fate Doujins", 2, 3, "2", "1")
    assert lists.series_of("77") is None
    assert lists.series_ids() == {"2": (a["id"], 1), "3": (a["id"], 2), "1": (a["id"], 3),
                                  "4": (b["id"], 1), "9": (b["id"], 2)}


def test_reorder_remove_cover_and_delete():
    s = lists.create("series", "S")
    lists.add(s["id"], ["1", "2", "3"])
    assert lists.reorder(s["id"], ["3", "1"]) == ["3", "1", "2"]
    lists.update(s["id"], cover_id="2", description="About")
    with pytest.raises(lists.ListError):
        lists.update(s["id"], cover_id="99")
    assert lists.remove(s["id"], ["2"]) == ["3", "1"]
    assert lists.get(s["id"])["cover_id"] is None                    # its cover left with it
    assert lists.prune(s["id"], {"1"}) == ["1"]
    lists.update(s["id"], ordered=False)
    assert lists.get(s["id"])["ordered"]                             # a series is always ordered
    c = lists.create("collection", "Mixed", ordered=False)
    assert not c["ordered"] and lists.update(c["id"], ordered=True)["ordered"]
    lists.delete(s["id"])
    assert lists.get(s["id"]) is None and lists.item_ids(s["id"]) == []
    assert lists.search("series", "") == [] and lists.search("collection", "mix") == [{"id": str(c["id"]), "name": "Mixed"}]
    with pytest.raises(lists.ListError):
        lists.create("folder", "X")


def _cards(client, ids, scores=None):
    marks = library.progress(ids)
    return [{"id": i, "name": f"Gallery {i}", "pages": 10, "cover_id": f"c{i}", "progress": marks.get(i)} for i in ids if i != "gone"]


def test_the_api_lists_a_series_and_a_gallerys_place(monkeypatch):
    monkeypatch.setattr(main, "stash", lambda: None)
    monkeypatch.setattr(library, "cards_of", _cards)
    monkeypatch.setattr(library, "progress", lambda ids: {"1": {"finished": True, "page": 9, "pages": 10}} if "1" in ids else {})
    api = TestClient(main.app)
    made = api.post("/api/lists", json={"kind": "series", "name": "Saga", "gallery_ids": ["1", "2", "gone", "3"]}).json()
    sid = made["id"]
    assert [c["id"] for c in made["items"]] == ["1", "2", "3"] and made["count"] == 3   # a deleted one drops out
    assert lists.item_ids(sid) == ["1", "2", "3"]
    assert made["continue"]["id"] == "2" and made["finished"] == 1
    got = api.get("/api/library/gallery/3/series").json()
    assert (got["part"], got["parts"], got["prev"]["id"], got["next"]) == (3, 3, "2", None)
    assert got["first_unread"] == {"id": "2", "part": 2}
    r = api.post(f"/api/lists/{sid}/edit", json={"name": "Saga!", "order": ["3", "1"], "cover_id": "3"}).json()
    assert [c["id"] for c in r["items"]] == ["3", "1"] and r["name"] == "Saga!" and r["cover_gallery"] == "3"
    assert api.post("/api/lists", json={"kind": "series", "name": "saga!"}).status_code == 400
    assert [x["name"] for x in api.get("/api/lists", params={"kind": "series"}).json()] == ["Saga!"]
    assert api.delete(f"/api/lists/{sid}").json() == {"ok": True}
    assert api.get(f"/api/lists/{sid}").status_code == 404
    assert api.get("/api/library/gallery/3/series").json() is None


def test_want_to_read_is_one_queue_that_finished_galleries_leave(settings, monkeypatch):
    assert lists.want_id() is None and lists.want_ids() == []
    api = TestClient(main.app)
    monkeypatch.setattr(main, "stash", lambda: None)
    assert api.post("/api/want/add", json={"gallery_ids": ["5", "6", "7"]}).json() == {"ids": ["5", "6", "7"]}
    assert api.post("/api/want/add", json={"gallery_ids": ["7"], "at": 0}).json()["ids"] == ["7", "5", "6"]
    assert api.post("/api/want/order", json={"gallery_ids": ["6", "7"]}).json()["ids"] == ["6", "7"]   # 5 left out: off
    assert api.post("/api/want/remove", json={"gallery_ids": ["6"]}).json()["ids"] == ["7"]
    wid = lists.want_id()
    lists.on_finished(["7"])
    assert lists.want_ids() == []
    settings(want_remove_finished=False)
    lists.add(wid, ["8"])
    lists.on_finished(["8"])
    assert lists.want_ids() == ["8"]
    # A series' unfinished parts join at the end, in order.
    s = lists.create("series", "Saga")
    lists.add(s["id"], ["1", "2", "3", "8"])
    monkeypatch.setattr(library, "progress", lambda ids: {"1": {"finished": True}})
    assert api.post(f"/api/want/series/{s['id']}").json() == {"added": ["2", "3"], "ids": ["8", "2", "3"]}
    assert api.post("/api/want/series/999").status_code == 404
    assert lists.want_id() == wid                                   # still the one queue


def test_collections_ordered_or_not_and_the_galleries_filter(monkeypatch):
    api = TestClient(main.app)
    monkeypatch.setattr(main, "stash", lambda: None)
    monkeypatch.setattr(library, "cards_of", _cards)
    monkeypatch.setattr(library, "progress", lambda ids: {"2": {"finished": True}} if "2" in ids else {})
    c = api.post("/api/lists", json={"kind": "collection", "name": "Shelf", "ordered": False,
                                     "gallery_ids": ["1", "2", "3"]}).json()
    assert not c["ordered"] and [g["id"] for g in c["items"]] == ["1", "2", "3"]
    # A gallery is in any number of collections (unlike series).
    other = lists.create("collection", "Other", ordered=True)
    lists.add(other["id"], ["2"])
    assert lists.item_ids(c["id"]) == ["1", "2", "3"]
    assert [x["name"] for x in api.get("/api/library/gallery/2/collections").json()] == ["Other", "Shelf"]
    # Adding with skip_existing leaves those already in it where they are.
    api.post(f"/api/lists/{c['id']}/add?items=false", json={"gallery_ids": ["1", "4"], "skip_existing": True})
    assert lists.item_ids(c["id"]) == ["1", "2", "3", "4"]
    # items=false: only its size, progress and cover.
    lean = api.get(f"/api/lists/{c['id']}?items=false").json()
    assert lean["items"] is None and (lean["count"], lean["read"], lean["finished"], lean["cover_gallery"]) == (4, 1, 1, "1")
    # The order can be switched on; a series can't be made unordered.
    assert api.post(f"/api/lists/{c['id']}/edit", json={"ordered": True}).json()["ordered"]
    s = lists.create("series", "S", ordered=False)
    assert s["ordered"] and lists.update(s["id"], ordered=False)["ordered"]
    assert [x["name"] for x in api.get("/api/lists/search?kind=collection&q=sh").json()] == ["Shelf"]
    # The Galleries list, only those in a collection (as a collection's page lists them).
    monkeypatch.setattr(library, "_all_ids", lambda client, q: ["4", "3", "2", "1", "9"])
    monkeypatch.setattr(library, "_by_ids", lambda client, ids: [{"id": i} for i in ids])
    monkeypatch.setattr(library, "summary", lambda g, mark: {"id": g["id"]})
    monkeypatch.setattr(library, "with_o", lambda client, cards: cards)
    got = library.galleries(None, {"collection": other["id"]})
    assert [g["id"] for g in got["items"]] == ["2"]
    got = library.galleries(None, {"collection": c["id"]})
    assert [g["id"] for g in got["items"]] == ["4", "3", "2", "1"] and got["count"] == 4


def test_galleries_asked_for_twice_go_to_stash_once():
    asked = []

    class Stash:
        def gql(self, query, variables):
            asked.append(variables["i"])
            return {"findGalleries": {"galleries": [{"id": i} for i in variables["i"]]}}

    assert [g["id"] for g in library._by_ids(Stash(), ["5", "3", "5"])] == ["5", "3", "5"]
    assert asked == [["5", "3"]]


def test_on_deck_is_each_started_series_next_part(monkeypatch):
    a = lists.create("series", "Read lately")
    lists.add(a["id"], ["1", "2", "3", "4"])
    b = lists.create("series", "Read before")
    lists.add(b["id"], ["11", "12"])
    c = lists.create("series", "Partway")       # its next part is partway: Continue reading has it
    lists.add(c["id"], ["21", "22"])
    d = lists.create("series", "Done")          # all read
    lists.add(d["id"], ["31", "32"])
    e = lists.create("series", "Only started")  # nothing finished yet
    lists.add(e["id"], ["41", "42"])
    lists.create("series", "Untouched")
    marks = {"1": {"finished": True, "last_read": 10}, "3": {"finished": True, "last_read": 50},   # 2 skipped, 3 read: next is 4
             "11": {"finished": True, "last_read": 20},
             "21": {"finished": True, "last_read": 30}, "22": {"finished": False, "last_read": 40},
             "31": {"finished": True, "last_read": 5}, "32": {"finished": True, "last_read": 6},
             "41": {"finished": False, "last_read": 60}}
    monkeypatch.setattr(library, "progress", lambda ids: {g: m for g, m in marks.items() if g in ids})
    monkeypatch.setattr(library, "cards_of", lambda client, ids: [{"id": g, "name": f"G{g}"} for g in ids])
    got = lists.on_deck(None)
    assert [(x["id"], x["deck"]["series"]["name"], x["deck"]["part"], x["deck"]["parts"]) for x in got["items"]] == [
        ("4", "Read lately", 4, 4), ("12", "Read before", 2, 2)]
    assert got["count"] == 2
