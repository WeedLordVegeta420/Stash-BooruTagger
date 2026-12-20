"""Series suggestions (app/seriesfind.py): galleries that look like the parts of one story."""
import pytest

from app import lists, seriesfind as f


@pytest.mark.parametrize("name, want", [
    ("Black Witches 3", ("Black Witches", 3)),
    ("Mesugaki Testament 2: The Return", ("Mesugaki Testament", 2)),
    ("Title Vol.2", ("Title", 2)),
    ("Title vol 3 ~ending~", ("Title", 3)),
    ("Kaa-san no Himitsu 第3話", ("Kaa-san no Himitsu", 3)),
    ("Saimin Seishidou 2nd", ("Saimin Seishidou", 2)),
    ("Ane Taiken Shuukan II", ("Ane Taiken Shuukan", 2)),
    ("Story Kouhen", ("Story", 2)),
    ("Title Part 4 - The End", ("Title", 4)),
    ("Title #12", ("Title", 12)),
    ("Title Ch. 7", ("Title", 7)),
    ("Summer 2019", ("Summer 2019", None)),   # (a year isn't a part)
    ("Plain Title", ("Plain Title", None)),
])
def test_the_part_comes_off_the_name(name, want):
    title, number = f.split_part(name)
    assert (title, number) == (want[0], None if want[1] is None else float(want[1]))


def test_language_from_brackets():
    assert f.language("(C84) [Circle] Title 2 [English] [Digital]") == "english"
    assert f.language("[Circle] タイトル [中国翻訳]") == "chinese"
    assert f.language("[Circle] Title") == ""


def _g(i, path, studio=None, performers=(), title=""):
    return {"id": str(i), "title": title, "files": [{"path": path}], "folder": None,
            "studio": {"id": "s" + studio, "name": studio} if studio else None,
            "performers": [{"id": p} for p in performers]}


def test_suggestions_group_by_title_maker_and_language():
    gs = [
        _g(1, "/x/[Circle A] Long Story.zip"), _g(2, "/x/[Circle A] Long Story 2.zip"), _g(3, "/x/[Circle A] Long Story 3 [English].zip"),
        _g(4, "/x/[Circle A] Long Story 3.zip"), _g(5, "/x/[Circle A] Long Story 3 (copy).zip"),   # 4 and 5: the same part
        _g(6, "/x/[Circle B] Long Story 2.zip"),                                                     # another maker
        _g(7, "/x/COMIC Mag 2016-01.zip"), _g(8, "/x/COMIC Mag 2016-02.zip"),                          # a magazine's issues
        _g(9, "/x/Saber FINAL.zip"), _g(10, "/x/Saber.zip"),                                           # "Final" alone
        _g(11, "/x/Pinup.zip", performers=["p1"]), _g(12, "/x/Pinup 2.zip", performers=["p1", "p2"]),  # no maker, a shared performer
        _g(13, "/x/Lonely.zip", performers=["p1"]), _g(14, "/x/Lonely 2.zip", performers=["p3"]),      # no maker, none shared
        _g(15, "/x/a.zip", studio="Studio S", title="Tale Vol. 1"), _g(16, "/x/b.zip", studio="Studio S", title="Tale Vol. 2"),
    ]
    got = {s["name"]: s for s in f.suggestions_from(gs, dismissed=set(), in_series={})}
    assert set(got) == {"Long Story", "Pinup", "Tale"}
    assert [(x["id"], x["part"]) for x in got["Long Story"]["galleries"]] == [("1", None), ("2", 2.0), ("4", 3.0), ("5", 3.0)]
    assert got["Long Story"]["maker"] == "Circle A" and got["Long Story"]["language"] == ""
    assert got["Tale"]["maker"] == "Studio S"
    # Turned down ones aren't suggested again.
    key = got["Tale"]["key"]
    assert "Tale" not in {s["name"] for s in f.suggestions_from(gs, dismissed={key}, in_series={})}


def test_accept_makes_or_extends_a_series_and_dismiss_is_remembered():
    s = f.accept("Long Story", ["2", "1"])
    assert s["kind"] == "series" and lists.item_ids(s["id"]) == ["2", "1"]
    with pytest.raises(lists.ListError):
        f.accept("Too short", ["9"])
    # More parts for it: in the suggestion's order, with the ones there already.
    gs = [_g(1, "/x/[C] Saga.zip"), _g(2, "/x/[C] Saga 2.zip"), _g(3, "/x/[C] Saga 3.zip")]
    lists.reorder(s["id"], ["1", "2"])
    found = f.suggestions_from(gs, dismissed=set(), in_series=lists.series_ids())
    assert found and found[0]["series"] == {"id": s["id"], "name": "Long Story"}
    assert [x["in_series"] for x in found[0]["galleries"]] == [True, True, False]
    f.accept("", ["1", "2", "3"], series_id=s["id"], key=found[0]["key"])
    assert lists.item_ids(s["id"]) == ["1", "2", "3"]
    assert f.suggestions_from(gs, dismissed=set(), in_series=lists.series_ids()) == []   # (all in it now)
    # Parts in different series aren't suggested.
    other = lists.create("series", "Other")
    lists.add(other["id"], ["3"])
    assert f.suggestions_from(gs, dismissed=set(), in_series=lists.series_ids()) == []
    f.dismiss("k|en|c:x")
    assert "k|en|c:x" in f._dismissed()
    f.undismiss("k|en|c:x")
    assert "k|en|c:x" not in f._dismissed()
