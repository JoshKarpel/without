"""
What an HTTP/2 connection does when its server falls silent under an open request.

The server is an `h2.Connection` that the test drives a frame at a time, and the sleeps
are the test's own, so each `PING` is due exactly when a test says so and nothing waits.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta

import h2.config
import h2.connection
import h2.events
import h2.settings
import pytest
from without_http import ClientRequest
from without_http import ConnectionPool
from without_http import Http2Ping
from without_http import Timeout
from without_http import request
from without_http.client import _NO_TIMEOUT
from without_http.socket_options import SocketOptions
from without_http.testing import Endpoint
from without_http.testing import _PipeTransport
from without_http.testing import pipe

_URL = "http://testserver"
_PING = Http2Ping(interval=timedelta(seconds=10), timeout=timedelta(seconds=25))


@dataclass(slots=True)
class _Clock:
    """A clock and the sleeps on it, both moved only by `run`."""

    now: float = 5_000.0
    sleeping: dict[asyncio.Future[None], float] = field(default_factory=dict)
    slept: asyncio.Event = field(default_factory=asyncio.Event)

    async def sleep(self, duration: timedelta) -> None:
        waking = asyncio.get_running_loop().create_future()
        self.sleeping[waking] = self.now + duration.total_seconds()
        self.slept.set()
        try:
            await waking
        finally:
            self.sleeping.pop(waking, None)

    def run(self, elapsed: timedelta) -> None:
        self.now += elapsed.total_seconds()
        for waking in [waking for waking, due in self.sleeping.items() if due <= self.now]:
            del self.sleeping[waking]
            waking.set_result(None)

    async def asleep(self) -> timedelta:
        """How long until the one sleeper is due, once there is one."""
        while not self.sleeping:
            self.slept.clear()
            await self.slept.wait()
        (due,) = self.sleeping.values()
        return timedelta(seconds=due - self.now)


@dataclass(slots=True)
class _Peer:
    """The server's end of one connection, which reads and answers only when it is asked to."""

    client: Endpoint
    server: Endpoint
    conn: h2.connection.H2Connection
    events: list[h2.events.Event] = field(default_factory=list)

    @classmethod
    def new(cls) -> _Peer:
        client, server = pipe()
        conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=False))
        conn.initiate_connection()
        peer = cls(client=client, server=server, conn=conn)
        peer.flush()
        return peer

    def flush(self) -> None:
        self.server[1].write(self.conn.data_to_send())

    async def until[E: h2.events.Event](self, kind: type[E]) -> tuple[E, list[h2.events.Event]]:
        """The next event of this kind, and those that came before it. The replies wait for `flush`."""
        before: list[h2.events.Event] = []
        while True:
            while self.events:
                event = self.events.pop(0)
                if isinstance(event, kind):
                    return event, before
                before.append(event)
            self.events += self.conn.receive_data(await self.server[0].read(65536))

    async def requested(self) -> int:
        """The next request's stream, having had no `PING` before it."""
        received, before = await self.until(h2.events.RequestReceived)
        assert not [event for event in before if isinstance(event, h2.events.PingReceived)]
        return received.stream_id

    def respond(self, stream_id: int, body: bytes = b"done", *, start: bool = True, end: bool = True) -> None:
        if start:
            self.conn.send_headers(stream_id, [(":status", "200")])
        self.conn.send_data(stream_id, body, end_stream=end)
        self.flush()


