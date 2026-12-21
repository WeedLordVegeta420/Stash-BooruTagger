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


# Tags on nearly every gallery: who's in it and how it's framed, not what it's about.
GALLERY_NEVER_COPY = ("1girl", "2girls", "3girls", "multiple girls", "1boy", "2boys", "multiple boys", "solo",
                      "solo focus", "hetero", "looking at viewer", "blush", "smile", "open mouth",
                      "simple background", "white background")


@dataclass
class Settings:
    stash_url: str = "http://localhost:9999"
    stash_api_key: str = ""
    # The address your browser opens Stash at, for "Stash ↗" links, when the app reaches Stash at an
    # address the browser can't (e.g. http://stash:9999 inside Docker). Blank: the Stash URL.
    stash_public_url: str = ""
    model: str = "wd-vit-tagger-v3"
    # Default confidence needed for a general tag to be pre-checked.
    threshold: float = 0.35
    # Character tags are pre-checked only above this confidence.
    character_threshold: float = 0.85
    # The rules a new Tag images job starts with (Batch jobs page), and those keeping new images
    # tagged use. Changing the default model on the Settings page offers that model's suggested
    # values for these and the two thresholds above (taggers.ModelInfo.suggested).
    batch_mode: str = "dry_run"  # dry_run | auto_review | auto_only (batch.MODES)
    batch_limit: int = 200  # images; 0: every matching image
    batch_auto_threshold: str = "0.85"  # blank: never auto-apply
    batch_auto_character_threshold: str = "0.95"  # blank: never auto-apply
    batch_auto_create_threshold: str = ""  # blank: never create
    batch_review_min_confident: int = 3
    batch_review_new: bool = True
    batch_review_uncertain_characters: bool = True
    batch_gallery_performers: bool = True  # accept a performer most of the image's gallery has
    batch_gallery_performer_threshold: str = ""  # ...scored at least this (blank: the character threshold)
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
    # New tags the app creates go under the parent tag of the Danbooru tag group that lists them,
    # once that group is mapped on the Tag hierarchy page (through a "tag group:" alias).
    place_new_tags_in_groups: bool = False
    # Model tag names that are never suggested.
    blacklist: list[str] = field(default_factory=list)
    # How ratings are entered in the tagger: stars5 | stars10 | decimal (0.0-10.0).
    # Stash always stores rating100 (0-100); 5 stars = 20 each, 10 stars = 10 each.
    rating_system: str = "decimal"
    # Blur every image and video in the app (an NSFW filter, e.g. for screenshots).
    blur_images: bool = False
    # Stash's "O" counter on images: shown and added in the reader. Off, the app never shows or
    # changes it (for a purely SFW setup).
    o_counter: bool = True
    # The reader's defaults for every gallery (each gallery can keep its own, chosen in the reader).
    reader_direction: str = "ltr"      # ltr (Western) | rtl (manga: right to left)
    reader_mode: str = "single"        # single | double (two pages side by side) | webtoon (one vertical strip)
    reader_fit: str = "height"         # height | width | original
    reader_cover_alone: bool = True    # in double mode, the first page on its own
    # The Library's Dashboard tab and its sections (with it off, the Library opens on Galleries).
    library_dashboard: bool = True
    # Backups of the app's own data (Settings → Backup). Folder blank: a "backups" folder next to the
    # database. Automatic ones every so many hours (0: off), keeping the newest few.
    backup_dir: str = ""
    backup_every_hours: int = 0
    backup_keep: int = 3
    # Settings → Storage: a finished tagging job's plans (what it decided for each image) are dropped
    # this many days after it ended, apart from images still waiting for review (0: never).
    trim_plans_days: int = 30
    dashboard_continue: bool = True    # Continue reading
    dashboard_finished: bool = True    # Recently finished
    dashboard_want: bool = True        # Want to read (the queue)
    dashboard_on_deck: bool = True     # On Deck (the next part of each series you've started)
    want_remove_finished: bool = True  # a gallery leaves Want to Read once finished
    dashboard_stats: bool = True       # Reading statistics
    # A gallery left partway this many days drops off Continue reading (0: never); reading it brings it back.
    continue_days: int = 60
    # Copying image tags up to galleries (app/gallerytags.py): a tag (or performer) goes on a gallery
    # when it's on at least gallery_tag_pct % of the gallery's tagged images, and only once at least
    # gallery_tagged_pct % of its images, and gallery_min_tagged of them, are tagged.
    gallery_tag_pct: int = 50
    gallery_tagged_pct: int = 50
    gallery_min_tagged: int = 5
    # Copying performers to galleries: the same rule, with its own (usually much lower) share.
    gallery_performer_pct: int = 25
    gallery_performer_tagged_pct: int = 50
    gallery_performer_min_tagged: int = 5
    # Copying image tags to studios and performers (app/ownertags.py): a tag goes on one when it's on
    # at least owner_tag_pct % of its tagged images, once it has owner_min_tagged tagged images (or
    # owner_small_pct % of its images tagged, when that's fewer).
    owner_tag_pct: int = 50
    owner_min_tagged: int = 50
    owner_small_pct: int = 50
    # Tags never copied to galleries, studios or performers (on almost all, so no use for finding one).
    # Never copied to galleries and studios (gallery_*) or to performers (performer_*): just these
    # tags (*_never_copy), or these with all their descendants (*_never_copy_tree).
    gallery_never_copy: list[str] = field(default_factory=lambda: list(GALLERY_NEVER_COPY))
    gallery_never_copy_tree: list[str] = field(default_factory=list)
    performer_never_copy: list[str] = field(default_factory=lambda: list(GALLERY_NEVER_COPY))
    performer_never_copy_tree: list[str] = field(default_factory=list)
    gallery_remove_never: bool = False  # copy jobs also take off never-copy tags earlier copy jobs added
    # Keeping new images tagged (app/keeptagged.py): every keep_tagged_every minutes, look for images
    # added to Stash since the last automatic job; once none have arrived for keep_tagged_quiet minutes,
    # tag them in a batch job (and then copy tags up to their galleries). Only between
    # keep_tagged_from and keep_tagged_until ("HH:MM", both blank: any time).
    keep_tagged: bool = False
    keep_tagged_every: int = 15
    keep_tagged_quiet: int = 10
    keep_tagged_from: str = ""
    keep_tagged_until: str = ""
    # Rating galleries, performers and studios from their rated images (app/autorate.py): weights
    # (as if that many more ratings at the library's average), the fewest ratings to rate from, and
    # boosts in rating points per ln(1 + count). Kept up to date once a ratings job has applied.
    rating_gallery_weight: float = 3.0
    rating_owner_weight: float = 5.0
    rating_min_pages: int = 3
    rating_min_galleries: int = 2
    rating_favorite_boost: float = 0.1
    rating_o_boost: float = 0.1
    rating_read_boost: float = 0.1
    rating_self_favorite_boost: float = 0.3  # flat, for a favorite gallery, performer or studio
    rating_keep_updated: bool = True
    rating_check_every: int = 60   # minutes between checks for ratings made in Stash (0: never)
    # Per-tag overrides, per model: {model: {"tag:long_hair": {"threshold": 0.7, "no_auto": true}}}.
    # Keys are "<kind>:<model tag>" with kind tag / performer / series (see app/feedback.py).
    tag_rules: dict = field(default_factory=dict)


