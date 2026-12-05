from __future__ import annotations

from benchmarks.client.canned import LARGE_BODY
from benchmarks.client.canned import SMALL_BODY
from benchmarks.client.canned import start
from benchmarks.client.contenders import agreed_bodies

# Every client must receive the same bytes for both bodies, or a fast one can be
# reading less than the others; checked against the canned server, run in-process.


async def test_every_client_receives_both_bodies_intact() -> None:
    server = await start("127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        bodies = await agreed_bodies(f"http://127.0.0.1:{port}")

    assert bodies == {"/small": SMALL_BODY, "/large": LARGE_BODY}
