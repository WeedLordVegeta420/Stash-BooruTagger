"""Danbooru wiki lookups (tag descriptions), cached in memory."""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import quote

import httpx

from . import __version__, db

WIKI_URL = "https://danbooru.donmai.us/wiki_pages/{}.json"
PAGE_URL = "https://danbooru.donmai.us/wiki_pages/{}"
MAX_CHARS = 900
DAY = 86400
WIKI_MAX_AGE = 30 * DAY          # re-fetch wiki summaries after this long
WIKI_MISSING_MAX_AGE = 7 * DAY   # tags without a wiki page are re-checked sooner

_http = httpx.Client(timeout=8, headers={"User-Agent": f"Stash-BooruTagger/{__version__}"}, follow_redirects=True)


def booru_name(name: str) -> str:
    return name.strip().lower().replace(" ", "_")


def _link(m: re.Match) -> str:
    target, _, label = m.group(1).partition("|")
    if label:
        return label
    if m.group(0).endswith("|]]"):  # [[Nagi (kannagi)|]] -> Nagi
        return re.sub(r"\s*\(.*\)$", "", target.replace("_", " "))
    return target.replace("_", " ")


def dtext_to_text(body: str) -> str:
    """Convert Danbooru DText to plain text, keeping the summary before the first heading."""
    body = body.replace("\r\n", "\n")
    # Keep the intro; fall back to everything if the page starts with a heading.
    intro = re.split(r"^h[1-6]\.", body, maxsplit=1, flags=re.M)[0].strip() or body
    text = re.sub(r"\[\[([^\]]+?)\|?\]\]", _link, intro)
    text = re.sub(r"\{\{([^}]+)\}\}", r"\1", text)                      # {{tag search}}
    text = re.sub(r'"([^"]+)":\[?\S+?\]?(?=\s|$)', r"\1", text)         # "text":url
    text = re.sub(r"\[/?(?:b|i|u|s|tn|spoilers?|quote|expand[^\]]*|code|nodtext)\]", "", text, flags=re.I)
    text = re.sub(r"^\s*\**\s*!(?:post|asset) #\d+.*$", "", text, flags=re.M)  # embedded posts
    text = re.sub(r"^h[1-6]\.\s*", "", text, flags=re.M)
    text = re.sub(r"^\*+\s*", "• ", text, flags=re.M)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit(" ", 1)[0] + "…"
    return text


def tag_description(name: str) -> str | None:
    """Description for a new Stash tag: the wiki summary plus a link to the page, or None.
    Never raises (a missing description must not stop a tag being created)."""
    try:
        page = wiki(name)
    except Exception:  # noqa: BLE001
        return None
    if not page or not page.get("text"):
        return None
    return f"{page['text']}\n\nSource: {page['url']}"


def booru_source(name: str, prefix: str = "") -> str:
    """Best guess at the Danbooru tag behind a Stash tag name (strips the tag prefix)."""
    if prefix and name.lower().startswith(prefix.lower()):
        name = name[len(prefix):]
    return booru_name(name)


def wiki(name: str) -> dict | None:
    """{'text', 'url'} for a tag's wiki page, or None if there is none (saved in the database)."""
    key = booru_name(name)
    if not key:
        return None
    saved = db.get_wiki(key)
    if saved is not None:
        page, fetched = saved
        if time.time() - fetched < (WIKI_MAX_AGE if page else WIKI_MISSING_MAX_AGE):
            return page
    if not _throttle():
        return saved[0] if saved else None  # backing off after a rate limit: use what we have
    try:
        r = _http.get(WIKI_URL.format(quote(key, safe="")))
        _note_response(r)
    except httpx.HTTPError:
        return saved[0] if saved else None  # network trouble: keep the old answer, retry later
    if r.status_code == 200:
        data = r.json()
        text = "" if data.get("is_deleted") else dtext_to_text(data.get("body") or "")
        page = {"text": text, "url": PAGE_URL.format(quote(key, safe=""))} if text else None
    elif r.status_code == 404:
        page = None
    else:
        return saved[0] if saved else None
    db.put_wiki(key, page)
    return page


# ---- characters by name (for performers) ----------------------------------
TAGS_URL = "https://danbooru.donmai.us/tags.json"
ALIASES_URL = "https://danbooru.donmai.us/tag_aliases.json"
_characters: dict[str, list[dict]] = {}


def _alias_of(name: str) -> str | None:
    """The tag an old (aliased) Danbooru tag now points to, e.g. after a rename."""
    if not _throttle():
        return None
    try:
        r = _http.get(ALIASES_URL, params={"search[antecedent_name]": name, "search[status]": "active", "limit": 1})
        _note_response(r)
        r.raise_for_status()
        rows = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    return rows[0]["consequent_name"] if rows else None


