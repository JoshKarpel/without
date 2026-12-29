"""
What an HTTP/2 connection does when its server falls silent under an open request.

The server is an `h2.Connection` that the test drives a frame at a time, and the sleeps
are the test's own, so each `PING` is due exactly when a test says so and nothing waits.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta

import h2.events
import h2.exceptions
import pytest
from without_async import cancel_futures
from without_http import ClientRequest
from without_http import ConnectionPool
from without_http import Http2Ping
from without_http import request
from without_http.testing import Endpoint

from .helpers import H2Peer
from .helpers import close_endpoints
from .helpers import dialing
from .helpers import large_upload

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
class _Network:
    """Dials a new `H2Peer` each time, and keeps them so that none is collected and closed."""

    peers: list[H2Peer] = field(default_factory=list)

    def dial(self) -> Endpoint:
        self.peers.append(H2Peer.new())
        return self.peers[-1].client


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def network() -> AsyncIterator[_Network]:
    network = _Network()
    yield network
    await close_endpoints(*(end for peer in network.peers for end in (peer.client, peer.server)))


def _pool(
    network: _Network, clock: _Clock, *, ping: Http2Ping | None = _PING, max_idle: timedelta | None = None
) -> ConnectionPool:
    return ConnectionPool(
        connect=dialing(network.dial),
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


async def _dialed(network: _Network, count: int) -> H2Peer:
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
        reads = await _heard(pool, 0)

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
        await _heard(pool, 0)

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
        reads = await _heard(pool, 0)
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
    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(pool(ClientRequest("POST", _URL, body=large_upload())))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        await peer.filled()

        (connection,) = pool._h2.values()
        for start in (True, False, False):
            reads = connection._reads
            peer.respond(stream_id, b"more ", start=start, end=False)
            await asyncio.wait_for(_heard(pool, reads), timeout=5)
            clock.run(timedelta(seconds=9))
        response = await answered
        chunks = aiter(response.body)
        for _ in range(3):
            assert await asyncio.wait_for(anext(chunks), timeout=5) == b"more "
        await response.body.aclose()


async def test_a_reply_that_can_not_be_sent_does_not_stop_the_client_from_hearing_the_server(
    network: _Network, clock: _Clock
) -> None:
    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(pool(ClientRequest("POST", _URL, body=large_upload())))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        await peer.filled()

        (connection,) = pool._h2.values()
        reads = connection._reads
        peer.conn.ping(b"answerme")
        peer.flush()
        reads = await asyncio.wait_for(_heard(pool, reads), timeout=5)
        peer.respond(stream_id, b"more ", end=False)
        await asyncio.wait_for(_heard(pool, reads), timeout=5)
        response = await answered
        await response.body.aclose()


async def test_a_server_that_provokes_replies_is_not_heard_again_until_it_reads_them(
    network: _Network, clock: _Clock
) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(pool(ClientRequest("POST", _URL, body=large_upload())))
        peer = await _dialed(network, 1)
        await peer.requested()
        await peer.filled()

        (connection,) = pool._h2.values()
        reads = connection._reads
        for _ in range(4000):  # each acknowledged in 17 bytes, so past 64 KiB in all
            peer.conn.ping(b"answerme")
        peer.flush()
        reads = await asyncio.wait_for(_heard(pool, reads), timeout=5)
        peer.conn.ping(b"answerme")
        peer.flush()
        for _ in range(20):
            await asyncio.sleep(0)
        assert connection._reads == reads

        await peer.until(h2.events.PingAckReceived)
        reads = await asyncio.wait_for(_heard(pool, reads), timeout=5)
        await peer.stalled()
        for _ in range(2):  # the count starts again, so a few more are no trouble
            peer.conn.ping(b"answerme")
            peer.flush()
            reads = await asyncio.wait_for(_heard(pool, reads), timeout=5)

        await cancel_futures([waiting])


async def test_a_late_answer_saves_the_connection_and_the_next_ping_counts_from_it(
    network: _Network, clock: _Clock
) -> None:
    async with _pool(network, clock) as pool:
        waiting = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        reads = await _heard(pool, 0)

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
        reads = await _heard(pool, 0)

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


async def test_a_request_whose_headers_are_rejected_does_not_keep_pings_going(network: _Network, clock: _Clock) -> None:
    async with _pool(network, clock) as pool:
        answered = asyncio.create_task(_get(pool))
        peer = await _dialed(network, 1)
        stream_id = await peer.requested()
        await clock.asleep()
        with pytest.raises(h2.exceptions.ProtocolError, match="pseudo-header"):
            async with request(pool, "GET", _URL, headers=((b":unknown", b"value"),)):
                raise AssertionError("it was never sent")  # pragma: no cover
        peer.respond(stream_id)
        assert await answered == b"done"

        clock.run(timedelta(seconds=10))
        (connection,) = pool._h2.values()
        assert connection._pinger is not None
        await asyncio.wait_for(connection._pinger, timeout=5)


async def test_pings_run_on_the_real_clock_by_default(network: _Network) -> None:
    ping = Http2Ping(interval=timedelta(milliseconds=1), timeout=timedelta(milliseconds=1))
    async with ConnectionPool(connect=dialing(network.dial), force_http2_cleartext=True, http2_ping=ping) as pool:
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
