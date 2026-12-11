"""
A canned-response HTTP/1.1 protocol: the cheapest server the client benchmark can hit.

It parses nothing but the end of each request head and answers with prebuilt bytes,
keeping the connection alive, so the server's share of a round trip is as small as an
asyncio server can make it and a client benchmark measures the client. `GET /large`
gets a large body (for throughput) and every other request a short one. The
benchmark runs it in its own process through `benchmarks.client.server`.
"""

from __future__ import annotations

import asyncio

SMALL_BODY = b"hello, world\n"
LARGE_BODY = bytes(range(256)) * 4096  # 1 MiB, every byte value, so a corrupt copy shows


def response(body: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\r\ncontent-type: application/octet-stream\r\ncontent-length: %d\r\n\r\n%s" % (
        len(body),
        body,
    )


SMALL = response(SMALL_BODY)
LARGE = response(LARGE_BODY)


class Canned(asyncio.Protocol):
    """Answer each complete request head on a connection with the canned response for its path."""

    transport: asyncio.Transport

    def __init__(self) -> None:
        self.buffer = b""

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]  # a TCP server's transport

    def data_received(self, data: bytes) -> None:
        self.buffer += data
        while (end := self.buffer.find(b"\r\n\r\n")) != -1:
            head, self.buffer = self.buffer[:end], self.buffer[end + 4 :]
            self.transport.write(LARGE if head.startswith(b"GET /large ") else SMALL)


async def start(host: str, port: int) -> asyncio.Server:
    """Start serving on `host:port` (0 for an ephemeral port) and return the server."""
    return await asyncio.get_running_loop().create_server(Canned, host, port, backlog=1024)
