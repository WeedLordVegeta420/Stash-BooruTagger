"""Series suggestions: galleries that look like the parts of one story, to make into a series (or
add to the one their other parts are in).

Names only suggest (they're too inconsistent to decide a series), so every suggestion is yours to
accept, trim or turn down. Galleries go together when:
- their names match once the part marks are taken off: brackets ("[English]", "(C84)"), and the
  part itself ("Vol. 2", "Part 2", "#2", "Ch. 2", "第2話", "2nd", a trailing "2" or "II", "前編/後編",
  "Final"); a subtitle after " ~", ": " or " - " doesn't count;
- they're by the same maker: the studio, or else the "[Circle]" in the file name; with neither, they
  must share a performer;
- they're in the same language (from "[English]", "[Chinese]", "中国翻訳"…), so a translation isn't
  taken for another part;
- and at least two different parts are there (a name without a number counts as part 1), one of
  them numbered ("Final" alone isn't a number).
A magazine's dated issues ("COMIC X 2016-01") aren't parts of a story, so they're left out.
Galleries already in a series make the suggestion "add to that series" (one series at a time:
galleries in different series aren't suggested). "Not a series" is remembered per suggestion.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import defaultdict

from . import db, library, lists
from .stash import StashClient

CACHE_SECONDS = 600
CHUNK = 500
MIN_KEY = 3  # (a name that's only a number or two letters once the part's gone isn't a title)
GALLERIES_Q = """{ findGalleries(filter: {per_page: -1}) { galleries { id title files { path } folder { path }
    studio { id name } performers { id } } } }"""
DETAILS_Q = """query($i: [ID!]) { findGalleries(ids: $i, filter: {per_page: -1}) { galleries { id image_count cover { id } date } } }"""

LANGS = {
    "english": "english", "eng": "english", "chinese": "chinese", "中国翻訳": "chinese", "中国語": "chinese", "汉化": "chinese",
    "漢化": "chinese", "korean": "korean", "韓国翻訳": "korean", "spanish": "spanish", "español": "spanish", "espanol": "spanish",
    "french": "french", "français": "french", "german": "german", "deutsch": "german", "russian": "russian", "русский": "russian",
    "portuguese": "portuguese", "portuguesebr": "portuguese", "ptbr": "portuguese", "italian": "italian", "thai": "thai",
    "vietnamese": "vietnamese", "tiếngviệt": "vietnamese", "indonesian": "indonesian", "polish": "polish", "japanese": "japanese",
}
_BRACKETS = re.compile(r"[\[\(\{【（〔][^\]\)\}】）〕]*[\]\)\}】）〕]")
_SUBTITLE = re.compile(r"\s+[~～〜]|[～〜]|:\s|：|\s+-\s+|\s+–\s+")
_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}
_WORDS = {"前編": 1, "後編": 2, "中編": 1.5, "上": 1, "中": 1.5, "下": 2, "zenpen": 1, "kouhen": 2, "chuuhen": 1.5,
          "final": 999, "kanketsuhen": 999, "完結編": 999, "最終話": 999, "最終回": 999}
# A part mark at the end: "Vol. 2", "Part 2", "#2", "Ch.2", "第2話", "2nd", "Episode 2", "No.2"…
# (Only words that are never the end of a title: "Story 2" or "Book 2" may well be one.)
_MARKED = re.compile(r"(?:^|[\s_\-.,])(?:vol(?:ume)?\.?|part|pt\.?|ch(?:apter)?\.?|ep(?:isode)?\.?|no\.|#)\s*#?\s*"
                     r"(\d+(?:\.\d+)?)\s*$", re.I)
_KANJI = re.compile(r"第?\s*(\d+)\s*(?:話|巻|章|部|夜|弾|回|編|集)\s*$")
_ORDINAL = re.compile(r"(?:^|\s)(\d+)(?:st|nd|rd|th)(?:\s+(?:part|volume|vol|chapter|book|story|act|season))?\s*$", re.I)
_TRAILING_NUMBER = re.compile(r"(?:^|[\s_\-.,#])(\d{1,3}(?:\.\d)?)\s*$")   # (4 digits would be a year)
_TRAILING_ROMAN = re.compile(r"(?:^|\s)(I{1,3}|IV|V|VI{1,3}|IX|X)\s*$")      # (capitals only)
_TRAILING_WORD = re.compile(r"(?:^|[\s_\-])(" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")\s*$", re.I)

_ISSUE = re.compile(r"(?:19|20)\d{2}\s*(?:[-./年]\s*\d{1,2}|年)")   # "2016-01", "2016.1", "2016年1月号"
_LAST = 999.0  # ("Final")

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"[\W_]+", "", text)


def language(full: str) -> str:
    """The language a name's brackets give ("" when none says)."""
    for m in _BRACKETS.finditer(full or ""):
        inner = norm(m.group(0)[1:-1])
        if inner in LANGS:
            return LANGS[inner]
        for word, lang in LANGS.items():
            if not word.isascii() and word in m.group(0):
                return lang
    return ""


