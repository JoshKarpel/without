import asyncio
import gc
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta

import pytest
from without_async import sleep_forever
from without_async.testing import yield_once
from without_streams import collect
from without_streams import deadline
from without_streams import debounce
from without_streams import stream_from_iterable
from without_streams import stream_from_queue

LONG = timedelta(hours=1)


@dataclass(slots=True)
class Ticking:
    """A clock that moves on by `step` seconds every time it is read."""

    step: float
    now: float = 0.0

    def __call__(self) -> float:
        reading = self.now
        self.now += self.step
        return reading


@pytest.mark.parametrize(
    ("started", "latest", "expected"),
    [
        pytest.param(10.0, 10.0, 12.5, id="a fresh burst ends one quiet period on"),
        pytest.param(10.0, 15.0, 17.5, id="each arrival pushes the end back"),
        pytest.param(10.0, 18.0, 19.0, id="max_wait caps a trickle"),
    ],
)
def test_deadline_is_the_earlier_of_quiet_and_max_wait(started: float, latest: float, expected: float) -> None:
    assert deadline(started, latest, quiet=timedelta(seconds=2.5), max_wait=timedelta(seconds=9)) == expected


async def test_items_ready_together_are_one_burst() -> None:
    bursts = debounce(stream_from_iterable([3, 4, 5]), quiet=LONG, max_wait=LONG, max_items=10)

    assert await collect(bursts) == [[3, 4, 5]]


async def test_max_items_splits_a_burst() -> None:
    bursts = debounce(stream_from_iterable([3, 4, 5, 6, 7]), quiet=LONG, max_wait=LONG, max_items=2)

    assert await collect(bursts) == [[3, 4], [5, 6], [7]]


async def test_a_quiet_source_ends_the_burst() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue()
    bursts = debounce(
        stream_from_queue(queue), quiet=timedelta(seconds=1), max_wait=LONG, max_items=10, clock=Ticking(step=0.4)
    )

    queue.put_nowait(8)
    queue.put_nowait(9)
    first = await anext(bursts)
    queue.put_nowait(11)
    second = await anext(bursts)

    assert (first, second) == ([8, 9], [11])
    await bursts.aclose()


async def test_max_wait_ends_a_trickle_faster_than_quiet() -> None:
    bursts = debounce(
        stream_from_iterable(range(10)), quiet=LONG, max_wait=timedelta(seconds=3), max_items=100, clock=Ticking(step=1)
    )

    collected = await collect(bursts)

    assert len(collected) > 1
    assert [item for burst in collected for item in burst] == list(range(10))


async def test_a_set_collapses_repeats_and_bounds_distinct_items() -> None:
    bursts = debounce(
        stream_from_iterable(["a", "a", "b", "a", "c"]),
        quiet=LONG,
        max_wait=LONG,
        max_items=2,
        into=set,
        add=set.add,
    )

    assert await collect(bursts) == [{"a", "b"}, {"a", "c"}]


async def test_an_error_follows_the_burst_in_hand() -> None:
    async def failing() -> AsyncIterator[int]:
        yield 4
        raise RuntimeError("source broke")

    bursts = debounce(failing(), quiet=LONG, max_wait=LONG, max_items=10)

    assert await anext(bursts) == [4]
    with pytest.raises(RuntimeError, match="source broke"):
        await anext(bursts)


async def test_a_cancellation_the_source_raises_reaches_the_consumer() -> None:
    async def cancelled_after_one() -> AsyncIterator[int]:
        yield 4
        raise asyncio.CancelledError

    bursts = debounce(cancelled_after_one(), quiet=LONG, max_wait=LONG, max_items=10)

    assert await anext(bursts) == [4]
    # Bounded, since the failure this guards against is the consumer waiting forever.
    # Waited on rather than awaited, so the `CancelledError` is the source's and not this test's.
    next_burst = asyncio.create_task(anext(bursts))
    done, _ = await asyncio.wait({next_burst}, timeout=5)
    next_burst.cancel()
    assert done == {next_burst}
    with pytest.raises(asyncio.CancelledError):
        await next_burst


async def test_an_empty_source_yields_no_burst() -> None:
    assert await collect(debounce(stream_from_iterable([]), quiet=LONG, max_wait=LONG, max_items=1)) == []


async def test_a_full_burst_is_yielded_with_nothing_pulled_ahead() -> None:
    pulled: list[int] = []

    async def counting() -> AsyncIterator[int]:
        item = 0
        while True:
            pulled.append(item)
            yield item
            item += 1

    bursts = debounce(counting(), quiet=LONG, max_wait=LONG, max_items=3)

    assert await anext(bursts) == [0, 1, 2]
    await yield_once()
    assert pulled == [0, 1, 2]
    await bursts.aclose()


