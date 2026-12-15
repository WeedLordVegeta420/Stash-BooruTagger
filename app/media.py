"""Getting a still image to tag (and to show) for every kind of Stash image, including clips."""
from __future__ import annotations

import functools
import os
import shutil
import subprocess

from .matching import is_clip
from .stash import StashClient, StashError

FRAME_AT_SECONDS = 2  # skip fade-ins; short clips fall back to the first frame


@functools.lru_cache(maxsize=1)
def _ffmpeg_on_path() -> str | None:
    return shutil.which("ffmpeg")


def ffmpeg_path(client: StashClient) -> str | None:
    """ffmpeg from PATH, else the one Stash is configured to use."""
    found = _ffmpeg_on_path()
    if found:
        return found
    try:
        path = client.gql("{ configuration { general { ffmpegPath } } }")["configuration"]["general"]["ffmpegPath"]
    except (StashError, KeyError, TypeError):
        return None
    return path if path and os.path.exists(path) else None


def video_frame(client: StashClient, url: str) -> bytes:
    """One JPEG frame of a video served by Stash. ffmpeg reads the URL itself (with range
    requests), so only the bytes it needs are downloaded."""
    ffmpeg = ffmpeg_path(client)
    if not ffmpeg:
        raise RuntimeError("This clip has no thumbnail and ffmpeg was not found (add it to PATH)")
    headers = "".join(f"{k}: {v}\r\n" for k, v in client.http.headers.items() if k.lower() == "apikey")
    for seek in (FRAME_AT_SECONDS, 0):
        cmd = [ffmpeg, "-v", "error", "-nostdin"]
        if headers:
            cmd += ["-headers", headers]
        # "-strict unofficial" lets mjpeg take yuv420p as-is: converting pixel formats fails on
        # some files (e.g. colour primaries tagged "reserved").
        cmd += ["-ss", str(seek), "-i", url, "-frames:v", "1", "-strict", "unofficial",
                "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"]
        proc = subprocess.run(cmd, capture_output=True, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    raise RuntimeError(f"ffmpeg could not read a frame: {proc.stderr.decode(errors='replace')[-300:]}")


def fetch_still(client: StashClient, image: dict) -> bytes:
    """Bytes of a still image for tagging: the file itself, or for clips their thumbnail —
    or, when Stash has no generated thumbnail (it then serves the video), a frame via ffmpeg."""
    if not is_clip(image):
        data, _ = client.fetch_bytes(image["paths"]["image"])
        return data
    found = client.fetch_if_image(image["paths"]["thumbnail"])
    return found[0] if found is not None else video_frame(client, image["paths"]["image"])