def split_part(name: str) -> tuple[str, float | None]:
    """(the title without its part, the part's number or None): "Black Witches 3" -> ("Black
    Witches", 3); "Title Vol.2: The Return" -> ("Title", 2); "Title" -> ("Title", None)."""
    text = unicodedata.normalize("NFKC", _BRACKETS.sub(" ", name or ""))
    text = re.sub(r"\s+", " ", text).strip(" -_~.,")
    main = _SUBTITLE.split(text, maxsplit=1)[0].strip(" -_~.,") or text
    for rx in (_MARKED, _KANJI, _ORDINAL, _TRAILING_WORD, _TRAILING_ROMAN, _TRAILING_NUMBER):
        m = rx.search(main)
        if not m:
            continue
        raw = m.group(1)
        if rx is _TRAILING_WORD:
            number = float(_WORDS[raw.casefold()] if raw.casefold() in _WORDS else _WORDS[raw])
        elif rx is _TRAILING_ROMAN:
            number = float(_ROMAN[raw])
        else:
            number = float(raw)
        title = main[:m.start()].strip(" -_~.,#")
        if title:
            return title, number
    return main, None


def _maker(g: dict, circle: str | None) -> str:
    if g.get("studio"):
        return "s:" + norm(g["studio"]["name"])
    if circle:
        c = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", circle)
        return "c:" + norm(c.group(1) if c and c.group(1).strip() else circle)
    return ""


def _dismissed() -> set[str]:
    return {r[0] for r in db.conn().execute("SELECT key FROM series_dismissed")}


def _group(galleries: list[dict]) -> dict[str, list[dict]]:
    """Galleries by (title, language, maker), each with its part: {key: [entry…]}."""
    out: dict[str, list[dict]] = defaultdict(list)
    for g in galleries:
        d = library.display_name(g)
        if _ISSUE.search(d["name"]):
            continue  # (a magazine's issue)
        title, number = split_part(d["name"])
        key = norm(title)
        if len(key) < MIN_KEY or key.isdigit():
            continue
        maker = _maker(g, d["circle"])
        out[f"{key}|{language(d['full'])}|{maker}"].append(
            {"g": g, "title": title, "number": number, "name": d["name"], "full": d["full"]})
    return out


def _part(e: dict) -> float:
    return e["number"] if e["number"] is not None else 1.0


def suggestions_from(galleries: list[dict], dismissed: set[str] | None = None,
                     in_series: dict[str, tuple[int, int]] | None = None) -> list[dict]:
    """The suggestions among these galleries (see the module's notes), surest first."""
    dismissed = _dismissed() if dismissed is None else dismissed
    in_series = lists.series_ids() if in_series is None else in_series
    names = {}
    out = []
    for key, entries in _group(galleries).items():
        if len(entries) < 2 or key in dismissed:
            continue
        if len({_part(e) for e in entries}) < 2 or not any(e["number"] not in (None, _LAST) for e in entries):
            continue  # (the same part twice is a duplicate, not a series; "Final" alone isn't a number)
        if not key.split("|")[2]:  # no studio or circle: they must share a performer
            shared = set.intersection(*({p["id"] for p in e["g"].get("performers") or []} for e in entries))
            if not shared:
                continue
        series = {in_series[e["g"]["id"]][0] for e in entries if e["g"]["id"] in in_series}
        if len(series) > 1:
            continue  # (parts already in different series: yours to sort out)
        sid = next(iter(series), None)
        if sid is not None and all(e["g"]["id"] in in_series for e in entries):
            continue  # (all in that series already)
        if sid is not None and sid not in names:
            s = lists.get(sid)
            names[sid] = s["name"] if s else ""
        entries.sort(key=lambda e: (_part(e), e["name"].casefold()))
        numbered = next((e for e in entries if e["number"] is not None), entries[0])
        g0 = entries[0]["g"]
        maker = (g0.get("studio") or {}).get("name") or library.display_name(g0)["circle"] or ""
        out.append({
            "key": key, "name": numbered["title"], "maker": maker, "language": key.split("|")[1],
            "series": {"id": sid, "name": names[sid]} if sid is not None else None,
            "galleries": [{"id": e["g"]["id"], "name": e["name"], "full": e["full"], "path": library.path_of(e["g"]),
                           "part": e["number"], "in_series": e["g"]["id"] in in_series} for e in entries]})
    # Surest first: more parts, numbered ones, then by name.
    out.sort(key=lambda s: (-sum(1 for x in s["galleries"] if x["part"] is not None), -len(s["galleries"]), s["name"].casefold()))
    return out