async def test_closing_cancels_the_pull_in_flight_and_runs_the_source_cleanup() -> None:
    cleaned_up = asyncio.Event()

    async def stalls_after_one() -> AsyncIterator[int]:
        try:
            yield 6
            await asyncio.Event().wait()
            yield 7  # pragma: no cover - the wait above never ends
        finally:
            cleaned_up.set()

    bursts = debounce(
        stalls_after_one(), quiet=timedelta(seconds=1), max_wait=LONG, max_items=10, clock=Ticking(step=0.6)
    )

    assert await anext(bursts) == [6]
    await bursts.aclose()

    assert cleaned_up.is_set()


async def test_cancelling_the_consumer_mid_pull_runs_the_source_cleanup() -> None:
    cleaned_up = asyncio.Event()
    waiting = asyncio.Event()

    async def stalls() -> AsyncIterator[int]:
        try:
            waiting.set()
            await asyncio.Event().wait()
            yield 7  # pragma: no cover - the wait above never ends
        finally:
            cleaned_up.set()

    bursts = debounce(stalls(), quiet=LONG, max_wait=LONG, max_items=10)
    consumer = asyncio.create_task(anext(bursts))
    await waiting.wait()
    consumer.cancel()

    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert cleaned_up.is_set()


async def test_a_burst_ended_on_time_keeps_its_pull_for_the_next() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue()
    bursts = debounce(
        stream_from_queue(queue), quiet=timedelta(seconds=1), max_wait=LONG, max_items=10, clock=Ticking(step=0.6)
    )

    queue.put_nowait(5)
    assert await anext(bursts) == [5]
    queue.put_nowait(12)
    assert await anext(bursts) == [12]
    await bursts.aclose()


async def test_an_error_never_raised_is_marked_retrieved_on_close() -> None:
    async def failing() -> AsyncIterator[int]:
        yield 4
        raise RuntimeError("never raised")

    bursts = debounce(failing(), quiet=LONG, max_wait=LONG, max_items=10)

    assert await anext(bursts) == [4]
    await bursts.aclose()


async def test_an_error_is_marked_retrieved_when_the_close_is_cancelled() -> None:
    reported: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: reported.append(context))

    async def close_and_cancel() -> None:
        async def failing() -> AsyncIterator[int]:
            yield 4
            try:
                await sleep_forever()
            finally:
                closing.cancel()  # the close is waiting for this cleanup to finish
                raise RuntimeError("never raised")

        bursts = debounce(failing(), quiet=timedelta(milliseconds=1), max_wait=LONG, max_items=10)
        assert await anext(bursts) == [4]

        closing = asyncio.ensure_future(bursts.aclose())
        with pytest.raises(asyncio.CancelledError):
            await closing

    await close_and_cancel()
    # asyncio reports a lost error when its future is collected. The cancellation's traceback
    # refers to that future, and is held until the turn it resumed this task in is over.
    await yield_once()
    gc.collect()
    assert reported == []


def test_max_items_below_one_is_refused_at_the_call() -> None:
    with pytest.raises(ValueError, match="max_items must be at least 1, but got 0"):
        debounce(stream_from_iterable([1]), quiet=LONG, max_wait=LONG, max_items=0)


async def test_a_timeout_the_source_holds_across_its_yields_still_fires() -> None:
    async def bounded() -> AsyncIterator[int]:
        try:
            async with asyncio.timeout(0.05):
                yield 1
                await asyncio.Event().wait()
        except TimeoutError:
            raise RuntimeError("the source's own timeout fired") from None

    bursts = debounce(bounded(), quiet=timedelta(milliseconds=1), max_wait=LONG, max_items=10)

    assert await anext(bursts) == [1]
    # Waited on rather than cancelled: cancelling the pull would wake the source's expired
    # timeout and raise the same error whether or not it fired on its own.
    second = asyncio.create_task(anext(bursts))
    done, _ = await asyncio.wait({second}, timeout=5)
    second.cancel()
    with pytest.raises(RuntimeError, match="the source's own timeout fired"):
        await second
    assert done == {second}


@pytest.mark.parametrize("error", [None, ValueError("lost")])
async def test_cancelling_the_consumer_as_the_source_answers_raises_only_the_cancellation(
    error: ValueError | None,
) -> None:
    ready = asyncio.Event()

    async def source() -> AsyncIterator[int]:
        await ready.wait()
        if error is not None:
            raise error
        yield 1

    bursts = debounce(source(), quiet=timedelta(seconds=1), max_wait=timedelta(seconds=2), max_items=10)
    consumer = asyncio.ensure_future(anext(bursts))
    # Two turns: one for the consumer to make its request, one for the source to wait on `ready`.
    await yield_once()
    await yield_once()

    # The source is due to resume before the cancelled consumer is.
    ready.set()
    consumer.cancel()

    with pytest.raises(asyncio.CancelledError):
        await consumer
