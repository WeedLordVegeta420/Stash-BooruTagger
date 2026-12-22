"""Saved filters (app/savedfilters.py): Dashboard shelves and the lists' ★ Saved menu."""
from fastapi.testclient import TestClient

from app import main

api = TestClient(main.app)


def new(kind="galleries", name="Unread favorites", query="?favorites=true&status=unread&sort=added&page=3", **extra):
    return api.post("/api/saved-filters", json={"kind": kind, "name": name, "query": query, **extra})


def test_save_list_and_open():
    r = new()
    assert r.status_code == 200
    f = r.json()
    assert f["query"] == "favorites=true&status=unread&sort=added"        # (no page number)
    assert f["href"] == "/library?favorites=true&status=unread&sort=added" and f["shown"]
    new(kind="images", name="Liked", query="favorites=true&similar=5&by=content")
    assert [x["name"] for x in api.get("/api/saved-filters").json()] == ["Unread favorites", "Liked"]
    images = api.get("/api/saved-filters?kind=images").json()
    assert len(images) == 1 and images[0]["query"] == "favorites=true"  # (a "like this one" list isn't kept)
    assert images[0]["href"] == "/library/images?favorites=true"


def test_names_and_kinds_are_checked():
    assert new(name="  ").status_code == 400
    assert new(kind="tags").status_code == 400
    assert new(kind="collections", name="Unread").json()["href"].startswith("/library/collections?")
    assert new(name="x" * 200).json()["name"] == "x" * 80


def test_rename_update_hide_move_delete_and_undo():
    a, b, c = (new(name=n).json() for n in ("A", "B", "C"))
    r = api.patch(f"/api/saved-filters/{a['id']}", json={"name": "A2", "query": "sort=random&seed=4&page=2", "shown": False}).json()
    assert (r["name"], r["query"], r["shown"]) == ("A2", "sort=random", False)           # (Random reshuffles)
    # Moving goes among the shelves shown (A is hidden): C up past B.
    order = api.post(f"/api/saved-filters/{c['id']}/move?delta=-1").json()
    assert [x["name"] for x in order if x["shown"]] == ["C", "B"]
    assert api.post(f"/api/saved-filters/{c['id']}/move?delta=-1").json()[1]["name"] == "C"  # (already first shown)
    assert api.post(f"/api/saved-filters/{a['id']}/move?delta=1").status_code == 404         # (not on the Dashboard)
    gone = api.delete(f"/api/saved-filters/{b['id']}").json()
    assert [x["name"] for x in api.get("/api/saved-filters").json()] == ["A2", "C"]
    # Undo: back where it was.
    new(name=gone["name"], query=gone["query"], position=gone["position"])
    assert [x["name"] for x in api.get("/api/saved-filters").json() if x["shown"]] == ["C", "B"]
    assert api.delete(f"/api/saved-filters/{b['id']}").status_code == 404
    assert api.patch("/api/saved-filters/999", json={"name": "x"}).status_code == 404
