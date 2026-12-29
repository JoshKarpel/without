"""
What the pool does about a connection whose peer has gone without a word.

The case that motivates it is a virtual machine suspended to a snapshot and resumed:
the server closed its end meanwhile, the guest never heard, and its sockets still look
open. Everything here is in memory and on clocks the test sets, so nothing sleeps.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta

import h2.settings
import pytest
from without_asgi import RawScope
from without_asgi import Receive
from without_asgi import Send
from without_async import background_task
from without_async import cancel_futures
from without_http import ConnectionPool
from without_http import ReadTimeout
from without_http import Timeout
from without_http import WriteTimeout
from without_http import request
from without_http.client import _NO_TIMEOUT
from without_http.server import _DEFAULT_LIMITS
from without_http.server import _serve_connection
from without_http.testing import Endpoint
from without_http.testing import pipe

from .helpers import H2Peer
from .helpers import close_endpoints
from .helpers import dialing
from .helpers import large_upload

_URL = "http://testserver"
_PROTOCOLS = pytest.mark.parametrize("http2", [pytest.param(False, id="h1"), pytest.param(True, id="h2")])
_INSTANT = timedelta(microseconds=1)  # for a wait that can only ever time out


@dataclass(slots=True)
class _Clocks:
    """The two clocks a guest has, which a suspend drives apart."""

    monotonic: float = 5_000.0
    wall: float = 1_800_000_000.0

    def run(self, elapsed: timedelta) -> None:
        self.monotonic += elapsed.total_seconds()
        self.wall += elapsed.total_seconds()

    def correct_wall(self, hidden: timedelta) -> None:
        """What the platform does some time after a resume, once it notices."""
        self.wall += hidden.total_seconds()


@dataclass(slots=True)
class _Network:
    """
    Dials a server through a relay that can lose every open flow without a `FIN` or a `RST`.

    `lost` is set when a byte is sent into a lost flow, which is how a test sees that a
    request went to a dead peer at once, instead of waiting for an answer that can't come.
    """

    dials: int = 0
    lost: asyncio.Event = field(default_factory=asyncio.Event)
    arrived: asyncio.Event = field(default_factory=asyncio.Event)
    finish: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    # Every endpoint stays referenced: a collected `StreamWriter` closes its transport,
    # which would tell the client that the connection had ended.
    endpoints: list[Endpoint] = field(default_factory=list)
    flows: list[tuple[asyncio.StreamReader, list[asyncio.Task[None]]]] = field(default_factory=list)

    async def app(self, scope: RawScope, receive: Receive, send: Send) -> None:
        async def body(chunk: bytes, *, more: bool) -> None:
            await send({"type": "http.response.body", "body": chunk, "more_body": more})

        if scope["path"] == "/silent":
            self.arrived.set()
            await self.finish.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        if scope["path"] == "/held":
            await body(b"first ", more=True)
            await self.finish.wait()
        await body(b"last", more=False)

    def dial(self) -> Endpoint:
        self.dials += 1
        client, client_side = pipe()
        server_side, server = pipe()
        self.endpoints += [client, client_side, server_side, server]
        pumps = [
            asyncio.create_task(_pump(client_side[0], server_side[1])),
            asyncio.create_task(_pump(server_side[0], client_side[1])),
        ]
        self.flows.append((client_side[0], pumps))
        self.tasks += [*pumps, asyncio.create_task(_serve_connection(self.app, *server, _DEFAULT_LIMITS))]
        return client

    async def lose_flows(self) -> None:
        flows, self.flows = self.flows, []
        for from_client, pumps in flows:
            await cancel_futures(pumps)
            self.tasks.append(asyncio.create_task(self._watch(from_client)))

    async def _watch(self, from_client: asyncio.StreamReader) -> None:
        if await from_client.read(1):
            self.lost.set()

    async def get(self, pool: ConnectionPool, path: str = "/", limits: Timeout = _NO_TIMEOUT) -> bytes:
        """The response body, or a failure as soon as the request is sent to a dead peer."""

        async def answer() -> bytes:
            async with request(pool, "GET", f"{_URL}{path}", timeout=limits) as (_head, body):
                return await body.read()

        async with background_task(answer()) as answered, background_task(self.lost.wait()) as lost:
            await asyncio.wait({answered, lost}, return_when=asyncio.FIRST_COMPLETED)
            assert answered.done(), "the request was sent to a peer that is gone"
            return await answered


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
    writer.close()


@dataclass(frozen=True, slots=True)
class _OnDemand(Timeout):
    """A `Timeout` whose reads expire when the test says so, rather than after a duration."""

    scopes: list[asyncio.Timeout] = field(default_factory=list)

    @asynccontextmanager
    async def reading(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(None) as scope:
                self.scopes.append(scope)
                yield
        except TimeoutError:
            raise ReadTimeout from None

    def expire(self) -> None:
        self.scopes[-1].reschedule(asyncio.get_running_loop().time())


@pytest.fixture
def clocks() -> _Clocks:
    return _Clocks()


@pytest.fixture
async def network() -> AsyncIterator[_Network]:
    network = _Network()
    yield network
    await cancel_futures(network.tasks)
    await close_endpoints(*network.endpoints)


def _pool(
    network: _Network,
    clocks: _Clocks,
    *,
    http2: bool,
    max_idle: timedelta | None,
    max_keepalive: int | None = None,
) -> ConnectionPool:
    return ConnectionPool(
        connect=dialing(network.dial),
        force_http2_cleartext=http2,
        max_keepalive_per_host=max_keepalive,
        max_idle=max_idle,
        wall_clock=lambda: clocks.wall,
        _monotonic_clock=lambda: clocks.monotonic,
    )


@_PROTOCOLS
async def test_a_suspend_is_seen_once_the_wall_clock_is_corrected(
    network: _Network, clocks: _Clocks, http2: bool
) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=timedelta(seconds=40)) as pool:
        await network.get(pool)

        await network.lose_flows()
        clocks.run(timedelta(seconds=25))
        clocks.correct_wall(timedelta(seconds=526))

        assert await network.get(pool) == b"last"
        assert network.dials == 2


@_PROTOCOLS
async def test_a_suspend_after_a_quiet_period_needs_no_wall_clock(
    network: _Network, clocks: _Clocks, http2: bool
) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=timedelta(seconds=20)) as pool:
        await network.get(pool)

        await network.lose_flows()
        clocks.run(timedelta(seconds=25))

        assert await network.get(pool) == b"last"
        assert network.dials == 2


@_PROTOCOLS
async def test_a_connection_within_the_idle_limit_is_reused(network: _Network, clocks: _Clocks, http2: bool) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=timedelta(seconds=40)) as pool:
        for _ in range(3):  # each request starts the count again, so the total passing the limit is fine
            await network.get(pool)
            clocks.run(timedelta(seconds=30))

        assert network.dials == 1


@_PROTOCOLS
async def test_no_idle_limit_trusts_a_connection_that_looks_open(
    network: _Network, clocks: _Clocks, http2: bool
) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=None) as pool:
        await network.get(pool)
        clocks.run(timedelta(days=3))
        await network.get(pool)

        assert network.dials == 1


async def test_every_expired_h11_connection_is_closed_not_only_the_newest(network: _Network, clocks: _Clocks) -> None:
    network.finish.set()
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40)) as pool:
        await asyncio.gather(*(network.get(pool, "/held") for _ in range(3)))
        (host_pool,) = pool._h11.values()
        oldest, middle, newest = host_pool.idle
        clocks.run(timedelta(seconds=30))
        await network.get(pool)  # on `newest`, which was returned last
        clocks.run(timedelta(seconds=30))

        await network.get(pool)

        assert not oldest.usable
        assert not middle.usable
        assert host_pool.idle == [newest]
        assert network.dials == 3


async def test_an_h11_response_held_through_a_suspend_does_not_return_its_connection(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40)) as pool:
        async with request(pool, "GET", _URL) as (_, body):
            await network.lose_flows()
            clocks.run(timedelta(seconds=25))
            clocks.correct_wall(timedelta(seconds=526))
            assert await body.read() == b"last"  # it had all arrived before the suspend

        assert await network.get(pool) == b"last"
        assert network.dials == 2


async def test_reading_what_was_buffered_before_a_suspend_does_not_show_that_the_server_is_alive(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40)) as pool:
        async with request(pool, "GET", f"{_URL}/held") as (_, body):
            chunks = aiter(body)
            assert await anext(chunks) == b"first "
            network.finish.set()
            unread = network.endpoints[0][0]._buffer  # type: ignore[attr-defined]
            while not unread.endswith(b"0\r\n\r\n"):
                await asyncio.sleep(0)
            await network.lose_flows()
            clocks.run(timedelta(seconds=41))
            assert [chunk async for chunk in chunks] == [b"last"]

        assert await network.get(pool) == b"last"
        assert network.dials == 2


async def test_an_expired_h11_connection_does_not_take_the_place_of_a_live_one(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40), max_keepalive=1) as pool:
        waiting = asyncio.create_task(network.get(pool, "/silent"))
        await network.arrived.wait()
        await network.get(pool)
        clocks.run(timedelta(seconds=41))
        network.finish.set()
        assert await waiting == b"last"

        await network.get(pool)
        assert network.dials == 2


async def test_a_closed_h11_connection_is_passed_over_for_an_older_one_that_is_open(
    network: _Network, clocks: _Clocks
) -> None:
    network.finish.set()
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40)) as pool:
        await asyncio.gather(*(network.get(pool, "/held") for _ in range(2)))
        (host_pool,) = pool._h11.values()
        older, newer = host_pool.idle
        newer.close()

        await network.get(pool)

        assert host_pool.idle == [older]
        assert network.dials == 2


async def test_an_h11_response_that_was_slow_to_arrive_returns_its_connection(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=False, max_idle=timedelta(seconds=40)) as pool:
        waiting = asyncio.create_task(network.get(pool, "/silent"))
        await network.arrived.wait()
        clocks.run(timedelta(seconds=41))
        network.finish.set()
        assert await waiting == b"last"

        await network.get(pool)
        assert network.dials == 1


def test_a_pool_limits_idle_connections_by_default() -> None:
    assert ConnectionPool().max_idle == timedelta(seconds=15)


@pytest.mark.parametrize("max_idle", [timedelta(0), timedelta(seconds=-1)])
def test_an_idle_limit_must_be_positive(max_idle: timedelta) -> None:
    with pytest.raises(ValueError, match="max_idle must be positive"):
        ConnectionPool(max_idle=max_idle)


@_PROTOCOLS
async def test_retire_replaces_idle_connections(network: _Network, clocks: _Clocks, http2: bool) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=None) as pool:
        await network.get(pool)
        await network.lose_flows()

        pool.retire()

        assert network.endpoints[0][1].is_closing()
        assert await network.get(pool) == b"last"
        assert network.dials == 2
        await network.get(pool)
        assert network.dials == 2  # the replacement is kept


@_PROTOCOLS
async def test_retire_lets_a_response_finish_and_then_closes_its_connection(
    network: _Network, clocks: _Clocks, http2: bool
) -> None:
    async with _pool(network, clocks, http2=http2, max_idle=None) as pool:
        await network.get(pool)
        pool.retire()  # so that the one below is not the first, which every later one must match
        lent = len(network.endpoints)
        async with (
            request(pool, "GET", f"{_URL}/held") as (_, one),
            request(pool, "GET", f"{_URL}/held") as (_, other),
        ):
            busy = [writer for _, writer in network.endpoints[lent::4]]
            pool.retire()
            dials = network.dials
            assert await network.get(pool) == b"last"
            assert network.dials == dials + 1

            network.finish.set()
            assert await one.read() == b"first last"
            assert not busy[-1].is_closing()  # over h2 both share it, so the other response still needs it
            assert await other.read() == b"first last"
        assert all(writer.is_closing() for writer in busy)
        assert pool._retired_h2 == set()

        await network.get(pool)
        assert network.dials == dials + 1


async def test_an_open_stream_keeps_a_silent_h2_connection_that_new_requests_avoid(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=True, max_idle=timedelta(seconds=40)) as pool:
        async with request(pool, "GET", f"{_URL}/held") as (_, body):
            first = await anext(aiter(body))
            clocks.run(timedelta(seconds=41))
            await network.get(pool)
            assert network.dials == 2

            network.finish.set()
            assert (first, await body.read()) == (b"first ", b"last")


async def test_closing_the_pool_ends_a_response_on_a_retired_h2_connection(network: _Network, clocks: _Clocks) -> None:
    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        async with request(pool, "GET", f"{_URL}/held") as (_, body):
            chunks = aiter(body)
            assert await anext(chunks) == b"first "
            pool.retire()

            await pool.aclose()

            with pytest.raises(ConnectionError):
                await anext(chunks)
            assert pool._retired_h2 == set()


async def test_closing_the_pool_does_not_wait_for_an_h2_server_that_has_gone_silent(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=True, max_idle=timedelta(seconds=40)) as pool:
        await network.get(pool)
        await network.lose_flows()
        clocks.run(timedelta(seconds=41))

    await network.tasks[-1]  # which ends once the client closes, or sends the parting `GOAWAY`
    assert not network.lost.is_set()


async def test_a_request_that_fails_on_a_retired_h2_connection_closes_it(network: _Network, clocks: _Clocks) -> None:
    timeout = _OnDemand()

    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        failing = asyncio.create_task(network.get(pool, "/silent", timeout))
        await network.arrived.wait()
        pool.retire()
        assert len(pool._retired_h2) == 1

        timeout.expire()
        with pytest.raises(ReadTimeout):
            await failing

        assert pool._retired_h2 == set()
        assert network.endpoints[0][1].is_closing()


async def test_an_h2_connection_that_stays_silent_through_a_read_timeout_is_not_reused(
    network: _Network, clocks: _Clocks
) -> None:
    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        await network.get(pool)
        await network.lose_flows()
        with pytest.raises(ReadTimeout):
            async with request(pool, "GET", _URL, timeout=Timeout(read=_INSTANT)):
                raise AssertionError("nothing can answer")  # pragma: no cover
        network.lost.clear()

        assert await network.get(pool) == b"last"
        assert network.dials == 2


async def test_an_h2_connection_that_goes_silent_during_a_response_is_not_reused(
    network: _Network, clocks: _Clocks
) -> None:
    timeout = _OnDemand()
    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        async with request(pool, "GET", f"{_URL}/held", timeout=timeout) as (_, body):
            chunks = aiter(body)
            assert await anext(chunks) == b"first "
            await network.lose_flows()
            rest = asyncio.ensure_future(anext(chunks))
            while len(timeout.scopes) < 3:  # one for the head, and one per chunk waited for
                await asyncio.sleep(0)
            timeout.expire()
            with pytest.raises(ReadTimeout):
                await rest
        network.lost.clear()

        assert await network.get(pool) == b"last"
        assert network.dials == 2


async def test_an_h2_connection_that_goes_silent_during_an_upload_is_not_reused(
    network: _Network, clocks: _Clocks
) -> None:
    lost = asyncio.Event()

    async def upload() -> AsyncIterator[bytes]:
        await lost.wait()
        yield b"x" * 100_000  # more than the default flow-control window, which nothing will reopen

    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        limits = Timeout(write=_INSTANT)
        async with request(pool, "POST", f"{_URL}/held", body=upload(), timeout=limits) as (_, body):
            chunks = aiter(body)
            assert await anext(chunks) == b"first "
            await network.lose_flows()
            lost.set()
            with pytest.raises(WriteTimeout):
                await anext(chunks)
        network.lost.clear()

        assert await network.get(pool) == b"last"
        assert network.dials == 2


@pytest.mark.parametrize("retired", [pytest.param(True, id="retire"), pytest.param(False, id="read-timeout")])
async def test_requests_waiting_for_a_stream_leave_an_h2_connection_that_is_given_up_on(retired: bool) -> None:
    peers: list[H2Peer] = []
    timeout = _OnDemand()

    def dial() -> Endpoint:
        peer = H2Peer.new()
        if not peers:
            peer.conn.update_settings({h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: 1})
            peer.flush()
        peers.append(peer)
        return peer.client

    async def get(limits: Timeout = _NO_TIMEOUT) -> bytes:
        async with request(pool, "GET", _URL, timeout=limits) as (_, body):
            return await body.read()

    try:
        async with ConnectionPool(connect=dialing(dial), force_http2_cleartext=True, max_idle=None) as pool:
            first = asyncio.create_task(get())
            while not peers:
                await asyncio.sleep(0)
            peers[0].respond(await peers[0].requested())
            assert await first == b"done"  # so the server's settings are in, and don't count as an answer below
            (connection,) = pool._h2.values()
            stuck = asyncio.create_task(get(timeout))
            await peers[0].requested()
            waiting = [asyncio.create_task(get()) for _ in range(2)]
            while connection.exchanges != 3:
                await asyncio.sleep(0)

            if retired:
                pool.retire()
            else:
                timeout.expire()

            async with asyncio.timeout(5):
                while len(peers) < 2:
                    await asyncio.sleep(0)
                for _ in waiting:
                    peers[1].respond(await peers[1].requested())
                assert await asyncio.gather(*waiting) == [b"done", b"done"]
            assert len(peers) == 2

            if retired:
                assert not stuck.done()  # its request was already sent, so it stays
                timeout.expire()
            with pytest.raises(ReadTimeout):
                await stuck
            assert peers[0].client[1].is_closing()
    finally:
        await close_endpoints(*(end for peer in peers for end in (peer.client, peer.server)))


async def test_a_timeout_raised_by_the_request_body_does_not_cost_the_h2_connection(
    network: _Network, clocks: _Clocks
) -> None:
    async def upload() -> AsyncIterator[bytes]:
        await network.arrived.wait()
        yield b"part"
        raise ReadTimeout  # as when the body is another response, which stalled

    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        await network.get(pool)
        with pytest.raises(ReadTimeout):
            async with request(pool, "POST", f"{_URL}/silent", body=upload()):
                raise AssertionError("the server never answers")  # pragma: no cover

        await network.get(pool)
        assert network.dials == 1


async def test_a_slow_response_does_not_cost_an_h2_connection_that_is_otherwise_alive(
    network: _Network, clocks: _Clocks
) -> None:
    timeout = _OnDemand()

    async with _pool(network, clocks, http2=True, max_idle=None) as pool:
        await network.get(pool)
        waiting = asyncio.create_task(network.get(pool, "/silent", timeout))
        await network.arrived.wait()
        await network.get(pool)
        timeout.expire()
        with pytest.raises(ReadTimeout):
            await waiting

        await network.get(pool)
        assert network.dials == 1


async def test_a_read_timeout_reaches_the_caller_of_an_h2_upload_that_nothing_is_reading() -> None:
    peer = H2Peer.new()
    timeout = _OnDemand()

    async def post() -> None:
        async with request(pool, "POST", _URL, body=large_upload(), timeout=timeout):
            raise AssertionError("nothing can answer")  # pragma: no cover

    try:
        async with ConnectionPool(connect=dialing(lambda: peer.client), force_http2_cleartext=True) as pool:
            posting = asyncio.create_task(post())
            await peer.filled()
            timeout.expire()
            with pytest.raises(ReadTimeout):
                await posting
    finally:
        await close_endpoints(peer.client, peer.server)
