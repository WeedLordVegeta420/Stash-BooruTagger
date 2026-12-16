"""Clips are streamed from Stash: a stream the browser gives up on must still close its connection
to Stash (left open, 100 of them used up the connections and every request to Stash waited)."""
import anyio
from starlette.requests import ClientDisconnect

from app.main import _ClosingStream


class Upstream:
    """A clip coming from Stash: endless chunks, and whether it was closed."""

    def __init__(self):
        self.closed = False
        self.sent = 0

    def close(self):
        self.closed = True

    def iter_bytes(self, size):
        while not self.closed:
            self.sent += 1
            yield b"x" * 16


def run(upstream, gone_after=None):
    """Serves the clip as uvicorn would: sending fails once the browser has gone (after gone_after
    messages), as ASGI 2.4 servers do."""
    sent = []

    async def receive():
        await anyio.sleep(10)
        return {"type": "http.disconnect"}

    async def send(message):
        if gone_after is not None and len(sent) >= gone_after:
            raise OSError("the browser closed the connection")
        sent.append(message)
        await anyio.sleep(0)

    async def serve():
        response = _ClosingStream(upstream, media_type="video/mp4")
        try:
            await response({"type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET"}, receive, send)
        except ClientDisconnect:
            pass  # (what Starlette makes of the failed send; the server deals with it)

    anyio.run(serve)
    return sent


def test_an_abandoned_clip_closes_its_connection_to_stash():
    upstream = Upstream()
    run(upstream, gone_after=5)  # the browser goes away a few chunks in
    assert upstream.closed and upstream.sent >= 4


def test_a_clip_read_to_the_end_is_closed_too():
    class Short(Upstream):
        def iter_bytes(self, size):
            yield b"abc"
            yield b"def"

    upstream = Short()
    sent = run(upstream)
    assert b"".join(m.get("body", b"") for m in sent) == b"abcdef"
    assert upstream.closed
