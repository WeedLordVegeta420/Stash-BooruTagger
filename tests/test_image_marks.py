"""An image's rating and O count in the reader (/api/library/image/...), and the O counter setting."""
from fastapi.testclient import TestClient

from app import main
from app.stash import StashClient


class Client:
    """Stash's image rating and O counter, kept in a dict; the real client's methods talk to it."""
    image_marks = StashClient.image_marks
    change_o = StashClient.change_o
    set_rating = StashClient.set_rating
    gallery_o_counts = StashClient.gallery_o_counts
    galleries_o_totals = StashClient.galleries_o_totals

    def __init__(self):
        self.images = {"1": {"id": "1", "rating100": None, "o_counter": 2},
                       "2": {"id": "2", "rating100": None, "o_counter": 0},
                       "3": {"id": "3", "rating100": None, "o_counter": 5}}
        self.galleries = {"10": ["1", "2", "3"], "11": ["2"]}

    def gql(self, query, v=None):
        if "findImages(" in query:  # galleries' images with an O count
            assert v["g"] and "o_counter: {value: 0, modifier: GREATER_THAN}" in query
            ids = {i for g in v["g"] for i in self.galleries.get(g, [])}
            return {"findImages": {"images": [
                {**self.images[i], "galleries": [{"id": g} for g, imgs in self.galleries.items() if i in imgs]}
                for i in sorted(ids) if self.images[i]["o_counter"] > 0]}}
        if "findImage(" in query:
            return {"findImage": self.images.get(v["id"])}
        for op, step in (("imageIncrementO", 1), ("imageDecrementO", -1)):
            if op in query:
                img = self.images[v["id"]]
                img["o_counter"] = max(0, img["o_counter"] + step)
                return {op: img["o_counter"]}
        if "bulkImageUpdate" in query:
            for i in v["i"]["ids"]:
                self.images[i]["rating100"] = v["i"]["rating100"]
            return {"bulkImageUpdate": []}
        if "imageUpdate" in query:
            self.images[v["i"]["id"]]["rating100"] = v["i"]["rating100"]
            return {"imageUpdate": {}}
        raise AssertionError(query)


def test_rating_and_o_count_are_read_and_saved_in_stash(monkeypatch):
    client = Client()
    monkeypatch.setattr(main, "stash", lambda: client)
    api = TestClient(main.app)
    assert api.get("/api/library/image/1/marks").json() == {"id": "1", "rating100": None, "favorite": False, "o_counter": 2}
    assert api.post("/api/library/image/1/rating", json={"rating100": 80}).json()["rating100"] == 80
    assert api.post("/api/library/image/1/rating", json={"rating100": None}).json()["rating100"] is None
    assert api.post("/api/library/image/1/rating", json={"rating100": 120}).status_code == 400
    assert api.post("/api/library/image/1/o", json={}).json()["o_counter"] == 3
    assert api.post("/api/library/image/1/o", json={"up": False}).json()["o_counter"] == 2  # Undo
    assert api.get("/api/library/image/9/marks").status_code == 404


def test_with_the_o_counter_off_it_is_neither_shown_nor_changed(monkeypatch, settings):
    client = Client()
    monkeypatch.setattr(main, "stash", lambda: client)
    settings(o_counter=False)
    api = TestClient(main.app)
    assert api.get("/api/library/image/1/marks").json() == {"id": "1", "rating100": None, "favorite": False}
    assert api.post("/api/library/image/1/o", json={}).status_code == 403
    assert client.images["1"]["o_counter"] == 2
    assert "o_counter" not in api.post("/api/library/image/1/rating", json={"rating100": 40}).json()


def test_a_gallerys_o_counts_and_their_total(monkeypatch, settings):
    client = Client()
    monkeypatch.setattr(main, "stash", lambda: client)
    api = TestClient(main.app)
    assert api.get("/api/library/gallery/10/o").json() == {"total": 7, "images": {"1": 2, "3": 5}}
    assert api.get("/api/library/gallery/11/o").json() == {"total": 0, "images": {}}
    settings(o_counter=False)
    assert api.get("/api/library/gallery/10/o").status_code == 403


def test_gallery_cards_get_their_o_totals_when_the_o_counter_is_on(settings):
    from app import library
    client = Client()
    client.galleries["12"] = ["1"]  # image 1 is in galleries 10 and 12
    cards = library.with_o(client, [{"id": "10"}, {"id": "11"}, {"id": "12"}])
    assert [c["o"] for c in cards] == [7, 0, 2]
    settings(o_counter=False)
    assert library.with_o(client, [{"id": "10"}]) == [{"id": "10"}]
