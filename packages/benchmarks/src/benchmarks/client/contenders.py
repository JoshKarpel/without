"""
The HTTP client benchmark's contenders: each client opened with a pool of a given size,
and the agreement check on the bodies they receive.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from contextlib import asynccontextmanager

import aiohttp
import httpx
import niquests
from without_http import ConnectionPool
from without_http import request

from benchmarks.timing import agreed

FLOOR = "asyncio streams"

type Fetch = Callable[[str], Awaitable[bytes]]
# A client, opened against `base` (`http://host:port`) with a pool of `size`.
type OpenClient = Callable[[str, int], AbstractAsyncContextManager[Fetch]]


@asynccontextmanager
async def streams_client(base: str, size: int) -> AsyncIterator[Fetch]:
    host, port = base.removeprefix("http://").split(":")
    idle: asyncio.Queue[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = asyncio.Queue()
    for _ in range(size):
        idle.put_nowait(await asyncio.open_connection(host, int(port)))

    async def fetch(path: str) -> bytes:
        reader, writer = await idle.get()
        try:
            writer.write(b"GET %s HTTP/1.1\r\nhost: %s\r\n\r\n" % (path.encode(), host.encode()))
            head = await reader.readuntil(b"\r\n\r\n")
            start = head.lower().index(b"content-length:") + len(b"content-length:")
            body = await reader.readexactly(int(head[start : head.index(b"\r\n", start)]))
        except BaseException:
            # A fetch that failed partway leaves the response half read, so the next
            # fetch on this connection would read its tail as a new response head.
            writer.close()
            raise
        idle.put_nowait((reader, writer))
        return body

    try:
        yield fetch
    finally:
        while not idle.empty():
            _, writer = idle.get_nowait()
            writer.close()
            await writer.wait_closed()


@asynccontextmanager
async def without_http_client(base: str, size: int) -> AsyncIterator[Fetch]:
    async with ConnectionPool(max_connections_per_host=size, max_keepalive_per_host=size) as pool:

        async def fetch(path: str) -> bytes:
            async with request(pool, "GET", f"{base}{path}") as (_head, body):
                return await body.read()

        yield fetch


@asynccontextmanager
async def httpx_client(base: str, size: int) -> AsyncIterator[Fetch]:
    limits = httpx.Limits(max_connections=size, max_keepalive_connections=size)
    async with httpx.AsyncClient(limits=limits) as client:

        async def fetch(path: str) -> bytes:
            return (await client.get(f"{base}{path}")).content

        yield fetch


@asynccontextmanager
async def aiohttp_client(base: str, size: int) -> AsyncIterator[Fetch]:
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=size)) as session:

        async def fetch(path: str) -> bytes:
            async with session.get(f"{base}{path}") as response:
                return await response.read()

        yield fetch


@asynccontextmanager
async def niquests_client(base: str, size: int) -> AsyncIterator[Fetch]:
    async with niquests.AsyncSession(pool_connections=1, pool_maxsize=size) as session:

        async def fetch(path: str) -> bytes:
            response = await session.get(f"{base}{path}")
            return response.content or b""

        yield fetch


CONTENDERS: dict[str, OpenClient] = {
    FLOOR: streams_client,
    "without-http": without_http_client,
    "aiohttp": aiohttp_client,
    "httpx": httpx_client,
    "niquests": niquests_client,
}


async def agreed_bodies(base: str) -> dict[str, bytes]:
    """Each path's body, having proven every client receives the same bytes."""
    received: dict[str, dict[str, bytes]] = {"/small": {}, "/large": {}}
    for name, open_client in CONTENDERS.items():
        async with open_client(base, 2) as fetch:
            for path, bodies in received.items():
                bodies[name] = await fetch(path)
    return {path: agreed(f"GET {path}", bodies) for path, bodies in received.items()}
