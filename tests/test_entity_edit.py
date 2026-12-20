"""Editing a studio, performer or tag on its page (app/entityedit.py): only the fields sent change,
checks come before anything is made, new tags and parent studios are made, pictures are set or cleared."""
import threading

import pytest
from fastapi.testclient import TestClient

from app import entityedit
from app import main as main_module
from app.main import app

PNG = "data:image/png;base64,iVBORw0KGgo="


class Entries:
    """Stash's studios, performers and tags, as far as the Edit form needs them."""

    def __init__(self):
        self.found = {"findStudio": {"7": "Wallaby"}, "findPerformer": {"3": "Rem"}, "findTag": {"5": "Blue Sky", "6": "Sky"}}
        self.tags = {"sky": {"id": "6", "name": "Sky"}}
        self.studios = [{"id": "8", "name": "Parent Co", "aliases": []}]
        self.updates, self.made = [], []
        self._tags_lock = threading.Lock()
        self._tag_index = self._perf_index = "stale"

    def lookup_tag(self, name):
        return self.tags.get(name.lower())

    def create_tag(self, name):
        self.made.append(name)
        tag = self.tags[name.lower()] = {"id": f"n{len(self.made)}", "name": name}
        return tag

    def gql(self, query, variables=None):
        v = variables or {}
        for op, known in self.found.items():
            if f"{op}(" in query:
                return {op: {"id": v["id"], "name": known[v["id"]]} if v["id"] in known else None}
        if "findStudios" in query:
            return {"findStudios": {"studios": self.studios}}
        if "studioCreate" in query:
            self.studios.append({"id": "9", "name": v["i"]["name"], "aliases": []})
            self.made.append(v["i"]["name"])
            return {"studioCreate": {"id": "9"}}
        op = query.split("{")[1].split("(")[0].strip()
        self.updates.append((op, v["i"]))
        return {op: {"id": v["i"]["id"]}}


def test_a_performer_s_fields_are_cleaned_and_only_those_sent_change():
    c = Entries()
    made = entityedit.edit(c, "performer", "3", {
        "name": "  Rem  ", "aliases": ["rem", "Lem", " Lem ", ""], "gender": "FEMALE", "birthdate": "2000-02-02",
        "height_cm": "154", "country": "", "urls": [" https://x.example/a ", "https://x.example/a"]})
    assert made == {}
    assert c.updates == [("performerUpdate", {"id": "3", "name": "Rem", "alias_list": ["Lem"], "gender": "FEMALE",
                                              "birthdate": "2000-02-02", "height_cm": 154, "country": None,
                                              "urls": ["https://x.example/a"]})]
    assert c._perf_index is None  # (names changed: read again)


def test_aliases_alone_leave_out_the_current_name():
    c = Entries()
    entityedit.edit(c, "tag", "5", {"aliases": ["blue sky", "Azure"]})
    assert c.updates == [("tagUpdate", {"id": "5", "aliases": ["Azure"]})]


def test_a_studio_gets_a_new_parent_and_new_tags():
    c = Entries()
    made = entityedit.edit(c, "studio", "7", {"parent": {"name": "Brand New Co"}, "tags": [{"name": "sky"}, {"name": "Night"}]})
    assert made == {"studios": [{"id": "9", "name": "Brand New Co"}], "tags": [{"id": "n2", "name": "Night"}]}
    assert c.updates == [("studioUpdate", {"id": "7", "parent_id": "9", "tag_ids": ["6", "n2"]})]


def test_a_tag_s_parents_and_children():
    c = Entries()
    entityedit.edit(c, "tag", "5", {"parents": [{"id": "6"}], "children": []})
    assert c.updates == [("tagUpdate", {"id": "5", "parent_ids": ["6"], "child_ids": []})]
    assert c._tag_index is None


@pytest.mark.parametrize("kind,eid,changes", [
    ("tag", "5", {"parents": [{"id": "5"}]}),                               # its own parent
    ("tag", "5", {"parents": [{"id": "6"}], "children": [{"id": "6"}]}),   # parent and child at once
    ("studio", "7", {"parent": {"id": "7"}}),
    ("performer", "3", {"name": "  "}),
    ("performer", "3", {"birthdate": "02/02/2000"}),
    ("performer", "3", {"gender": "ROBOT"}),
    ("performer", "3", {"height_cm": "tall"}),
    ("performer", "3", {"height_cm": 5000}),
    ("tag", "5", {"picture": "javascript:alert(1)"}),
    ("tag", "5", {"disambiguation": "x"}),                                  # not a tag's field
])
def test_bad_changes_are_refused_before_stash_is_touched(kind, eid, changes):
    c = Entries()
    with pytest.raises(ValueError):
        entityedit.edit(c, kind, eid, {**changes, "tags" if kind != "tag" else "children": [{"name": "Would Be Made"}]}
                        if "children" not in changes and "parents" not in changes else changes)
    assert c.updates == [] and c.made == []


def test_pictures_from_a_file_or_a_web_address_or_cleared():
    c = Entries()
    entityedit.edit(c, "tag", "5", {"picture": PNG})
    entityedit.edit(c, "studio", "7", {"picture": "https://img.example/logo.png"})
    entityedit.edit(c, "performer", "3", {"picture": ""})
    assert [u[1]["image"] for u in c.updates] == [PNG, "https://img.example/logo.png", None]


def test_a_missing_entry_is_not_found():
    with pytest.raises(LookupError):
        entityedit.edit(Entries(), "tag", "99", {"name": "x"})


def test_the_route(stash, monkeypatch):
    c = Entries()
    monkeypatch.setattr(main_module, "stash", lambda: c)
    monkeypatch.setattr(main_module, "_tag_or_404", lambda tid: {"id": tid})
    monkeypatch.setattr(main_module.people, "entity", lambda client, kind, eid: {"id": eid, "kind": kind})
    api = TestClient(app)
    r = api.post("/api/library/tag/5/edit", json={"description": "  The sky.  "})
    assert r.status_code == 200 and r.json() == {"id": "5", "made": {}}
    assert c.updates == [("tagUpdate", {"id": "5", "description": "The sky."})]
    assert api.post("/api/library/performer/3/edit", json={"gender": "x"}).status_code == 400
    assert api.post("/api/library/studio/99/edit", json={"name": "x"}).status_code == 404
    assert api.post("/api/library/scene/1/edit", json={"name": "x"}).status_code == 404
    assert api.post("/api/library/studio/7/edit", json={"details": "Hi"}).json() == {"id": "7", "kind": "studio", "made": {}}
