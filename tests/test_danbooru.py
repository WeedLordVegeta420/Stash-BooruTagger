"""Danbooru helpers: DText -> text, series names, and the saved wiki/series answers."""
import time

import httpx
import pytest

from app import danbooru, db
from conftest import REAL_SERIES_FOR, REAL_WIKI


# ---- text ------------------------------------------------------------------------
def test_dtext_keeps_the_intro_and_strips_markup():
    body = ("A [b]girl[/b] with [[cat ears]] from [[Nagi (kannagi)|]] and [[long_hair|long hair]].\r\n"
            "See {{cat_ears solo}} or \"the FAQ\":/wiki_pages/help. \n"
            "* first point\n!post #123\n\n\n\nLast line.\n"
            "h4. See also\n* [[other tag]]")
    assert danbooru.dtext_to_text(body) == (
        "A girl with cat ears from Nagi and long hair.\n"
        "See cat_ears solo or the FAQ \n"
        "• first point\n\nLast line.")


def test_dtext_starting_with_a_heading_keeps_everything():
    assert danbooru.dtext_to_text("h4. Overview\nSome text.") == "Overview\nSome text."


def test_dtext_is_cut_at_a_word_boundary():
    text = danbooru.dtext_to_text("word " * 400)
    assert len(text) <= danbooru.MAX_CHARS + 1 and text.endswith("word…")


@pytest.mark.parametrize("name,expected", [
    ("the_legend_of_korra", ["the legend of korra", "legend of korra"]),
    ("fate_(series)", ["fate (series)", "fate"]),
    ("the_idolmaster_(franchise)", ["the idolmaster (franchise)", "the idolmaster", "idolmaster (franchise)",
                                    "idolmaster"]),
    ("re:zero", ["re:zero"]),
])
def test_series_name_candidates(name, expected):
    assert danbooru.series_name_candidates(name) == expected


def test_booru_source_strips_the_prefix():
    assert danbooru.booru_source("booru:Long Hair", "booru:") == "long_hair"
    assert danbooru.booru_source("Long Hair") == "long_hair"


# ---- saved answers --------------------------------------------------------------------
class FakeHttp:
    def __init__(self, response=None, error=False):
        self.response, self.error, self.urls = response, error, []

    def get(self, url, params=None):
        self.urls.append(url)
        if self.error:
            raise httpx.ConnectError("offline")
        return self.response


def json_response(status, data=None, headers=None):
    return httpx.Response(status, json=data, headers=headers, request=httpx.Request("GET", "https://x"))


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(danbooru, "MIN_INTERVAL", 0)
    monkeypatch.setattr(danbooru, "_cooldown_until", 0.0)


def test_wiki_fetched_once_then_served_from_the_database(monkeypatch, no_wait):
    http = FakeHttp(json_response(200, {"body": "Long hair. h4. More"}))
    monkeypatch.setattr(danbooru, "_http", http)
    page = REAL_WIKI("Long Hair")
    assert page == {"text": "Long hair. h4. More", "url": "https://danbooru.donmai.us/wiki_pages/long_hair"}
    assert REAL_WIKI("long_hair") == page
    assert len(http.urls) == 1


def test_missing_wiki_page_is_remembered(monkeypatch, no_wait):
    http = FakeHttp(json_response(404))
    monkeypatch.setattr(danbooru, "_http", http)
    assert REAL_WIKI("nope") is None
    assert REAL_WIKI("nope") is None
    assert len(http.urls) == 1


def test_stale_wiki_used_when_danbooru_is_down(monkeypatch, no_wait):
    db.put_wiki("smile", {"text": "old", "url": "u"})
    db.conn().execute("UPDATE danbooru_wiki SET fetched = ?", (time.time() - 60 * danbooru.DAY,))
    monkeypatch.setattr(danbooru, "_http", FakeHttp(error=True))
    assert REAL_WIKI("smile") == {"text": "old", "url": "u"}


def test_tag_description_never_raises(monkeypatch):
    monkeypatch.setattr(danbooru, "wiki", lambda n: 1 / 0)
    assert danbooru.tag_description("x") is None
    monkeypatch.setattr(danbooru, "wiki", lambda n: {"text": "Cats.", "url": "https://d/cat"})
    assert danbooru.tag_description("cat") == "Cats.\n\nSource: https://d/cat"


def test_series_lookup_filters_and_sorts(monkeypatch, no_wait):
    related = {"related_tags": [
        {"tag": {"name": "minor_show"}, "frequency": 0.3},
        {"tag": {"name": "re:zero"}, "frequency": 0.95},
        {"tag": {"name": "old_name", "is_deprecated": True}, "frequency": 0.9},
        {"tag": {"name": "franchise"}, "frequency": 0.97},
    ]}
    http = FakeHttp(json_response(200, related))
    monkeypatch.setattr(danbooru, "_http", http)
    expected = [{"name": "franchise", "frequency": 0.97}, {"name": "re:zero", "frequency": 0.95}]
    assert REAL_SERIES_FOR("Rem_(Re:Zero)") == expected
    assert REAL_SERIES_FOR("rem_(re:zero)") == expected  # saved
    assert len(http.urls) == 1


def test_rate_limit_backs_off_and_uses_saved_answers(monkeypatch, no_wait):
    db.put_series({"korra": [{"name": "old", "frequency": 1}]}, fetched=time.time() - 200 * danbooru.DAY)
    http = FakeHttp(json_response(429, {}, headers={"retry-after": "30"}))
    monkeypatch.setattr(danbooru, "_http", http)
    assert REAL_SERIES_FOR("korra") == [{"name": "old", "frequency": 1}]
    assert 25 < danbooru.rate_limited_for() <= 30
    assert REAL_SERIES_FOR("asami") is None  # backing off, nothing saved
    assert len(http.urls) == 1
