"""Minimal client for the Stash GraphQL API."""
from __future__ import annotations

import re
import threading
import time

import httpx

from .config import Settings

# Every tag (or performer) with its image count takes Stash many seconds on a large library, so the
# full tag list is asked for once and shared (TAGS_SECONDS), by every client, until the app changes
# a tag or performer in Stash: each such change moves the generation on.
TAGS_SECONDS = 60
_STRUCTURE_CHANGE = re.compile(r"^\s*mutation[^{]*\{\s*(tag|performer|bulkTag|bulkPerformer)", re.I)
_generation = [0]
_links_lock = threading.Lock()
_links: dict[str, tuple[int, float, list[dict]]] = {}  # Stash URL -> (generation, when, tags)


def structure_generation() -> int:
    """Moves on whenever the app creates, changes, merges or deletes a tag or performer."""
    return _generation[0]


class StashError(RuntimeError):
    pass


IMAGE_FIELDS = """
  id
  title
  organized
  rating100
  paths { thumbnail image }
  tags { id name }
  performers { id name disambiguation }
  visual_files {
    __typename
    ... on ImageFile { path width height size mod_time fingerprints { type value } }
    ... on VideoFile { path width height size mod_time fingerprints { type value } }
  }
"""

# For the tagging page: also the galleries an image is in (most are untitled zip files, named by
# their file). Kept out of batch jobs' queries, which don't need them.
IMAGE_FIELDS_UI = IMAGE_FIELDS + """
  galleries { id title files { path } folder { path } }
"""


