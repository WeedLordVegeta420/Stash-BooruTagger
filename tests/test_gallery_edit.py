"""Editing a gallery on its page (library.edit_gallery and its route): only the fields sent change,
new tags, performers and studios are made first, and the cover is set or given back to Stash."""
import pytest
from fastapi.testclient import TestClient

from app import library
from app import main as main_module
from app.main import app

from test_library import Galleries, gallery


class Editable(Galleries):
    """The gallery stand-in, plus the tags, performers and studios to find or make."""

    def __init__(self):
        super().__init__([{**gallery("1", r"Z:\a.zip"), "urls": [], "details": None, "date": None}])
        self.tags = {"blue sky": {"id": "t1", "name": "Blue Sky"}}
        self.performers = {"rem": {"id": "p1", "name": "Rem"}}
        self.studios = [{"id": "s1", "name": "Wallaby", "aliases": ["Studio Wallaby"]}]
        self.made, self.covers = [], []

    def lookup_tag(self, name):
        return self.tags.get(name.lower())

    def create_tag(self, name):
        tag = self.tags[name.lower()] = {"id": f"t{len(self.tags) + 1}", "name": name}
        self.made.append(("tag", name))
        return tag

    def lookup_performer(self, name):
        return self.performers.get(name.lower())

    def create_performer(self, name):
        perf = self.performers[name.lower()] = {"id": f"p{len(self.performers) + 1}", "name": name}
        self.made.append(("performer", name))
        return perf

    def gql(self, query, variables=None):
        v = variables or {}
        if "findStudios" in query:
            return {"findStudios": {"studios": self.studios}}
        if "studioCreate" in query:
            self.studios.append({"id": f"s{len(self.studios) + 1}", "name": v["i"]["name"], "aliases": []})
            self.made.append(("studio", v["i"]["name"]))
            return {"studioCreate": {"id": self.studios[-1]["id"]}}
        if "setGalleryCover" in query or "resetGalleryCover" in query:
            self.covers.append(v["i"].get("cover_image_id", ""))
            return {}
        return super().gql(query, variables)


def test_only_the_fields_given_change():
    client = Editable()
    assert library.edit_gallery(client, "1", {"title": "  A Title ", "date": "2024-05-01"}) == {}
    assert client.updates == [{"id": "1", "title": "A Title", "date": "2024-05-01"}]
    assert client.covers == [] and client.made == []


def test_cleared_fields_are_sent_empty():
    client = Editable()
    library.edit_gallery(client, "1", {"title": "", "date": "", "details": "   ", "urls": [], "studio": None,
                                       "performers": [], "tags": []})
    assert client.updates == [{"id": "1", "title": "", "date": None, "details": None, "urls": [],
                               "studio_id": None, "performer_ids": [], "tag_ids": []}]


def test_new_entries_are_found_by_name_or_made_first():
    client = Editable()
    made = library.edit_gallery(client, "1", {
        "studio": {"name": "studio wallaby"},                      # an alias of a studio: found
        "performers": [{"id": "p1"}, {"name": "Ram"}],               # one new
        "tags": [{"name": "blue  sky"}, {"name": "Cum on Back"}, {"id": "t1"}],  # found, new, and t1 again
    })
    assert client.made == [("performer", "Ram"), ("tag", "Cum on Back")]
    assert made == {"performers": [{"id": "p2", "name": "Ram"}], "tags": [{"id": "t2", "name": "Cum on Back"}]}
    assert client.updates == [{"id": "1", "studio_id": "s1", "performer_ids": ["p1", "p2"], "tag_ids": ["t1", "t2"]}]


def test_a_new_studio_is_made():
    client = Editable()
    made = library.edit_gallery(client, "1", {"studio": {"name": "Brand New"}})
    assert made == {"studios": [{"id": "s2", "name": "Brand New"}]}
    assert client.updates == [{"id": "1", "studio_id": "s2"}]


def test_urls_are_trimmed_and_kept_once():
    client = Editable()
    library.edit_gallery(client, "1", {"urls": [" https://a.example/1 ", "", "https://a.example/1", "https://b.example"]})
    assert client.updates[0]["urls"] == ["https://a.example/1", "https://b.example"]


def test_the_cover_is_set_or_given_back_to_stash_without_a_gallery_update():
    client = Editable()
    library.edit_gallery(client, "1", {"cover": "i7"})
    library.edit_gallery(client, "1", {"cover": ""})
    assert client.covers == ["i7", ""] and client.updates == []


@pytest.mark.parametrize("date", ["2024", "2024-05", "2024-05-01"])
def test_dates_can_be_partial(date):
    client = Editable()
    library.edit_gallery(client, "1", {"date": date})
    assert client.updates[0]["date"] == date


def test_a_bad_date_or_a_missing_gallery_writes_nothing():
    client = Editable()
    with pytest.raises(ValueError):
        library.edit_gallery(client, "1", {"date": "05/01/2024", "tags": [{"name": "New One"}]})
    with pytest.raises(LookupError):
        library.edit_gallery(client, "9", {"title": "x"})
    assert client.updates == [] and client.made == []


def test_the_route_sends_only_what_the_form_changed(stash, monkeypatch):
    client = Editable()
    monkeypatch.setattr(main_module, "stash", lambda: client)
    monkeypatch.setattr(main_module, "_gallery_or_404", lambda gid: {"id": gid})
    api = TestClient(app)
    r = api.post("/api/library/gallery/1/edit", json={"studio": None, "tags": [{"name": "Night"}]})
    assert r.status_code == 200 and r.json()["made"] == {"tags": [{"id": "t2", "name": "Night"}]}
    assert client.updates == [{"id": "1", "studio_id": None, "tag_ids": ["t2"]}]
    assert api.post("/api/library/gallery/1/edit", json={"date": "soon"}).status_code == 400
    assert api.post("/api/library/gallery/9/edit", json={"title": "x"}).status_code == 404
