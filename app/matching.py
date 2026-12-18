"""Turn raw model predictions into Stash tags / performers / series (shared by the UI and batch jobs)."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from . import danbooru, taggers
from .config import Settings
from .stash import StashClient

# Tags whose underscores are part of the face, not word separators.
KAOMOJI = {
    "0_0", "(o)_(o)", "+_+", "+_-", "._.", "<o>_<o>", "<|>_<|>", "=_=", ">_<", "3_3", "6_9", ">_o",
    "@_@", "^_^", "o_o", "u_u", "x_x", "|_|", "||_||",
}
SERIES_LOOKUP_MIN = 0.25  # only look up series for characters at least this likely


def _title(words: str) -> str:
    """'frozen (disney)' -> 'Frozen (Disney)', 'nier:automata' -> 'Nier:Automata'; only first letters change."""
    return re.sub(r"(^|[\s(:/])([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), words)


def display_name(model_tag: str, category: str, s: Settings) -> str:
    name = model_tag
    if category == taggers.RATING:
        name = "rating:" + name.removeprefix("rating:")
    if s.underscores_to_spaces and name not in KAOMOJI and len(name) > 3:
        name = name.replace("_", " ")
    if s.title_case and name not in KAOMOJI:
        name = _title(name)
    return s.tag_prefix + name


def find_tag(client: StashClient, booru: str | None, name: str, category: str, s: Settings,
             ask_danbooru: bool = False) -> dict | None:
    """The Stash tag for a model tag: by its name or an alias, else by another name Danbooru
    gives the same tag (the model says braids, Stash has Braid), so no duplicate gets created.
    ask_danbooru: look the rename up if it was never asked about (just before creating a tag)."""
    tag = client.lookup_tag(name)
    if tag or not booru:
        return tag
    if ask_danbooru:
        danbooru.ensure_renames([booru])
    for other in danbooru.same_tag_names(booru):
        tag = client.lookup_tag(display_name(other, category, s))
        if tag:
            return tag
    return None


def character_name(model_tag: str) -> tuple[str, str]:
    """'rem_(re:zero)' -> ('Rem', 're:zero'); 'hatsune_miku' -> ('Hatsune Miku', '')."""
    m = re.match(r"^(.+?)_\(([^()]+)\)$", model_tag)
    base, qualifier = (m.group(1), m.group(2)) if m else (model_tag, "")
    return _title(base.replace("_", " ").strip()), qualifier.replace("_", " ").strip()


def perf_label(p: dict) -> str:
    return f'{p["name"]} ({p["disambiguation"]})' if p.get("disambiguation") else p["name"]


def fingerprint(image: dict) -> str:
    """Identifies the file's content, so saved predictions are redone when the file changes."""
    vf = (image.get("visual_files") or [{}])[0]
    for fp in vf.get("fingerprints") or []:
        if fp.get("type") in ("md5", "oshash") and fp.get("value"):
            return f'{fp["type"]}:{fp["value"]}'
    return f'{vf.get("path")}|{vf.get("size")}|{vf.get("mod_time")}'


def is_clip(image: dict) -> bool:
    files = image.get("visual_files") or []
    return bool(files) and files[0].get("__typename") == "VideoFile"


def image_summary(img: dict) -> dict:
    vf = (img.get("visual_files") or [{}])[0]
    return {
        "id": img["id"],
        "title": img.get("title") or (vf.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1],
        "organized": img.get("organized", False),
        "rating100": img.get("rating100"),
        "tags": img.get("tags") or [],
        "performers": [{"id": p["id"], "name": perf_label(p)} for p in img.get("performers") or []],
        "width": vf.get("width"),
        "height": vf.get("height"),
        "path": vf.get("path"),
        "is_clip": is_clip(img),
        "galleries": [{"id": g["id"], "name": gallery_name(g), "path": _gallery_path(g)} for g in img.get("galleries") or []],
    }


def _gallery_path(g: dict) -> str:
    return ((g.get("files") or [{}])[0].get("path") or (g.get("folder") or {}).get("path") or "")


