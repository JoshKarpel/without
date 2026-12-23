from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextlib import suppress
from datetime import timedelta

import h11
import pytest
from without_http import ClientRequest
from without_http import ConnectionPool
from without_http import request
from without_http import serving
from without_http import subscribe

from .helpers import echo_app


@asynccontextmanager
async def _raw_server(response: bytes) -> AsyncIterator[tuple[str, int]]:
    """Serve one connection: read the request line+headers, then write a fixed `response`."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            with suppress(asyncio.IncompleteReadError, ConnectionResetError, OSError):
                await reader.readuntil(b"\r\n\r\n")
            writer.write(response)
            await writer.drain()
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    async with server:
        yield host, port


async def test_read_head_skips_an_informational_response() -> None:
    response = b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\ncontent-length: 5\r\n\r\nhello"
    async with _raw_server(response) as (host, port), ConnectionPool() as pool:
        async with request(pool, "GET", f"http://{host}:{port}/") as (head, body):
            assert head.status == 200
            assert await body.read() == b"hello"


async def test_a_connection_close_response_is_not_returned_to_the_pool() -> None:
    response = b"HTTP/1.1 200 OK\r\nconnection: close\r\ncontent-length: 2\r\n\r\nhi"
    async with _raw_server(response) as (host, port), ConnectionPool() as pool:
        async with request(pool, "GET", f"http://{host}:{port}/") as (head, body):
            assert head.status == 200
            assert await body.read() == b"hi"
        idle = sum(len(host_pool.idle) for host_pool in pool._h11.values())
    assert idle == 0


CLOSED_EARLY = r"^the server closed the connection before its response was complete$"


@pytest.mark.parametrize("response", [b"", b"HTTP/1.1 200 OK\r\ncontent-"], ids=["before a head", "inside the head"])
async def test_a_server_that_closes_before_its_head_is_a_connection_error(response: bytes) -> None:
    async with _raw_server(response) as (host, port), ConnectionPool() as pool:
        with pytest.raises(ConnectionError, match=CLOSED_EARLY):
            await pool(ClientRequest("GET", f"http://{host}:{port}/"))


@pytest.mark.parametrize(
    "framing",
    [b"transfer-encoding: chunked\r\n\r\n5\r\nhello\r\n", b"content-length: 9\r\n\r\nhello"],
    ids=["between chunks", "short of its length"],
)
async def test_a_server_that_closes_inside_its_body_is_a_connection_error(framing: bytes) -> None:
    async with _raw_server(b"HTTP/1.1 200 OK\r\n" + framing) as (host, port), ConnectionPool() as pool:
        response = await pool(ClientRequest("GET", f"http://{host}:{port}/"))
        with pytest.raises(ConnectionError, match=CLOSED_EARLY):
            await response.body.read()


@pytest.mark.parametrize("http2", [False, True], ids=["over HTTP/1.1", "over HTTP/2"])
@pytest.mark.parametrize("error", [ConnectionError("the source was cut short"), OSError("the source is unreadable")])
async def test_an_os_error_from_the_request_body_reaches_the_caller(http2: bool, error: OSError) -> None:
    # The client drops an `OSError` from its own socket, because the peer may have responded
    # early. One from the body is the caller's, and dropping it would leave both sides
    # waiting: the server for the rest of the body, and the client for a response.
    async def cut_short() -> AsyncIterator[bytes]:
        yield b"hello"
        raise error

    async with serving(echo_app) as server, ConnectionPool(force_http2_cleartext=http2) as pool:
        with pytest.raises(OSError, match=f"^{error}$"):
            async with (
                asyncio.timeout(5),
                request(pool, "POST", f"http://{server.host}:{server.port}/", body=cut_short()),
            ):
                pass  # pragma: no cover - the body fails before there is a response


async def test_a_malformed_response_is_not_reported_as_a_dropped_connection() -> None:
    # A peer that speaks something other than HTTP will do it again, so this must not
    # look like the kind of failure a caller reconnects after.
    async with _raw_server(b"not http at all\r\n\r\n") as (host, port), ConnectionPool() as pool:
        with pytest.raises(h11.RemoteProtocolError):
            await pool(ClientRequest("GET", f"http://{host}:{port}/"))


async def test_subscribe_reconnects_after_a_server_drops_a_chunked_stream() -> None:
    head = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"

    async def no_wait(duration: timedelta) -> None:
        """Reconnect at once, so the test spends no wall-clock on the wait."""

    async with _raw_server(head + b"9\r\ndata: a\n\n\r\n") as (host, port), ConnectionPool() as pool:
        events = subscribe(lambda headers: pool(ClientRequest("GET", f"http://{host}:{port}/", headers)), sleep=no_wait)
        assert [(await anext(events)).data for _ in range(3)] == ["a", "a", "a"]
        await events.aclose()
