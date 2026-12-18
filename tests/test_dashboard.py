"""The dashboard: tagging progress three ways, the waiting work on the other pages, and the move of
the Tagging page from / to /tagging."""
from fastapi.testclient import TestClient

from app import config, dashboard
from app.main import app

from conftest import make_image


def library(stash):
    blue = stash.add_tag("Blue Sky")
    marker = stash.add_tag("BooruTagged")
    stash.images.update({im["id"]: im for im in (
        make_image(1, tags=[blue, marker]), make_image(2, tags=[blue]), make_image(3), make_image(4))})
    stash.images["2"]["organized"] = True
    return marker


def test_progress_counts_images_done_three_ways(stash):
    library(stash)
    config.save_settings({"marker_tag": "BooruTagged"})
    api = TestClient(app)
    got = {m: api.get(f"/api/dashboard/progress?measure={m}").json() for m in ("tagged", "organized", "marker")}
    assert {m: (p["done"], p["todo"], p["total"]) for m, p in got.items()} == {
        "tagged": (2, 2, 4), "organized": (1, 3, 4), "marker": (1, 3, 4)}
    # Its links open the images still to do.
    assert got["organized"]["todo_mode"] == "unorganized"


def test_marker_progress_needs_a_marker_tag_and_counts_none_before_it_exists(stash):
    library(stash)
    api = TestClient(app)
    r = api.get("/api/dashboard/progress?measure=marker")
    assert r.status_code == 400 and "marker tag" in r.json()["detail"]
    config.save_settings({"marker_tag": "Not Created Yet"})
    p = api.get("/api/dashboard/progress?measure=marker").json()
    assert (p["done"], p["todo"]) == (0, 4)
    assert api.get("/api/dashboard/progress?measure=bogus").status_code == 400


def test_image_counts_are_kept_a_few_minutes_unless_refreshed(stash):
    library(stash)
    api = TestClient(app)
    assert api.get("/api/dashboard/progress").json()["done"] == 2
    stash.images["3"]["tag_ids"] = [next(iter(stash.tags))]
    assert api.get("/api/dashboard/progress").json()["done"] == 2  # counted a moment ago
    assert api.get("/api/dashboard/progress?refresh=1").json()["done"] == 3


def test_every_card_counts_on_an_empty_library(stash):
    api = TestClient(app)
    got = {c: api.get(f"/api/dashboard/todo/{c}").json() for c in dashboard.TODO}
    assert got["review"] == {"images": 0, "jobs": 0}
    assert got["missing"]["missing"] == 0
    assert got["details"]["tag"]["entries"] == 0
    assert got["hierarchy"]["parents"] == got["hierarchy"]["groups"] == 0
    assert got["duplicates"]["tag"] == {"groups": 0, "likely": 0}
    assert got["accuracy"]["recommendations"] == 0
    assert api.get("/api/dashboard/todo/nope").status_code == 404


def test_details_card_leaves_out_skipped_entries(stash):
    stash.add_tag("Blue Sky")
    skipped = stash.add_tag("Red Sky")
    TestClient(app).post("/api/details/skip", json={"kind": "tag", "id": skipped, "skipped": True})
    d = TestClient(app).get("/api/dashboard/todo/details").json()["tag"]
    assert d["entries"] == 1 and d["no_text"] == 1


def test_the_library_is_the_homepage_and_old_tagging_links_still_work(stash):
    api = TestClient(app)
    assert "dashboard.js" in api.get("/tools").text  # the tools' overview
    assert api.get("/", follow_redirects=False).headers["location"] == "/library/dashboard"
    config.save_settings({**config.get_settings().__dict__, "library_dashboard": False})
    assert api.get("/", follow_redirects=False).headers["location"] == "/library"
    assert api.get("/api/app").json()["library_dashboard"] is False
    assert "app.js" in api.get("/tagging").text
    r = api.get("/?mode=review&job=5", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/tagging?mode=review&job=5"
    assert api.get("/?image=12", follow_redirects=False).headers["location"] == "/tagging?image=12"
    assert api.get("/?settings=1", follow_redirects=False).headers["location"] == "/settings"


def test_the_slow_cards_are_kept_until_refreshed_or_a_tag_changes(stash, monkeypatch):
    monkeypatch.setattr(dashboard, "CARD_SECONDS", 600)
    stash.add_tag("Blue Sky")
    api = TestClient(app)
    asked = []
    real = stash.gql
    monkeypatch.setattr(stash, "gql", lambda q, v=None: (asked.append(q), real(q, v))[1])
    assert api.get("/api/dashboard/todo/details").json()["tag"]["entries"] == 1
    n = len(asked)
    stash.add_tag("Red Sky")  # (straight into the fake Stash: unseen)
    assert api.get("/api/dashboard/todo/details").json()["tag"]["entries"] == 1  # kept: Stash not asked
    assert len(asked) == n
    assert api.get("/api/dashboard/todo/details?refresh=1").json()["tag"]["entries"] == 2
    stash.add_tag("Green Sky")
    stash.create_tag("Gold Sky")  # the app changing a tag: counted again
    assert api.get("/api/dashboard/todo/details").json()["tag"]["entries"] == 4
    assert api.get("/api/dashboard/todo/review").json() == {"images": 0, "jobs": 0}  # (quick ones: always)


def test_the_tag_list_is_shared_a_moment_and_not_after_a_tag_changes(stash, monkeypatch):
    from app import stash as stash_module
    monkeypatch.setattr(stash_module, "TAGS_SECONDS", 60)
    a = stash.add_tag("Blue Sky")
    first = stash.tags_with_links()
    first[0]["parents"].append("x")  # (each caller gets its own copy)
    stash.add_tag("Red Sky")  # unseen by the shared list...
    assert [t["name"] for t in stash.tags_with_links()] == ["Blue Sky"]
    assert stash.tags_with_links()[0]["parents"] == []
    stash.create_tag("Gold Sky")  # ...until the app changes a tag
    assert {t["name"] for t in stash.tags_with_links()} == {"Blue Sky", "Red Sky", "Gold Sky"}
    assert a
