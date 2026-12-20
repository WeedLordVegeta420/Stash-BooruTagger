"""Editing a studio, performer or tag on its Library page (the Edit form, as on a gallery's page):
only the fields sent change; new tags, parent studios, and parent or child tags are made first; the
picture is set from a web address or a file (a data: URL), or cleared."""
from __future__ import annotations

import re

from . import library, tagview
from .stash import StashClient

GENDERS = ("MALE", "FEMALE", "TRANSGENDER_MALE", "TRANSGENDER_FEMALE", "INTERSEX", "NON_BINARY", "")
MAX_PICTURE = 20 * 1024 * 1024  # (a data: URL's length; Stash keeps pictures in its database)
_PICTURE_RE = re.compile(r"^(https?://\S+|data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\s]+)$", re.S)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Each kind's form fields: kind of value, and the Stash input field it goes to.
FIELDS = {
    "studio": {"name": ("name", "name"), "aliases": ("names", "aliases"), "parent": ("studio", "parent_id"),
               "tags": ("tags", "tag_ids"), "urls": ("urls", "urls"), "details": ("text", "details"),
               "picture": ("picture", "image")},
    "performer": {"name": ("name", "name"), "disambiguation": ("line", "disambiguation"),
                  "aliases": ("names", "alias_list"), "tags": ("tags", "tag_ids"), "urls": ("urls", "urls"),
                  "details": ("text", "details"), "gender": ("gender", "gender"), "birthdate": ("date", "birthdate"),
                  "country": ("line", "country"), "hair_color": ("line", "hair_color"),
                  "eye_color": ("line", "eye_color"), "height_cm": ("height", "height_cm"),
                  "picture": ("picture", "image")},
    "tag": {"name": ("name", "name"), "aliases": ("names", "aliases"), "description": ("text", "description"),
            "parents": ("tags", "parent_ids"), "children": ("tags", "child_ids"), "picture": ("picture", "image")},
}
_MUTATION = {"studio": ("studioUpdate", "StudioUpdateInput"), "performer": ("performerUpdate", "PerformerUpdateInput"),
             "tag": ("tagUpdate", "TagUpdateInput")}


def _names(values, own: str = "") -> list[str]:
    """Aliases: trimmed, each once, case aside, and not the name itself."""
    own = " ".join(str(own or "").split())
    out, seen = [], {own.casefold()} if own else set()
    for v in values or []:
        v = " ".join(str(v).split())
        if v and v.casefold() not in seen:
            seen.add(v.casefold())
            out.append(v)
    return out


def _value(client: StashClient, kind: str, entity_id: str, field: str, value, changes: dict, made: dict):
    if kind == "name":
        name = " ".join(str(value or "").split())
        if not name:
            raise ValueError("It needs a name")
        return name
    if kind == "line":
        return " ".join(str(value or "").split()) or None
    if kind == "text":
        return (value or "").strip() or None
    if kind == "names":
        return _names(value, changes.get("name") or "")
    if kind == "urls":
        return list(dict.fromkeys(u.strip() for u in value or [] if u and u.strip()))
    if kind == "date":
        date = (value or "").strip()
        if date and not _DATE_RE.match(date):
            raise ValueError("Give the birthdate as YYYY-MM-DD")
        return date or None
    if kind == "gender":
        if (value or "") not in GENDERS:
            raise ValueError(f"Unknown gender {value!r}")
        return value or None
    if kind == "height":
        if value in (None, ""):
            return None
        try:
            cm = int(value)
        except (TypeError, ValueError):
            raise ValueError("Give the height in whole centimetres") from None
        if not 30 <= cm <= 300:
            raise ValueError("Give the height in centimetres (30 to 300)")
        return cm
    if kind == "picture":
        if not value:
            return None  # (null clears it in Stash)
        if len(value) > MAX_PICTURE:
            raise ValueError("That picture is too large (20 MB at most)")
        if not _PICTURE_RE.match(value):
            raise ValueError("A picture is a web address (http…) or an image file")
        return value
    if kind == "studio":
        if not value:
            return None
        sid = library._entry_id(client, "studio", value, made)
        if sid == entity_id:
            raise ValueError("A studio can't be its own parent")
        return sid
    if kind == "tags":
        ids = list(dict.fromkeys(library._entry_id(client, "tag", e, made) for e in value or []))
        if field in ("parents", "children") and entity_id in ids:
            raise ValueError("A tag can't be its own parent or child")
        return ids
    raise AssertionError(kind)