class StashClient:
    def __init__(self, settings: Settings):
        self.url = settings.stash_url
        headers = {"Accept": "application/json"}
        if settings.stash_api_key:
            headers["ApiKey"] = settings.stash_api_key
        self.http = httpx.Client(headers=headers, timeout=60, follow_redirects=True)
        self._tags_lock = threading.Lock()
        self._tag_index: dict[str, dict] | None = None
        self._tag_index_time = 0.0
        self._perf_index: dict[str, list[dict]] | None = None
        self._perf_index_time = 0.0

    def close(self):
        self.http.close()

    # ---- low level -------------------------------------------------------
    def gql(self, query: str, variables: dict | None = None) -> dict:
        try:
            r = self.http.post(f"{self.url}/graphql", json={"query": query, "variables": variables or {}})
        except httpx.HTTPError as e:
            raise StashError(f"Cannot reach Stash at {self.url}: {e}") from e
        if r.status_code in (401, 403):
            raise StashError("Stash rejected the request: check the API key.")
        if r.status_code >= 400:
            raise StashError(f"Stash returned HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        if _STRUCTURE_CHANGE.match(query):  # (even a failed one may have changed something)
            _generation[0] += 1
        if body.get("errors"):
            raise StashError("; ".join(e.get("message", str(e)) for e in body["errors"]))
        return body["data"]

    def fetch_bytes(self, url: str) -> tuple[bytes, str]:
        """Download an image/thumbnail URL that Stash handed out (needs the API key)."""
        r = self.http.get(url)
        if r.status_code >= 400:
            raise StashError(f"Failed to download {url}: HTTP {r.status_code}")
        return r.content, r.headers.get("content-type", "application/octet-stream")

    def fetch_if_image(self, url: str) -> tuple[bytes, str] | None:
        """Download url only if it is an image (Stash serves the video itself as the
        "thumbnail" of clips that have no generated thumbnail)."""
        r = self.open_stream(url)
        try:
            ctype = r.headers.get("content-type", "")
            if not ctype.startswith("image/"):
                return None
            return r.read(), ctype
        finally:
            r.close()

    def open_stream(self, url: str, range_header: str | None = None) -> httpx.Response:
        """Start a streamed GET; the caller must close the response."""
        headers = {"Range": range_header} if range_header else {}
        try:
            r = self.http.send(self.http.build_request("GET", url, headers=headers), stream=True)
        except httpx.HTTPError as e:
            raise StashError(f"Cannot reach Stash at {self.url}: {e}") from e
        if r.status_code >= 400 and r.status_code != 416:
            r.close()
            raise StashError(f"Failed to download {url}: HTTP {r.status_code}")
        return r

    # ---- queries ---------------------------------------------------------
    def version(self) -> str:
        return self.gql("{ version { version } }")["version"]["version"]

    @staticmethod
    def image_filter(mode: str, exclude_tag_id: str | None = None, gallery: str | None = None) -> dict:
        """The filter for a list mode (and only one gallery's images, when given)."""
        image_filter: dict = {}
        if gallery:
            image_filter["galleries"] = {"value": [str(gallery)], "modifier": "INCLUDES"}
        if mode == "untagged":
            image_filter["tag_count"] = {"value": 0, "modifier": "EQUALS"}
        elif mode == "unorganized":
            image_filter["organized"] = False
        elif mode == "noperformers":
            image_filter["performer_count"] = {"value": 0, "modifier": "EQUALS"}
        if exclude_tag_id:
            image_filter["tags"] = {"value": [exclude_tag_id], "modifier": "EXCLUDES", "depth": 0}
        return image_filter

    def newest_images_above(self, after_id: int) -> tuple[int, int | None]:
        """(how many images have an id above after_id, the highest id): what's been added since."""
        data = self.gql("""query($v: Int!) { findImages(filter: {per_page: 1, sort: "id", direction: DESC},
            image_filter: {id: {value: $v, modifier: GREATER_THAN}}) { count images { id } } }""", {"v": after_id})
        found = data["findImages"]
        return found["count"], int(found["images"][0]["id"]) if found["images"] else None

    def count_images_between(self, mode: str, exclude_tag_id: str | None, after_id: int, upto_id: int) -> int:
        image_filter = self.image_filter(mode, exclude_tag_id)
        image_filter["id"] = {"value": after_id + 1, "value2": upto_id, "modifier": "BETWEEN"}
        data = self.gql("query($i: ImageFilterType) { findImages(filter: {per_page: 0}, image_filter: $i) { count } }",
                        {"i": image_filter})
        return data["findImages"]["count"]

    def count_images_after(self, after_id: int, mode: str, query: str, exclude_tag_id: str | None = None,
                           upto_id: int | None = None, gallery: str | None = None) -> int:
        """How many images find_images_after would still list from after_id (to upto_id)."""
        image_filter = self.image_filter(mode, exclude_tag_id, gallery)
        image_filter["id"] = ({"value": after_id + 1, "value2": upto_id, "modifier": "BETWEEN"} if upto_id is not None
                              else {"value": after_id, "modifier": "GREATER_THAN"})
        filt = {"per_page": 0, **({"q": query} if query else {})}
        data = self.gql("query($f: FindFilterType, $i: ImageFilterType) { findImages(filter: $f, image_filter: $i) { count } }",
                        {"f": filt, "i": image_filter})
        return data["findImages"]["count"]

    def find_images_after(self, after_id: int, per_page: int, mode: str, query: str,
                          exclude_tag_id: str | None = None, gallery: str | None = None) -> list[dict]:
        """Next images by ascending id (keyset paging: resumable, and unaffected by
        images leaving the filter as they get tagged)."""
        image_filter = self.image_filter(mode, exclude_tag_id, gallery)
        image_filter["id"] = {"value": after_id, "modifier": "GREATER_THAN"}
        filt = {"page": 1, "per_page": per_page, "sort": "id", "direction": "ASC"}
        if query:
            filt["q"] = query
        data = self.gql(
            f"""query($f: FindFilterType, $i: ImageFilterType) {{
                  findImages(filter: $f, image_filter: $i) {{ images {{ {IMAGE_FIELDS} }} }}
                }}""",
            {"f": filt, "i": image_filter},
        )
        return data["findImages"]["images"]

    def find_images(self, page: int, per_page: int, mode: str, query: str, sort: str, direction: str,
                    exclude_tag_id: str | None = None, with_count: bool = True,
                    fields: str = IMAGE_FIELDS, gallery: str | None = None) -> dict:
        """A page of images, and the total. Counting is the slow half on a big library (Stash
        counts every match), so with_count=False skips it: count is then None."""
        image_filter = self.image_filter(mode, exclude_tag_id, gallery)
        filt = {"page": page, "per_page": per_page, "sort": sort, "direction": direction}
        if query:
            filt["q"] = query
        data = self.gql(
            f"""query($f: FindFilterType, $i: ImageFilterType) {{
                  findImages(filter: $f, image_filter: $i) {{ {"count" if with_count else ""} images {{ {fields} }} }}
                }}""",
            {"f": filt, "i": image_filter},
        )["findImages"]
        return {"count": data.get("count"), "images": data["images"]}

    def count_images(self, mode: str, query: str, exclude_tag_id: str | None = None, gallery: str | None = None) -> int:
        filt = {"per_page": 0, "q": query} if query else {"per_page": 0}
        return self.gql("query($f: FindFilterType, $i: ImageFilterType) { findImages(filter: $f, image_filter: $i) { count } }",
                        {"f": filt, "i": self.image_filter(mode, exclude_tag_id, gallery)})["findImages"]["count"]

    # ---- library folders (the folder picker) -----------------------------------
    def library_roots(self) -> list[str]:
        """Stash's library folders that may hold images."""
        data = self.gql("{ configuration { general { stashes { path excludeImage } } } }")
        return [s["path"] for s in data["configuration"]["general"]["stashes"] if not s.get("excludeImage")]

    def directory(self, path: str) -> dict:
        """{path, parent, directories} of a folder on the Stash server."""
        return self.gql("query($p: String) { directory(path: $p) { path parent directories } }", {"p": path})["directory"]

    @staticmethod
    def library_root_of(path: str, roots: list[str]) -> str | None:
        """The library folder `path` is in (or is), or None if it is outside every library.
        Paths with ".." are refused rather than resolved."""
        def windows(p: str) -> bool:
            return bool(re.match(r"^[A-Za-z]:", p)) or p.startswith("\\\\")

        def norm(p: str, win: bool) -> str:
            return p.replace("/", "\\").rstrip("\\").casefold() if win else p.rstrip("/")

        if not path or ".." in re.split(r"[\\/]", path):
            return None
        for root in roots:
            win = windows(root)
            sep = "\\" if win else "/"
            p, r = norm(path, win), norm(root, win)
            if p == r or p.startswith(r + sep):
                return root
        return None

    def tag_details(self, tag_id: str) -> dict | None:
        return self.gql("query($id: ID!) { findTag(id: $id) { id name description image_path aliases } }",
                        {"id": tag_id})["findTag"]

    def performer_details(self, performer_id: str) -> dict | None:
        return self.gql(
            "query($id: ID!) { findPerformer(id: $id) { id name disambiguation details image_path alias_list } }",
            {"id": performer_id},
        )["findPerformer"]

    def tag_in_use(self, tag_id: str) -> bool | None:
        """Whether anything in Stash still uses the tag (None if it no longer exists)."""
        t = self.gql("""query($id: ID!) { findTag(id: $id) { scene_count scene_marker_count image_count
                        gallery_count performer_count studio_count group_count child_count } }""",
                     {"id": tag_id})["findTag"]
        return None if t is None else any(t.values())

    def performer_in_use(self, performer_id: str) -> bool | None:
        p = self.gql("query($id: ID!) { findPerformer(id: $id) { scene_count image_count gallery_count group_count } }",
                     {"id": performer_id})["findPerformer"]
        return None if p is None else any(p.values())

    def add_tag_alias(self, tag_id: str, alias: str) -> dict:
        t = self.gql("query($id: ID!) { findTag(id: $id) { id name aliases } }", {"id": tag_id})["findTag"]
        if t is None:
            raise StashError(f"Tag {tag_id} no longer exists")
        aliases = t.get("aliases") or []
        if alias.lower() != t["name"].lower() and alias.lower() not in (a.lower() for a in aliases):
            self.gql("mutation($i: TagUpdateInput!) { tagUpdate(input: $i) { id } }",
                     {"i": {"id": tag_id, "aliases": aliases + [alias]}})
        entry = {"id": t["id"], "name": t["name"]}
        with self._tags_lock:
            if self._tag_index is not None:
                self._tag_index.setdefault(alias.strip().lower(), entry)
        return entry

    def remove_tag_alias(self, tag_id: str, alias: str) -> None:
        t = self.gql("query($id: ID!) { findTag(id: $id) { id aliases } }", {"id": tag_id})["findTag"]
        if t is None:
            return
        aliases = [a for a in t.get("aliases") or [] if a.lower() != alias.lower()]
        if len(aliases) != len(t.get("aliases") or []):
            self.gql("mutation($i: TagUpdateInput!) { tagUpdate(input: $i) { id } }",
                     {"i": {"id": tag_id, "aliases": aliases}})
            with self._tags_lock:
                if self._tag_index is not None:
                    self._tag_index.pop(alias.strip().lower(), None)

    def add_performer_alias(self, performer_id: str, alias: str) -> dict:
        p = self.gql("query($id: ID!) { findPerformer(id: $id) { id name disambiguation alias_list } }",
                     {"id": performer_id})["findPerformer"]
        if p is None:
            raise StashError(f"Performer {performer_id} no longer exists")
        aliases = p.get("alias_list") or []
        if alias.lower() not in (a.lower() for a in aliases) and alias.lower() != p["name"].lower():
            self.gql("mutation($i: PerformerUpdateInput!) { performerUpdate(input: $i) { id } }",
                     {"i": {"id": performer_id, "alias_list": aliases + [alias]}})
        entry = {"id": p["id"], "name": p["name"], "disambiguation": p.get("disambiguation") or ""}
        with self._tags_lock:
            if self._perf_index is not None:
                for key in (alias.strip().lower(), alias.replace("_", " ").strip().lower()):
                    self._perf_index.setdefault(key, []).insert(0, entry)
        return entry

    def destroy_tag(self, tag_id: str) -> None:
        self.gql("mutation($id: ID!) { tagDestroy(input: {id: $id}) }", {"id": tag_id})
        with self._tags_lock:
            if self._tag_index is not None:
                self._tag_index = {k: v for k, v in self._tag_index.items() if v["id"] != tag_id}

    def destroy_performer(self, performer_id: str) -> None:
        self.gql("mutation($id: ID!) { performerDestroy(input: {id: $id}) }", {"id": performer_id})
        with self._tags_lock:
            if self._perf_index is not None:
                self._perf_index = {k: [p for p in v if p["id"] != performer_id] for k, v in self._perf_index.items()}

    def set_rating(self, ids: list[str], rating100: int | None) -> None:
        """Set (or, with None, clear) the rating of several images."""
        if rating100 is not None:
            self.gql("mutation($i: BulkImageUpdateInput!) { bulkImageUpdate(input: $i) { id } }",
                     {"i": {"ids": ids, "rating100": max(0, min(100, int(rating100)))}})
            return
        for image_id in ids:  # the bulk update can't clear a value
            self.gql("mutation($i: ImageUpdateInput!) { imageUpdate(input: $i) { id } }",
                     {"i": {"id": image_id, "rating100": None}})

    def image_marks(self, image_id: str) -> dict | None:
        """An image's rating and O count."""
        return self.gql("query($id: ID!) { findImage(id: $id) { id rating100 o_counter tags { id name } } }", {"id": image_id})["findImage"]

    def gallery_o_counts(self, gallery_id: str) -> dict[str, int]:
        """{image id: O count} for a gallery's images with any."""
        data = self.gql("""query($g: [ID!]) { findImages(filter: {per_page: -1}, image_filter: {
            galleries: {value: $g, modifier: INCLUDES}, o_counter: {value: 0, modifier: GREATER_THAN}}) {
            images { id o_counter } } }""", {"g": [gallery_id]})
        return {img["id"]: img["o_counter"] for img in data["findImages"]["images"] if img.get("o_counter")}

    def galleries_o_totals(self, gallery_ids: list[str]) -> dict[str, int]:
        """{gallery id: its images' O counts added up}, for galleries with any (one query: only
        images with an O come back)."""
        if not gallery_ids:
            return {}
        data = self.gql("""query($g: [ID!]) { findImages(filter: {per_page: -1}, image_filter: {
            galleries: {value: $g, modifier: INCLUDES}, o_counter: {value: 0, modifier: GREATER_THAN}}) {
            images { o_counter galleries { id } } } }""", {"g": gallery_ids})
        wanted, totals = set(gallery_ids), {}
        for img in data["findImages"]["images"]:
            for g in img.get("galleries") or []:
                if g["id"] in wanted:
                    totals[g["id"]] = totals.get(g["id"], 0) + (img.get("o_counter") or 0)
        return totals

    def all_galleries_o_totals(self) -> dict[str, int]:
        """{gallery id: its images' O counts added up}, for every gallery with any (one query over
        the images with an O)."""
        data = self.gql("""{ findImages(filter: {per_page: -1}, image_filter: {
            o_counter: {value: 0, modifier: GREATER_THAN}}) { images { o_counter galleries { id } } } }""")
        totals: dict[str, int] = {}
        for img in data["findImages"]["images"]:
            for g in img.get("galleries") or []:
                totals[g["id"]] = totals.get(g["id"], 0) + (img.get("o_counter") or 0)
        return totals

    def change_o(self, image_id: str, up: bool) -> int:
        """Add an O to an image (or take one off); returns its new count."""
        op = "imageIncrementO" if up else "imageDecrementO"
        return self.gql(f"mutation($id: ID!) {{ {op}(id: $id) }}", {"id": image_id})[op]

    def get_images(self, ids: list[str], fields: str = IMAGE_FIELDS) -> list[dict]:
        """Several images by id, in the order given (deleted ones are left out)."""
        if not ids:
            return []
        query = f"query($ids: [ID!]) {{ findImages(ids: $ids, filter: {{per_page: -1}}) {{ images {{ {fields} }} }} }}"
        try:
            data = self.gql(query, {"ids": ids})
        except StashError as e:
            # Stash fails the whole request if one id is gone ("image with id 5 not found"): ask
            # which are still there (findImage gives null for a missing one), then for those.
            if "not found" not in str(e):
                raise
            there = self.existing_images(ids)
            if len(there) == len(set(ids)):
                raise
            if not there:
                return []
            data = self.gql(query, {"ids": [i for i in ids if i in there]})
        found = {img["id"]: img for img in data["findImages"]["images"]}
        return [found[i] for i in ids if i in found]

    def existing_images(self, ids: list[str]) -> set[str]:
        """Which of these image ids are still in Stash (one query)."""
        ids = list(dict.fromkeys(ids))
        params = ", ".join(f"$i{n}: ID!" for n in range(len(ids)))
        body = " ".join(f"a{n}: findImage(id: $i{n}) {{ id }}" for n in range(len(ids)))
        data = self.gql(f"query({params}) {{ {body} }}", {f"i{n}": i for n, i in enumerate(ids)})
        return {img["id"] for img in data.values() if img}

    def get_image(self, image_id: str, fields: str = IMAGE_FIELDS) -> dict:
        data = self.gql(
            f"query($id: ID!) {{ findImage(id: $id) {{ {fields} }} }}", {"id": image_id}
        )
        if not data["findImage"]:
            raise StashError(f"Image {image_id} not found")
        return data["findImage"]

    # ---- descriptions and images of tags / performers (the Tag details page) ----------
    _DETAIL_FIELDS = {
        "tag": "id name description image_path image_count aliases",
        "performer": "id name disambiguation details image_path image_count alias_list",
    }

    def find_missing_details(self, kind: str, missing: str, q: str, page: int, per_page: int) -> dict:
        """Tags or performers missing a description ("details" for performers), an image, or
        either; most-used first. {'count', 'items'}"""
        text = "description" if kind == "tag" else "details"
        no_text = {text: {"value": "", "modifier": "IS_NULL"}}
        no_image = {"is_missing": "image"}
        where = {"description": no_text, "image": no_image, "either": {**no_image, "OR": no_text}}[missing]
        filt = {"page": page, "per_page": per_page, "sort": "images_count", "direction": "DESC"}
        if q:
            filt["q"] = q
        many, typ, one = ("findTags", "TagFilterType", "tags") if kind == "tag" else \
            ("findPerformers", "PerformerFilterType", "performers")
        arg = "tag_filter" if kind == "tag" else "performer_filter"
        data = self.gql(f"query($f: FindFilterType, $w: {typ}) {{ {many}(filter: $f, {arg}: $w) "
                        f"{{ count {one} {{ {self._DETAIL_FIELDS[kind]} }} }} }}", {"f": filt, "w": where})[many]
        return {"count": data["count"], "items": data[one]}

    def get_details(self, kind: str, entry_id: str) -> dict | None:
        one = "findTag" if kind == "tag" else "findPerformer"
        return self.gql(f"query($id: ID!) {{ {one}(id: $id) {{ {self._DETAIL_FIELDS[kind]} }} }}",
                        {"id": entry_id})[one]

    def set_details(self, kind: str, entry_id: str, text: str | None = None, image: str | None = None) -> None:
        """Set a tag's description / a performer's details, and/or its image (a URL or data URL)."""
        inp: dict = {"id": entry_id}
        if text is not None:
            inp["description" if kind == "tag" else "details"] = text
        if image is not None:
            inp["image"] = image
        op, typ = ("tagUpdate", "TagUpdateInput") if kind == "tag" else ("performerUpdate", "PerformerUpdateInput")
        self.gql(f"mutation($i: {typ}!) {{ {op}(input: $i) {{ id }} }}", {"i": inp})

    def images_with(self, kind: str, entry_id: str, limit: int, page: int = 1, sort: str = "created_at") -> list[dict]:
        """Images that have this tag or performer (newest first, or e.g. random_<seed>): id and file
        type only."""
        field = "tags" if kind == "tag" else "performers"
        data = self.gql(f"query($f: FindFilterType, $i: ImageFilterType) {{ findImages(filter: $f, image_filter: $i) "
                        f"{{ images {{ id visual_files {{ __typename }} }} }} }}",
                        {"f": {"per_page": limit, "page": page, "sort": sort, "direction": "DESC"},
                         "i": {field: {"value": [entry_id], "modifier": "INCLUDES"}}})
        return data["findImages"]["images"]

    # ---- tags ------------------------------------------------------------
    def tag_index(self, refresh: bool = False) -> dict[str, dict]:
        """Lower-cased name/alias -> {id, name}. Cached for a few minutes."""
        with self._tags_lock:
            if refresh or self._tag_index is None or time.time() - self._tag_index_time > 300:
                data = self.gql("{ findTags(filter: {per_page: -1}) { tags { id name aliases } } }")
                index: dict[str, dict] = {}
                for t in data["findTags"]["tags"]:
                    entry = {"id": t["id"], "name": t["name"]}
                    for alias in t.get("aliases") or []:
                        index.setdefault(alias.strip().lower(), entry)
                for t in data["findTags"]["tags"]:  # real names win over aliases
                    index[t["name"].strip().lower()] = {"id": t["id"], "name": t["name"]}
                self._tag_index = index
                self._tag_index_time = time.time()
            return self._tag_index

    def lookup_tag(self, name: str) -> dict | None:
        index = self.tag_index()
        key = name.strip().lower()
        return index.get(key) or index.get(key.replace("_", " ")) or index.get(key.replace(" ", "_"))

    def create_tag(self, name: str, parent_ids: list[str] | None = None, description: str | None = None) -> dict:
        inp: dict = {"name": name}
        if parent_ids:
            inp["parent_ids"] = parent_ids
        if description:
            inp["description"] = description
        data = self.gql(
            "mutation($i: TagCreateInput!) { tagCreate(input: $i) { id name } }", {"i": inp}
        )
        tag = data["tagCreate"]
        with self._tags_lock:
            if self._tag_index is not None:
                self._tag_index[tag["name"].lower()] = tag
        return tag

    # ---- parent / child tags (the Tag hierarchy page) -------------------------------------
    def tags_with_links(self) -> list[dict]:
        """Every tag with its aliases, image count, parent ids and child ids. Shared for
        TAGS_SECONDS unless the app changes a tag or performer; callers asking together wait for
        the one answer (each gets its own copy)."""
        with _links_lock:
            hit = _links.get(self.url)
            if hit is None or hit[0] != _generation[0] or time.time() - hit[1] >= TAGS_SECONDS:
                generation = _generation[0]
                data = self.gql("{ findTags(filter: {per_page: -1}) { tags { id name aliases image_count "
                                "parents { id } children { id } } } }")
                tags = [{"id": t["id"], "name": t["name"], "aliases": t.get("aliases") or [],
                         "images": t.get("image_count") or 0,
                         "parents": [p["id"] for p in t.get("parents") or []],
                         "children": [c["id"] for c in t.get("children") or []]}
                        for t in data["findTags"]["tags"]]
                hit = _links[self.url] = (generation, time.time(), tags)
        return [{**t, "aliases": list(t["aliases"]), "parents": list(t["parents"]), "children": list(t["children"])}
                for t in hit[2]]

    def add_tag_parent(self, tag_id: str, parent_id: str) -> bool:
        """Put a tag under another, keeping its other parents. False if it was already there."""
        t = self.gql("query($id: ID!) { findTag(id: $id) { id parents { id } } }", {"id": tag_id})["findTag"]
        if t is None:
            raise StashError(f"Tag {tag_id} no longer exists")
        parents = [p["id"] for p in t.get("parents") or []]
        if parent_id in parents:
            return False
        self.gql("mutation($i: TagUpdateInput!) { tagUpdate(input: $i) { id } }",
                 {"i": {"id": tag_id, "parent_ids": parents + [parent_id]}})
        return True

    # ---- performers ------------------------------------------------------
    @staticmethod
    def _perf_keys(p: dict) -> set[str]:
        keys = {p["name"].strip().lower()}
        if p.get("disambiguation"):
            keys.add(f'{p["name"]} ({p["disambiguation"]})'.strip().lower())
        for alias in p.get("alias_list") or []:
            keys.add(alias.strip().lower())
        return keys

    def performer_index(self, refresh: bool = False) -> dict[str, list[dict]]:
        """Lower-cased name / alias / "name (disambiguation)" -> performers."""
        with self._tags_lock:
            if refresh or self._perf_index is None or time.time() - self._perf_index_time > 300:
                data = self.gql(
                    "{ findPerformers(filter: {per_page: -1}) { performers { id name disambiguation alias_list } } }"
                )
                index: dict[str, list[dict]] = {}
                for p in data["findPerformers"]["performers"]:
                    entry = {"id": p["id"], "name": p["name"], "disambiguation": p.get("disambiguation") or ""}
                    for key in self._perf_keys(p):
                        index.setdefault(key, []).append(entry)
                self._perf_index = index
                self._perf_index_time = time.time()
            return self._perf_index

    def lookup_performer(self, name: str, qualifier: str = "", raw: str = "") -> dict | None:
        """Find a performer for a character. `qualifier` is the series from a booru
        name such as rem_(re:zero); it is used to choose between same-named performers. A
        two-word name is also tried the other way round (Yazawa Nico / Nico Yazawa)."""
        found = self._lookup_performer(name, qualifier, raw)
        words = name.split()
        if found is None and len(words) == 2:
            found = self._lookup_performer(f"{words[1]} {words[0]}", qualifier, "")
        return found

    def _lookup_performer(self, name: str, qualifier: str = "", raw: str = "") -> dict | None:
        index = self.performer_index()

        def distinct(key: str) -> list[dict]:
            return list({h["id"]: h for h in index.get(key.strip().lower()) or []}.values())

        # An exact key (the model's tag as an alias, or "Name (Series)") counts only when it names
        # one performer: a tag without a series, e.g. "saber", is just the name of several.
        exact = [k for k in (raw, raw.replace("_", " "), f"{name} ({qualifier})" if qualifier else "") if k]
        for key in exact:
            hits = distinct(key)
            if len(hits) == 1:
                return hits[0]
        hits = distinct(name)
        if len(hits) == 1:
            return hits[0]
        q = qualifier.lower().replace("_", " ")
        for h in hits:  # several performers share the name: use the series to pick one
            d = h["disambiguation"].lower()
            if q and d and (q in d or d in q):
                return h
        return None

    def create_performer(self, name: str, disambiguation: str = "", aliases: list[str] | None = None) -> dict:
        inp: dict = {"name": name}
        if disambiguation:
            inp["disambiguation"] = disambiguation
        aliases = [a for a in (aliases or []) if a and a.lower() != name.lower()]
        if aliases:
            inp["alias_list"] = aliases
        data = self.gql(
            "mutation($i: PerformerCreateInput!) { performerCreate(input: $i) { id name disambiguation alias_list } }",
            {"i": inp},
        )
        perf = data["performerCreate"]
        entry = {"id": perf["id"], "name": perf["name"], "disambiguation": perf.get("disambiguation") or ""}
        with self._tags_lock:
            if self._perf_index is not None:
                for key in self._perf_keys(perf):
                    self._perf_index.setdefault(key, []).insert(0, entry)
        return entry

    def search_performers(self, q: str, limit: int) -> list[dict]:
        seen, out = set(), []
        for key, perfs in self.performer_index().items():
            if q in key:
                for p in perfs:
                    if p["id"] not in seen:
                        seen.add(p["id"])
                        out.append(p)
        out.sort(key=lambda p: (not p["name"].lower().startswith(q), len(p["name"])))
        return out[:limit]

    def bulk_update_images(self, ids: list[str], add_tags: list[str], remove_tags: list[str],
                           add_performers: list[str], remove_performers: list[str],
                           organized: bool | None, fields: str = IMAGE_FIELDS) -> list[dict]:
        """Add/remove tags and performers on several images, keeping their other tags.
        Batch jobs pass fields="id" to skip fetching the updated images back."""
        mutation = f"mutation($i: BulkImageUpdateInput!) {{ bulkImageUpdate(input: $i) {{ {fields} }} }}"
        calls = []
        add: dict = {"ids": ids}
        if add_tags:
            add["tag_ids"] = {"ids": add_tags, "mode": "ADD"}
        if add_performers:
            add["performer_ids"] = {"ids": add_performers, "mode": "ADD"}
        if organized is not None:
            add["organized"] = organized
        if len(add) > 1:
            calls.append(add)
        remove: dict = {"ids": ids}
        if remove_tags:
            remove["tag_ids"] = {"ids": remove_tags, "mode": "REMOVE"}
        if remove_performers:
            remove["performer_ids"] = {"ids": remove_performers, "mode": "REMOVE"}
        if len(remove) > 1:
            calls.append(remove)
        images = None
        for inp in calls:
            images = self.gql(mutation, {"i": inp})["bulkImageUpdate"]
        if images is None:  # nothing to change
            images = [self.get_image(i) for i in ids] if fields == IMAGE_FIELDS else []
        return images