@dataclass(slots=True)
class _Network:
    """Dials a new `_Peer` each time, and keeps them so that none is collected and closed."""

    peers: list[_Peer] = field(default_factory=list)

    async def connect(
        self,
        host: str,
        port: int,
        *,
        ssl_context: ssl.SSLContext | None,
        timeout: Timeout = _NO_TIMEOUT,  # noqa: ASYNC109 - the `Connect` signature
        socket_options: SocketOptions = (),
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
        self.peers.append(_Peer.new())
        return (*self.peers[-1].client, "http/1.1")


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def network() -> AsyncIterator[_Network]:
    network = _Network()
    yield network
    for peer in network.peers:
        peer.client[1].close()
        peer.server[1].close()
    await asyncio.sleep(0)  # each close reports `connection_lost` on the loop's next pass


def _pool(
    network: _Network, clock: _Clock, *, ping: Http2Ping | None = _PING, max_idle: timedelta | None = None
) -> ConnectionPool:
    return ConnectionPool(
        connect=network.connect,
        force_http2_cleartext=True,
        max_idle=max_idle,
        http2_ping=ping,
        wall_clock=lambda: clock.now,
        _monotonic_clock=lambda: clock.now,
        _sleep=clock.sleep,
    )


async def _get(pool: ConnectionPool) -> bytes:
    async with request(pool, "GET", _URL) as (_, body):
        return await body.read()


async def _dialed(network: _Network, count: int) -> _Peer:
    while len(network.peers) < count:
        await asyncio.sleep(0)
    return network.peers[count - 1]


async def _heard(pool: ConnectionPool, reads: int) -> int:
    """Wait for the client to have read something since it had read this many times."""
    (connection,) = pool._h2.values()
    while connection._reads <= reads:
        await asyncio.sleep(0)
    return connection._reads


async def test_a_ping_keeps_a_slow_server_from_being_taken_for_a_dead_one(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock, max_idle=timedelta(seconds=15)) as pool:
        slow = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        reads = await _heard(pool, 1)

        for _ in range(3):
            assert await clock.asleep() == timedelta(seconds=10)
            clock.run(timedelta(seconds=10))
            await peer.until(h2.events.PingReceived)
            peer.flush()
            reads = await _heard(pool, reads)
            # Asleep for the rest of the wait, so nothing more is due until it is over.
            assert await clock.asleep() == timedelta(seconds=10)
        clock.run(timedelta(seconds=9))

        other = asyncio.create_task(_get(pool))
        peer.respond(await peer.requested(), b"other")
        assert await other == b"other"
        assert len(network.peers) == 1

        peer.respond(stream_id)
        assert await slow == b"done"


async def test_a_ping_nothing_answers_fails_the_requests_waiting_for_a_response(
    network: _Network, clock: _Clock
) -> None:
    async with _pool(network, clock) as pool:
        waiting = [asyncio.create_task(_get(pool)) for _ in range(2)]
        peer = await _dialed(network, 1)
        for _ in waiting:
            await peer.requested()
        await _heard(pool, 1)

        assert await clock.asleep() == timedelta(seconds=10)
        clock.run(timedelta(seconds=10))
        await peer.until(h2.events.PingReceived)
        for step in (10, 10, 5):  # 25 seconds, looking for an answer every interval
            assert await clock.asleep() == timedelta(seconds=step)
            assert not any(task.done() for task in waiting)
            clock.run(timedelta(seconds=step))

        for task in waiting:
            with pytest.raises(ConnectionError, match="did not answer an HTTP/2 PING within 0:00:25"):
                await task
        assert peer.client[1].is_closing()

        after = asyncio.create_task(_get(pool))
        replacement = await _dialed(network, 2)
        replacement.respond(await replacement.requested())
        assert await after == b"done"


async def test_a_ping_nothing_answers_fails_a_body_rather_than_ending_it(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        reading = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        reads = await _heard(pool, 1)
        peer.respond(stream_id, b"the first part of ", end=False)
        await _heard(pool, reads)

        clock.run(await clock.asleep())
        await peer.until(h2.events.PingReceived)
        for _ in range(3):
            clock.run(await clock.asleep())

        with pytest.raises(ConnectionError, match="did not answer an HTTP/2 PING"):
            await reading


async def test_a_ping_nothing_answers_spares_a_response_that_had_all_arrived(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(pool(ClientRequest("GET", _URL)))
        peer = await _dialed(network, 1)
        answered_id = await peer.requested()
        waiting = asyncio.create_task(_get(pool))
        await peer.requested()
        peer.respond(answered_id, b"all of it")
        response = await answered

        clock.run(await clock.asleep())
        await peer.until(h2.events.PingReceived)
        for _ in range(3):
            clock.run(await clock.asleep())
        with pytest.raises(ConnectionError, match="did not answer an HTTP/2 PING"):
            await waiting

        assert await response.body.read() == b"all of it"


async def test_a_server_that_sends_but_has_stopped_reading_is_not_taken_for_a_dead_one(
    network: _Network, clock: _Clock
) -> None:
    async def endless() -> AsyncIterator[bytes]:
        while True:
            yield b"x" * 100_000

    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(pool(ClientRequest("POST", _URL, body=endless())))
        peer = await _dialed(network, 1)
        # Windows this wide leave the connection's own buffer as the only thing that can fill.
        peer.conn.update_settings({h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: 2**30})
        peer.conn.increment_flow_control_window(2**30)
        peer.flush()
        stream_id = await peer.requested()
        transport = peer.client[1].transport
        assert isinstance(transport, _PipeTransport)
        while not transport._paused:
            await asyncio.sleep(0)

        (connection,) = pool._h2.values()
        for start in (True, False, False):
            reads = connection._reads
            peer.respond(stream_id, b"more ", start=start, end=False)
            await asyncio.wait_for(_heard(pool, reads), timeout=5)
            clock.run(timedelta(seconds=9))
        response = await answered
        assert await anext(aiter(response.body)) == b"more "
        await response.body.aclose()


async def test_a_late_answer_saves_the_connection_and_the_next_ping_counts_from_it(
    network: _Network, clock: _Clock
) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        reads = await _heard(pool, 1)

        clock.run(await clock.asleep())
        await peer.until(h2.events.PingReceived)
        clock.run(await clock.asleep())
        assert await clock.asleep() == timedelta(seconds=10)
        clock.run(timedelta(seconds=4))
        peer.flush()  # 14 seconds after the `PING`
        await _heard(pool, reads)
        clock.run(await clock.asleep())

        assert await clock.asleep() == timedelta(seconds=4)
        clock.run(timedelta(seconds=4))
        await peer.until(h2.events.PingReceived)
        peer.respond(stream_id)
        assert await waiting == b"done"


async def test_anything_the_server_sends_puts_off_the_next_ping(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        reads = await _heard(pool, 1)

        assert await clock.asleep() == timedelta(seconds=10)
        clock.run(timedelta(seconds=7))
        peer.respond(stream_id, b"some ", end=False)
        await _heard(pool, reads)
        clock.run(timedelta(seconds=3))
        assert await clock.asleep() == timedelta(seconds=7)

        peer.respond(stream_id, b"more", start=False)
        assert await waiting == b"some more"


async def test_no_ping_is_sent_until_a_request_is_open(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        await clock.asleep()
        peer.respond(stream_id)
        assert await answered == b"done"
        clock.run(timedelta(seconds=10))
        (connection,) = pool._h2.values()
        assert connection._pinger is not None
        await connection._pinger
        clock.run(timedelta(days=1))

        opened = asyncio.create_task(_get(pool))
        stream_id = await peer.requested()  # which fails if a `PING` came first
        await peer.until(h2.events.PingReceived)  # at once, since the connection has long been quiet
        peer.respond(stream_id)
        assert await opened == b"done"


async def test_pings_run_on_the_real_clock_by_default(network: _Network) -> None:
    ping = Http2Ping(interval=timedelta(milliseconds=1), timeout=timedelta(milliseconds=1))
    async with ConnectionPool(connect=network.connect, force_http2_cleartext=True, http2_ping=ping) as pool:
        with pytest.raises(ConnectionError, match="did not answer an HTTP/2 PING"):
            await _get(pool)
        assert len(network.peers) == 1


async def test_nothing_is_timed_without_a_ping_setting(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock, ping=None) as pool:
        answered = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        peer.respond(await peer.requested())

        assert await answered == b"done"
        (connection,) = pool._h2.values()
        assert connection._pinger is None
        assert not clock.sleeping


async def test_a_connection_that_closes_leaves_no_ping_behind(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        await peer.requested()
        await clock.asleep()

        peer.server[1].close()

        with pytest.raises(ConnectionError, match="closed before the response completed"):
            await waiting
        assert not clock.sleeping


async def test_closing_the_pool_leaves_no_ping_behind(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        await peer.requested()
        await clock.asleep()

        await pool.aclose()

        assert not clock.sleeping
        with pytest.raises(ConnectionError, match="closed before the response completed"):
            await waiting


@pytest.mark.parametrize("interval", [timedelta(seconds=15), timedelta(seconds=16)])
def test_the_ping_interval_must_be_shorter_than_the_idle_limit(interval: timedelta) -> None:
    with pytest.raises(ValueError, match=f"interval must be shorter than max_idle, got {interval} and 0:00:15"):
        ConnectionPool(max_idle=timedelta(seconds=15), http2_ping=Http2Ping(interval=interval))


@pytest.mark.parametrize("max_idle", [timedelta(seconds=15, microseconds=1), None])
def test_any_ping_interval_goes_with_a_longer_idle_limit_or_none(max_idle: timedelta | None) -> None:
    ping = Http2Ping(interval=timedelta(seconds=15))
    assert ConnectionPool(max_idle=max_idle, http2_ping=ping).http2_ping == ping


@pytest.mark.parametrize("duration", [timedelta(0), timedelta(seconds=-1)])
def test_a_ping_needs_positive_durations(duration: timedelta) -> None:
    with pytest.raises(ValueError, match="interval must be positive"):
        Http2Ping(interval=duration)
    with pytest.raises(ValueError, match="timeout must be positive"):
        Http2Ping(interval=timedelta(seconds=10), timeout=duration)