def _details(client: StashClient, ids: list[str]) -> dict[str, dict]:
    got = {}
    for i in range(0, len(ids), CHUNK):
        for d in client.gql(DETAILS_Q, {"i": ids[i:i + CHUNK]})["findGalleries"]["galleries"]:
            got[d["id"]] = d
    return got


def build(client: StashClient, refresh: bool = False) -> dict:
    """Every suggestion in the library (kept 10 minutes)."""
    with _lock:
        if not refresh and _cache["data"] and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["data"]
        galleries = client.gql(GALLERIES_Q)["findGalleries"]["galleries"]
        found = suggestions_from(galleries)
        more = _details(client, [x["id"] for s in found for x in s["galleries"]])
        for s in found:
            for x in s["galleries"]:
                d = more.get(x["id"], {})
                x.update(cover_id=(d.get("cover") or {}).get("id"), pages=d.get("image_count") or 0, date=d.get("date"))
        data = {"at": time.time(), "galleries": len(galleries), "suggestions": found}
        _cache.update(at=time.time(), data=data)
        return data


def forget(key: str | None = None, gallery_ids: list[str] | None = None) -> None:
    """Take a suggestion (or the galleries) out of the kept list, once accepted or turned down."""
    with _lock:
        data = _cache["data"]
        if not data:
            return
        gone = set(gallery_ids or [])
        data["suggestions"] = [s for s in data["suggestions"] if s["key"] != key
                               and not (gone and gone & {x["id"] for x in s["galleries"]})]


def dismiss(key: str) -> None:
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO series_dismissed (key, at) VALUES (?, ?)", (key, time.time()))
    forget(key)


def undismiss(key: str) -> None:
    with db.conn() as c:
        c.execute("DELETE FROM series_dismissed WHERE key = ?", (key,))
    with _lock:
        _cache["data"] = None


def accept(name: str, gallery_ids: list[str], series_id: int | None = None, key: str | None = None) -> dict:
    """Make the series (or add to the one given) with these galleries, in this order."""
    ids = [str(g) for g in dict.fromkeys(gallery_ids)]
    if len(ids) < (1 if series_id else 2):
        raise lists.ListError("Pick at least two galleries" if not series_id else "Pick a gallery to add")
    if series_id is not None:
        s = lists.get(series_id)
        if s is None or s["kind"] != "series":
            raise LookupError("No such series")
        have = lists.item_ids(series_id)
        lists.add(series_id, [g for g in ids if g not in have])
        # Its parts in the suggestion's order, the rest after them as they were.
        lists.reorder(series_id, [g for g in ids if g in set(lists.item_ids(series_id))])
    else:
        s = lists.create("series", name)
        lists.add(s["id"], ids)
    forget(key, ids)
    return lists.get(s["id"])


def for_gallery(client: StashClient, gallery_id: str) -> dict | None:
    """A suggestion with this gallery in it (for its page's hint). Cheap: from the kept list when
    there is one, else from galleries whose names share its title's words."""
    data = _cache["data"]
    if data and time.time() - _cache["at"] < CACHE_SECONDS:
        return next((s for s in data["suggestions"] if any(x["id"] == gallery_id for x in s["galleries"])), None)
    one = client.gql("query($i: [ID!]) { findGalleries(ids: $i) { galleries { id title files { path } folder { path } "
                     "studio { id name } performers { id } } } }", {"i": [gallery_id]})["findGalleries"]["galleries"]
    if not one:
        return None
    title, _ = split_part(library.display_name(one[0])["name"])
    words = [w for w in re.findall(r"\w+", title) if len(w) > 1][:4]
    if not words or len(norm(title)) < MIN_KEY:
        return None
    near = client.gql("""query($q: String!) { findGalleries(filter: {q: $q, per_page: 300}) { galleries { id title files { path }
        folder { path } studio { id name } performers { id } } } }""", {"q": " ".join(words)})["findGalleries"]["galleries"]
    if not any(g["id"] == gallery_id for g in near):
        near.append(one[0])
    found = next((s for s in suggestions_from(near) if any(x["id"] == gallery_id for x in s["galleries"])), None)
    return found
