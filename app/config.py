"""Settings, stored in config.json at the project root (editable from the web UI)."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("BOORUTAGGER_CONFIG", ROOT / "config.json"))
MODELS_DIR = Path(os.environ.get("BOORUTAGGER_MODELS", ROOT / "models"))


@dataclass
class Settings:
    stash_url: str = "http://localhost:9999"
    stash_api_key: str = ""
    model: str = "wd-vit-tagger-v3"
    # Default confidence needed for a general tag to be pre-checked.
    threshold: float = 0.35
    # Character tags are pre-checked only above this confidence.
    character_threshold: float = 0.85
    # Character tags from the model are matched to (or created as) Stash performers.
    include_characters: bool = True
    create_missing_performers: bool = True
    include_ratings: bool = False
    # "long_hair" -> "long hair"
    underscores_to_spaces: bool = True
    # "long hair" -> "Long Hair" (matching existing tags is case-insensitive anyway)
    title_case: bool = False
    # Prepended to every tag name created/matched, e.g. "booru:".
    tag_prefix: str = ""
    # Create tags in Stash that do not exist yet (otherwise they are skipped).
    create_missing_tags: bool = True
    # Set the image "organized" flag on save.
    mark_organized: bool = False
    # Optional tag added to every image you save, e.g. "AI Tagged".
    marker_tag: str = ""
    # Hover cards fall back to the Danbooru wiki when Stash has no description
    # (sends the tag name to danbooru.donmai.us).
    danbooru_descriptions: bool = True
    # Tags the app creates get their description from the Danbooru wiki (when it has a page).
    danbooru_tag_descriptions: bool = True
    # Suggest series (copyright) tags for detected characters, looked up on Danbooru.
    suggest_series: bool = True
    # Optional parent tag for series tags the app creates, e.g. "Copyright".
    series_parent_tag: str = ""
    # Model tag names that are never suggested.
    blacklist: list[str] = field(default_factory=list)
    # How ratings are entered in the tagger: stars5 | stars10 | decimal (0.0-10.0).
    # Stash always stores rating100 (0-100); 5 stars = 20 each, 10 stars = 10 each.
    rating_system: str = "decimal"
    # Per-tag overrides, per model: {model: {"tag:long_hair": {"threshold": 0.7, "no_auto": true}}}.
    # Keys are "<kind>:<model tag>" with kind tag / performer / series (see app/feedback.py).
    tag_rules: dict = field(default_factory=dict)


_lock = threading.Lock()
_settings: Settings | None = None


def _coerce(data: dict) -> Settings:
    known = {f.name: f for f in fields(Settings)}
    defaults = Settings()
    kwargs = {}
    for name, f in known.items():
        if name not in data:
            continue
        value = data[name]
        default = getattr(defaults, name)
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, float):
            value = float(value)
        elif isinstance(default, dict):
            value = value if isinstance(value, dict) else {}
        elif isinstance(default, list):
            if isinstance(value, str):
                value = [v.strip() for v in value.replace("\n", ",").split(",")]
            value = [str(v).strip() for v in value if str(v).strip()]
        else:
            value = str(value).strip()
        kwargs[name] = value
    s = Settings(**kwargs)
    s.stash_url = s.stash_url.rstrip("/")
    # Environment variables override the file (handy for Docker).
    if os.environ.get("STASH_URL"):
        s.stash_url = os.environ["STASH_URL"].rstrip("/")
    if os.environ.get("STASH_API_KEY"):
        s.stash_api_key = os.environ["STASH_API_KEY"]
    return s


def get_settings() -> Settings:
    global _settings
    with _lock:
        if _settings is None:
            data = {}
            if CONFIG_PATH.exists():
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _settings = _coerce(data)
        return _settings


def save_settings(data: dict) -> Settings:
    global _settings
    current = asdict(get_settings())
    current.update(data)
    new = _coerce(current)
    with _lock:
        CONFIG_PATH.write_text(json.dumps(asdict(new), indent=2), encoding="utf-8")
        _settings = new
    return new