def gallery_name(g: dict) -> str:
    """A gallery's title, else its zip file's or folder's name (as Stash shows it)."""
    if g.get("title"):
        return g["title"]
    path = _gallery_path(g).replace("\\", "/").rstrip("/")
    return path.rsplit("/", 1)[-1] or f"Gallery {g['id']}"


def match_predictions(preds: list[dict], image: dict, s: Settings, client: StashClient,
                      series_min: float = SERIES_LOOKUP_MIN) -> list[dict]:
    """Model predictions -> suggestion items matched against Stash (image = image_summary()).
    Series are looked up for characters scoring at least series_min."""
    on_image = {t["id"] for t in image["tags"]}
    perfs_on_image = {p["id"] for p in image["performers"]}
    blacklist = {b.lower() for b in s.blacklist}
    out = []
    seen = set()
    for p in preds:
        if p["category"] == taggers.RATING and not s.include_ratings:
            continue
        if p["category"] == taggers.CHARACTER and not s.include_characters:
            continue
        if p["name"].lower() in blacklist or p["name"].replace("_", " ").lower() in blacklist:
            continue
        if p["category"] == taggers.CHARACTER:
            # Characters become performers in Stash.
            name, qualifier = character_name(p["name"])
            existing = client.lookup_performer(name, qualifier, p["name"])
            item = {
                **p, "kind": "performer",
                "display": perf_label(existing) if existing else (f"{name} ({qualifier})" if qualifier else name),
                "match_id": existing["id"] if existing else None,
                "on_image": bool(existing and existing["id"] in perfs_on_image),
                "new_name": name, "new_disambiguation": qualifier,
                "threshold": s.character_threshold,
            }
        else:
            name = display_name(p["name"], p["category"], s)
            existing = find_tag(client, p["name"], name, p["category"], s)
            item = {
                **p, "kind": "tag",
                "display": existing["name"] if existing else name,
                "match_id": existing["id"] if existing else None,
                "on_image": bool(existing and existing["id"] in on_image),
                "threshold": s.threshold,
            }
        key = (item["kind"], item["match_id"] or item["display"].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    if s.suggest_series and s.include_characters:
        out = _add_series(out, preds, s, client, on_image, seen, series_min)
    return out


def _add_series(out: list[dict], preds: list[dict], s: Settings, client: StashClient,
                on_image: set[str], seen: set, series_min: float) -> list[dict]:
    """Add series (copyright) suggestions for the detected characters, via Danbooru."""
    chars = [p for p in preds if p["category"] == taggers.CHARACTER and p["score"] >= series_min][:5]
    if not chars:
        return out
    with ThreadPoolExecutor(max_workers=len(chars)) as ex:
        found = list(ex.map(lambda p: danbooru.series_for(p["name"]), chars))
    blacklist = {b.lower().replace(" ", "_") for b in s.blacklist}
    series: dict[tuple, dict] = {}
    for char, entries in zip(chars, found):
        for entry in entries or []:
            if entry["name"].lower() in blacklist:
                continue
            candidates = danbooru.series_name_candidates(entry["name"])
            existing = (next((t for t in map(client.lookup_tag, (s.tag_prefix + c for c in candidates)) if t), None)
                        # or another name Danbooru gives it (Stash has Konosuba): as for the model's own tags
                        or find_tag(client, entry["name"], s.tag_prefix + candidates[0], "general", s))
            name = s.tag_prefix + (_title(candidates[-1]) if s.title_case else candidates[-1])
            key = ("tag", existing["id"] if existing else name.lower())
            if key in seen and key not in series:
                continue  # the model suggested this tag directly
            item = series.get(key)
            if item is None or char["score"] > item["score"]:
                series[key] = item = {
                    "name": entry["name"], "category": "copyright", "kind": "tag", "score": char["score"],
                    "display": existing["name"] if existing else name,
                    "match_id": existing["id"] if existing else None,
                    "on_image": bool(existing and existing["id"] in on_image),
                    "threshold": s.character_threshold,
                    "via": [], "frequency": entry["frequency"],
                }
            item["via"].append(char["name"])
    if not series:
        return out
    seen.update(series)
    return sorted(out + list(series.values()), key=lambda p: -p["score"])