def character_tags(name: str) -> list[dict] | None:
    """Danbooru character tags for a name: the bare name and "name_(series)" forms, most posts
    first: [{'name', 'posts'}]. None if Danbooru could not be asked (kept for this session)."""
    key = booru_name(name)
    if not key or "*" in key:
        return []
    if key in _characters:
        return _characters[key]
    if not _throttle():
        return None
    try:
        r = _http.get(TAGS_URL, params={"search[name_matches]": f"{key}*", "search[category]": 4,
                                        "search[order]": "count", "limit": 50})
        _note_response(r)
        r.raise_for_status()
        rows = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    found = [{"name": t["name"], "posts": t.get("post_count") or 0} for t in rows
             if (t["name"] == key or t["name"].startswith(key + "_(")) and not t.get("is_deprecated")]
    # A tag without posts was usually renamed (uraraka_ochako -> uraraka_ochaco): follow the alias.
    if found and not any(t["posts"] for t in found):
        target = _alias_of(found[0]["name"])
        found = [{"name": target, "posts": 1}] if target else []
    else:
        found = [t for t in found if t["posts"]]
    _characters[key] = found
    return found


# ---- implications and renames (for the Tag hierarchy page) -------------------
IMPLICATIONS_URL = "https://danbooru.donmai.us/tag_implications.json"
LINKS_MAX_AGE = 30 * DAY  # Danbooru's implications and renames change slowly
LINKS_BATCH = 100         # tag names per request


class RateLimited(Exception):
    """Danbooru asked us to back off: what was fetched so far is kept."""


def _fetch_links(kind: str, names: list[str]) -> dict[str, object]:
    """One request's worth: implications -> {name: [parents]}, renames -> {name: new name or None},
    tags -> {name: post count, or None if Danbooru has no such (current) tag}. Names without any
    get [] / None, so they're saved too and not asked again."""
    if not _throttle():
        raise RateLimited()
    if kind == "tags":
        r = _http.get(TAGS_URL, params={"search[name_comma]": ",".join(names), "limit": 1000})
        _note_response(r)
        if r.status_code == 429:
            raise RateLimited()
        r.raise_for_status()
        found = {n: None for n in names}
        for row in r.json():
            if row.get("name") in found and not row.get("is_deprecated"):
                found[row["name"]] = row.get("post_count") or 0
        return found
    url = IMPLICATIONS_URL if kind == "implications" else ALIASES_URL
    r = _http.get(url, params={"search[antecedent_name_comma]": ",".join(names), "search[status]": "active",
                               "limit": 1000})
    _note_response(r)
    if r.status_code == 429:
        raise RateLimited()
    r.raise_for_status()
    rows = r.json()
    if kind == "implications":
        found: dict[str, object] = {n: [] for n in names}
        for row in rows:
            if row["antecedent_name"] in found:
                found[row["antecedent_name"]].append(row["consequent_name"])
    else:
        found = {n: None for n in names}
        for row in rows:
            if row["antecedent_name"] in found:
                found[row["antecedent_name"]] = row["consequent_name"]
    return found


def links(kind: str, names: list[str]) -> dict[str, object]:
    """Saved implications / renames for these names (only the ones looked up before)."""
    return {n: v for n, (v, _) in db.get_links(kind, names).items()}


def links_to_fetch(kind: str, names: list[str], force: bool = False) -> list[str]:
    """Names never looked up, or looked up too long ago (all of them when forced)."""
    names = [n for n in dict.fromkeys(names) if n and "," not in n]
    if force:
        return names
    saved = db.get_links(kind, names)
    now = time.time()
    return [n for n in names if n not in saved or now - saved[n][1] > LINKS_MAX_AGE]


_renames_cache = {"at": 0.0, "new": {}, "old": {}}
_renames_lock = threading.Lock()


def same_tag_names(name: str) -> list[str]:
    """Other names Danbooru treats as this tag, from the saved renames only (no request): its
    current name if it was renamed, and the older names of it or of that current name."""
    with _renames_lock:
        if time.time() - _renames_cache["at"] > 300:
            new, old = {}, {}
            for row in db.conn().execute("SELECT tag, value FROM danbooru_links WHERE kind = 'renames' AND value IS NOT NULL"):
                to = json.loads(row["value"])
                new[row["tag"]] = to
                old.setdefault(to, []).append(row["tag"])
            _renames_cache.update(at=time.time(), new=new, old=old)
        new, old = _renames_cache["new"], _renames_cache["old"]
    current = new.get(name) or name
    return [n for n in dict.fromkeys([current, *old.get(current, [])]) if n != name]


def ensure_renames(names: list[str]) -> None:
    """Look up the renames of names never asked about (before creating a tag). Never fails: if
    Danbooru can't be asked, the tag is just created."""
    try:
        todo = links_to_fetch("renames", names)
        if todo:
            fetch_links("renames", todo)
            with _renames_lock:
                _renames_cache["at"] = 0.0
    except (RateLimited, httpx.HTTPError, ValueError):
        pass


