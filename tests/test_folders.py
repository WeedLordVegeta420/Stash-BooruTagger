"""The folder picker's API: browsing Stash's library folders (GET /api/folders)."""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.stash import StashClient


@pytest.fixture
def api(stash):
    stash.libraries = [{"path": r"Z:\Pics", "excludeImage": False},
                       {"path": r"Z:\Videos", "excludeImage": True},
                       {"path": r"Z:\Art", "excludeImage": False}]
    stash.folders = {
        r"Z:\Pics": [r"Z:\Pics\zeta", r"Z:\Pics\Alpha", r"Z:\Pics\beta"],
        r"Z:\Pics\Alpha": [r"Z:\Pics\Alpha\One"],
        r"Z:\Pics\Alpha\One": [],
        r"Z:": [r"Z:\Pics", r"Z:\Private"],
    }
    return TestClient(app)


def test_no_path_lists_the_image_libraries(api):
    assert api.get("/api/folders").json() == {"path": None, "parent": None, "directories": [r"Z:\Pics", r"Z:\Art"]}


def test_library_lists_sorted_subfolders_with_no_way_above_it(api):
    body = api.get("/api/folders", params={"path": r"Z:\Pics"}).json()
    assert body == {"path": r"Z:\Pics", "parent": None,
                    "directories": [r"Z:\Pics\Alpha", r"Z:\Pics\beta", r"Z:\Pics\zeta"]}


def test_subfolder_has_a_parent(api):
    assert api.get("/api/folders", params={"path": r"Z:\Pics\Alpha\One"}).json()["parent"] == r"Z:\Pics\Alpha"
    assert api.get("/api/folders", params={"path": r"Z:\Pics\Alpha"}).json()["parent"] == r"Z:\Pics"


@pytest.mark.parametrize("path", [r"Z:", r"Z:\Videos", r"Z:\Pics2", r"Z:\Pics\..", r"C:\Users"])
def test_outside_the_image_libraries_is_refused(api, path):
    r = api.get("/api/folders", params={"path": path})
    assert r.status_code == 400 and "libraries" in r.json()["detail"]


def test_missing_folder_is_a_stash_error(api):
    assert api.get("/api/folders", params={"path": r"Z:\Pics\gone"}).status_code == 502


@pytest.mark.parametrize("path,roots,expected", [
    (r"z:\pics\alpha", [r"Z:\Pics"], r"Z:\Pics"),
    ("Z:/Pics/Alpha", [r"Z:\Pics"], r"Z:\Pics"),
    (r"Z:\Pics", [r"Z:\Pics" + "\\"], r"Z:\Pics" + "\\"),
    ("/data/pics/a", ["/data/pics"], "/data/pics"),
    ("/data/Pics/a", ["/data/pics"], None),
    ("/data/picsx", ["/data/pics"], None),
    ("/data/pics/../etc", ["/data/pics"], None),
    ("", ["/data/pics"], None),
])
def test_library_root_of(path, roots, expected):
    assert StashClient.library_root_of(path, roots) == expected
