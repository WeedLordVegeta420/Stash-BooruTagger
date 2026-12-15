"""Danbooru wiki lookups (tag descriptions), cached in memory."""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from urllib.parse import quote

import httpx

WIKI_URL = "https://danbooru.donmai.us/wiki_pages/{}.json"
PAGE_URL = "https://danbooru.donmai.us/wiki_pages/{}"
MAX_CHARS = 900

_cache: OrderedDict[str, dict | None] = OrderedDict()
_lock = threading.Lock()
_http = httpx.Client(timeout=8, headers={"User-Agent": "Stash-BooruTagger/1.0"}, follow_redirects=True)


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


def wiki(name: str) -> dict | None:
    """{'text', 'url'} for a tag's wiki page, or None if there is none."""
    key = booru_name(name)
    if not key:
        return None
    with _lock:
        if key in _cache:
            return _cache[key]
    try:
        r = _http.get(WIKI_URL.format(quote(key, safe="")))
    except httpx.HTTPError:
        return None  # network trouble: don't cache, try again next time
    result = None
    if r.status_code == 200:
        data = r.json()
        text = "" if data.get("is_deleted") else dtext_to_text(data.get("body") or "")
        if text:
            result = {"text": text, "url": PAGE_URL.format(quote(key, safe=""))}
    elif r.status_code != 404:
        return None
    with _lock:
        _cache[key] = result
        while len(_cache) > 2000:
            _cache.popitem(last=False)
    return result