def edit(client: StashClient, kind: str, entity_id: str, changes: dict) -> dict:
    """Save the Edit form for a studio, performer or tag. Unknown fields are refused; returns what
    was made in Stash on the way (new tags, a new parent studio)."""
    fields = FIELDS[kind]
    unknown = set(changes) - set(fields)
    if unknown:
        raise ValueError(f"Can't change {', '.join(sorted(unknown))} on a {kind}")
    op = {"studio": "findStudio", "performer": "findPerformer", "tag": "findTag"}[kind]
    exists = client.gql(f"query($id: ID!) {{ {op}(id: $id) {{ id name }} }}", {"id": entity_id})[op]
    if exists is None:
        raise LookupError(f"No such {kind}")
    if "aliases" in changes and "name" not in changes:
        changes = {**changes, "name": exists["name"]}  # (to leave the name itself out of the aliases)
        keep_name = True
    else:
        keep_name = False
    # Checked before anything is made in Stash: plain fields first, then the ones that may make entries.
    order = sorted(changes, key=lambda f: fields[f][0] in ("studio", "tags"))
    made: dict = {}
    inp: dict = {"id": entity_id}
    for field in order:
        if keep_name and field == "name":
            continue
        value_kind, target = fields[field]
        inp[target] = _value(client, value_kind, entity_id, field, changes[field], changes, made)
    if "parent_ids" in inp and "child_ids" in inp and set(inp["parent_ids"]) & set(inp["child_ids"]):
        raise ValueError("A tag can't be both a parent and a child of the same tag")
    if len(inp) > 1:
        op, itype = _MUTATION[kind]
        client.gql(f"mutation($i: {itype}!) {{ {op}(input: $i) {{ id }} }}", {"i": inp})
    _forget(client, kind)
    return made


def _forget(client: StashClient, kind: str) -> None:
    """Names, aliases and pictures may have changed: the app's own lists of them are read again."""
    if kind == "tag":
        tagview.forget()
        with client._tags_lock:
            client._tag_index = None
    elif kind == "performer":
        with client._tags_lock:
            client._perf_index = None


# ---- deleting a tag or performer, and keeping it out of tagging ---------------------------------
# A tag or performer deleted in Stash would only come back as a "missing" suggestion, so its names
# (name and aliases, in the models' form: lower case, underscores) can go on Never suggest (the
# Settings blacklist) at the same time. Deleting can't be undone: the page shows what loses it first.
_DELETE_Q = {
    "tag": "query($id: ID!) { findTag(id: $id) { id name aliases image_count gallery_count performer_count "
           "children { id } } }",
    "performer": "query($id: ID!) { findPerformer(id: $id) { id name disambiguation alias_list image_count "
                 "gallery_count } }",
}


def model_name(name: str) -> str:
    """A name as the models write tags: lower case, underscores for spaces."""
    return "_".join(str(name).strip().lower().split())


def _found(client: StashClient, kind: str, entity_id: str) -> dict | None:
    data = client.gql(_DELETE_Q[kind], {"id": entity_id})
    return data["findTag" if kind == "tag" else "findPerformer"]


def delete_preview(client: StashClient, kind: str, entity_id: str) -> dict | None:
    """What deleting it means: its counts, and the names Never suggest would get (and which it has)."""
    from .config import get_settings
    e = _found(client, kind, entity_id)
    if e is None:
        return None
    names = [e["name"]] + list(e.get("aliases") or e.get("alias_list") or [])
    hidden = {model_name(b) for b in get_settings().blacklist}
    out, seen = [], set()
    for n in names:
        m = model_name(n)
        if m and m not in seen:
            seen.add(m)
            out.append({"name": m, "hidden": m in hidden})
    return {"id": e["id"], "name": e["name"], "images": e.get("image_count") or 0,
            "galleries": e.get("gallery_count") or 0, "performers": e.get("performer_count") or 0,
            "children": len(e.get("children") or []), "names": out}


def delete(client: StashClient, kind: str, entity_id: str, hide: list[str]) -> dict:
    """Put these names on Never suggest, then delete it in Stash."""
    from .config import get_settings, save_settings
    from . import gallerytags
    if _found(client, kind, entity_id) is None:
        raise LookupError(f"No such {kind}")
    s = get_settings()
    have = {model_name(b) for b in s.blacklist}
    new = [m for m in dict.fromkeys(model_name(n) for n in hide or []) if m and m not in have]
    if new:
        save_settings({"blacklist": list(s.blacklist) + new})
    op = "tagDestroy(input: {id: $id})" if kind == "tag" else "performerDestroy(input: {id: $id})"
    client.gql(f"mutation($id: ID!) {{ {op} }}", {"id": entity_id})
    tagview.forget()
    gallerytags.forget_tag_tree()
    return {"deleted": entity_id, "hidden": new}