def wiki_source(page: str) -> str | None:
    """A wiki page's DText as written (None if there's no such page). Not saved here: the caller
    keeps what it needs. Raises RateLimited or httpx errors."""
    if not _throttle():
        raise RateLimited()
    r = _http.get(WIKI_URL.format(quote(page, safe="")))
    _note_response(r)
    if r.status_code == 429:
        raise RateLimited()
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    return None if data.get("is_deleted") else (data.get("body") or "")


def fetch_links(kind: str, names: list[str], progress=None) -> None:
    """Look the names up on Danbooru, LINKS_BATCH at a time, saving each batch as it arrives.
    progress(batch_done) is called after each one. Raises RateLimited or httpx errors."""
    for i in range(0, len(names), LINKS_BATCH):
        db.put_links(kind, _fetch_links(kind, names[i:i + LINKS_BATCH]))
        if kind == "renames":
            with _renames_lock:
                _renames_cache["at"] = 0.0
        if progress:
            progress()


# ---- character -> series (copyright) --------------------------------------
RELATED_URL = "https://danbooru.donmai.us/related_tag.json"
# A series is suggested when it is on at least this share of the character's posts.
SERIES_MIN_FREQUENCY = 0.6
SERIES_MAX_AGE = 90 * DAY        # Danbooru's character -> series links rarely change
SERIES_EMPTY_MAX_AGE = 14 * DAY  # "no series found" is re-checked sooner (new characters)

_migrate_lock = threading.Lock()
_migrated = False
_throttle_lock = threading.Lock()
_last_request = 0.0
_cooldown_until = 0.0
MIN_INTERVAL = 1.0      # seconds between Danbooru API calls (batch jobs can ask for many)
DEFAULT_COOLDOWN = 60   # seconds to back off after HTTP 429 when no Retry-After is given


def rate_limited_for() -> float:
    """Seconds left in a Danbooru rate-limit back-off (0 when calls are allowed)."""
    return max(0.0, _cooldown_until - time.monotonic())


def _throttle() -> bool:
    """Space out API calls. False while backing off after a 429 (caller should skip the call)."""
    global _last_request
    with _throttle_lock:
        now = time.monotonic()
        if now < _cooldown_until:
            return False
        wait = _last_request + MIN_INTERVAL - now
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        return True


def _note_response(r: httpx.Response) -> None:
    global _cooldown_until
    if r.status_code == 429:
        try:
            delay = float(r.headers.get("retry-after") or DEFAULT_COOLDOWN)
        except ValueError:
            delay = DEFAULT_COOLDOWN
        with _throttle_lock:
            _cooldown_until = time.monotonic() + delay


def _import_json_cache() -> None:
    """One-time move of the old models/danbooru_series.json cache into the database."""
    global _migrated
    with _migrate_lock:
        if _migrated:
            return
        _migrated = True
        from .config import MODELS_DIR

        path = MODELS_DIR / "danbooru_series.json"
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            db.put_series({k: v for k, v in data.items() if isinstance(v, list)}, fetched=path.stat().st_mtime)
        except (OSError, ValueError):
            return  # unreadable: leave it, lookups simply happen again
        path.unlink(missing_ok=True)


def series_for(character: str) -> list[dict] | None:
    """[{'name': 'the_legend_of_korra', 'frequency': 0.99}, ...] for a Danbooru character
    tag, most likely first (saved in the database). None if Danbooru could not be reached
    and nothing was saved before."""
    _import_json_cache()
    key = booru_name(character)
    saved = db.get_series(key)
    if saved is not None:
        entries, fetched = saved
        if time.time() - fetched < (SERIES_MAX_AGE if entries else SERIES_EMPTY_MAX_AGE):
            return entries
    if not _throttle():
        return saved[0] if saved else None  # backing off after a rate limit: use what we have
    try:
        r = _http.get(RELATED_URL, params={"query": key, "category": "copyright", "limit": 10})
        _note_response(r)
        r.raise_for_status()
        related = r.json().get("related_tags") or []
    except (httpx.HTTPError, ValueError):
        return saved[0] if saved else None
    result = [
        {"name": t["tag"]["name"], "frequency": round(float(t.get("frequency") or 0), 4)}
        for t in related
        if (t.get("frequency") or 0) >= SERIES_MIN_FREQUENCY and not t["tag"].get("is_deprecated")
    ]
    result.sort(key=lambda t: -t["frequency"])
    db.put_series({key: result})
    return result


def series_name_candidates(name: str) -> list[str]:
    """Ways a Danbooru series tag may be named in Stash, best first:
    'the_legend_of_korra' -> ['the legend of korra', 'legend of korra'];
    'fate_(series)' -> ['fate (series)', 'fate']."""
    base = name.replace("_", " ").strip()
    out = [base]
    stripped = re.sub(r"\s*\((?:series|franchise)\)$", "", base)
    if stripped != base:
        out.append(stripped)
    for b in list(out):
        if b.lower().startswith("the "):
            out.append(b[4:])
    return list(dict.fromkeys(out))
