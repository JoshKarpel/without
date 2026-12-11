from __future__ import annotations

import asyncio

import pytest
from benchmarks.client.canned import LARGE_BODY
from benchmarks.client.canned import SMALL_BODY
from benchmarks.client.canned import start
from benchmarks.client.contenders import agreed_bodies
from benchmarks.client.contenders import streams_client

# Every client must receive the same bytes for both bodies, or a fast one can be
# reading less than the others; checked against the canned server, run in-process.


async def test_every_client_receives_both_bodies_intact() -> None:
    server = await start("127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        bodies = await agreed_bodies(f"http://127.0.0.1:{port}")

    assert bodies == {"/small": SMALL_BODY, "/large": LARGE_BODY}


async def test_the_floor_client_closes_a_connection_whose_fetch_failed_partway() -> None:
    # A response with no content-length fails the fetch after its head is read; the
    # half-read connection must be closed, not handed back for the next fetch to misread.
    closed = asyncio.Event()

    async def answer_without_a_length(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\n\r\npartial")
        await reader.read()  # until EOF, which only the client closing its end sends
        closed.set()
        writer.close()

    server = await asyncio.start_server(answer_without_a_length, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        async with streams_client(f"http://127.0.0.1:{port}", 1) as fetch:
            with pytest.raises(ValueError, match="subsection not found"):
                await fetch("/small")
            await closed.wait()