_lock = threading.Lock()
_settings: Settings | None = None

# Environment variables that override a setting (handy for Docker). They win over config.json and
# are never written into it; the Settings page shows them as fixed.
ENV_VARS = {"stash_url": "STASH_URL", "stash_api_key": "STASH_API_KEY", "stash_public_url": "STASH_PUBLIC_URL"}


def env_overrides() -> dict:
    return {name: os.environ[var] for name, var in ENV_VARS.items() if os.environ.get(var)}


# Settings that start as a copy of another one when first added (the performers' never-copy lists
# began as the one set of lists for galleries, studios and performers alike).
SEEDED_FROM = {"performer_never_copy": "gallery_never_copy", "performer_never_copy_tree": "gallery_never_copy_tree"}


# Models the app no longer offers: a setting naming one goes back to the default model.
REMOVED_MODELS = {"deepdanbooru", "wd-convnext-tagger-v3", "wd-vit-large-tagger-v3"}


def _coerce(data: dict) -> Settings:
    data = {**{new: data[old] for new, old in SEEDED_FROM.items() if new not in data and old in data}, **data}
    for name in ("batch_auto_threshold", "batch_auto_character_threshold"):  # (saved as numbers before)
        if isinstance(data.get(name), (int, float)) and not isinstance(data.get(name), bool):
            data = {**data, name: f"{data[name]:g}"}
    if data.get("model") in REMOVED_MODELS:
        data = {k: v for k, v in data.items() if k != "model"}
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
        elif isinstance(default, int):
            try:
                value = int(float(value))
            except (TypeError, ValueError):
                value = default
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
    s.stash_public_url = s.stash_public_url.rstrip("/")
    return s


def _read_file() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}


def _with_env(file_data: dict) -> Settings:
    return _coerce({**file_data, **env_overrides()})


def get_settings() -> Settings:
    global _settings
    with _lock:
        if _settings is None:
            _settings = _with_env(_read_file())
        return _settings


def save_settings(data: dict) -> Settings:
    """Save changed settings. Ones set by environment variables keep their file value."""
    global _settings
    fixed = env_overrides()
    with _lock:
        current = asdict(_coerce(_read_file()))
        current.update({k: v for k, v in data.items() if k not in fixed})
        stored = _coerce(current)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(asdict(stored), indent=2), encoding="utf-8")
        _settings = _with_env(asdict(stored))
        return _settings
