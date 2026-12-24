import asyncio
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from contextlib import suppress
from datetime import timedelta

import pytest
from without_async import as_async_iterator
from without_async import background_task
from without_async import cancel_futures
from without_async import limit_concurrency
from without_async import sleep_forever
from without_async import timeout
from without_async.testing import resolved_next_turn
from without_async.testing import yield_once


async def test_timeout_raises_when_the_block_outlives_the_duration() -> None:
    with pytest.raises(TimeoutError):
        async with timeout(timedelta(seconds=0.01)):
            await sleep_forever()


async def test_timeout_lets_a_block_finishing_in_time_through() -> None:
    async with timeout(timedelta(seconds=30)):
        result = 7

    assert result == 7


async def test_timeout_of_none_never_bounds_the_block() -> None:
    async with timeout(None):
        result = 11

    assert result == 11


async def test_background_task_runs_during_the_block_then_cancels_on_exit() -> None:
    started = asyncio.Event()

    async def worker() -> None:
        started.set()
        await sleep_forever()

    async with background_task(worker()) as task:
        await started.wait()
        assert not task.done()

    assert task.cancelled()


async def test_background_task_surfaces_a_worker_exception_on_exit() -> None:
    failing = asyncio.Event()

    async def worker() -> None:
        failing.set()
        raise ValueError("worker failed")

    with pytest.raises(ValueError, match="worker failed"):
        async with background_task(worker()):
            await failing.wait()  # the worker has run to its failure; exit must surface it


async def test_sleep_forever_blocks_until_cancelled() -> None:
    task = asyncio.create_task(sleep_forever())
    await yield_once()  # one turn so the task reaches its await; sleep_forever can never finish there

    assert not task.done()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_cancel_futures_cancels_then_awaits_every_future() -> None:
    torn_down = 0
    parked = asyncio.Semaphore(0)

    async def worker() -> None:
        nonlocal torn_down
        try:
            parked.release()
            await sleep_forever()
        finally:
            torn_down += 1

    tasks = [asyncio.create_task(worker()) for _ in range(4)]
    for _ in tasks:
        await parked.acquire()  # every worker is inside its try, parked on sleep_forever

    await cancel_futures(tasks)

    assert all(task.cancelled() for task in tasks)
    assert torn_down == 4


async def test_cancel_futures_skips_none_entries() -> None:
    torn_down = 0
    parked = asyncio.Event()

    async def worker() -> None:
        nonlocal torn_down
        try:
            parked.set()
            await sleep_forever()
        finally:
            torn_down += 1

    task = asyncio.create_task(worker())
    await parked.wait()  # the worker is inside its try, parked on sleep_forever

    await cancel_futures([None, task, None])

    assert task.cancelled()
    assert torn_down == 1


async def test_cancel_futures_propagates_a_non_cancellation_teardown_error() -> None:
    parked = asyncio.Event()

    async def worker() -> None:
        try:
            parked.set()
            await sleep_forever()
        except asyncio.CancelledError:
            raise ValueError("teardown failed") from None

    task = asyncio.create_task(worker())
    await parked.wait()  # the worker is parked on sleep_forever, so cancellation hits there

    with pytest.raises(ValueError, match="teardown failed"):
        await cancel_futures([task])


async def test_cancel_futures_propagates_its_callers_cancellation_once_every_future_is_torn_down() -> None:
    torn_down: list[str] = []
    parked = asyncio.Semaphore(0)

    async def worker(name: str) -> None:
        try:
            parked.release()
            await sleep_forever()
        finally:
            torn_down.append(name)

    tasks = [asyncio.create_task(worker(name)) for name in ("first", "second")]
    for _ in tasks:
        await parked.acquire()  # every worker is inside its try, parked on sleep_forever

    caller = asyncio.create_task(cancel_futures(tasks))
    await yield_once()  # the caller has cancelled both workers, and is waiting on the first
    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    assert sorted(torn_down) == ["first", "second"]


async def test_as_async_iterator_wraps_a_sync_iterable() -> None:
    collected = [value async for value in as_async_iterator([3, 1, 4, 1, 5])]

    assert collected == [3, 1, 4, 1, 5]


async def test_as_async_iterator_passes_through_an_async_iterable() -> None:
    async def counts() -> AsyncIterator[int]:
        for value in (9, 8, 7):
            yield value

    collected = [value async for value in as_async_iterator(counts())]

    assert collected == [9, 8, 7]


async def test_limit_concurrency_runs_every_awaitable_and_yields_its_result() -> None:
    async def work(value: int) -> int:
        return (await resolved_next_turn(value)) * 10

    results = [future.result() async for future in limit_concurrency((work(n) for n in range(1, 6)), limit=2)]

    assert sorted(results) == [10, 20, 30, 40, 50]


async def test_limit_concurrency_accepts_a_limit_of_one() -> None:
    async def work(value: int) -> int:
        return (await resolved_next_turn(value)) * 10

    results = [future.result() async for future in limit_concurrency((work(n) for n in range(1, 4)), limit=1)]

    assert sorted(results) == [10, 20, 30]


async def test_limit_concurrency_yields_each_awaitable_the_moment_it_finishes() -> None:
    release_slow = asyncio.Event()

    async def fast() -> str:
        return "fast"

    async def slow() -> str:
        await release_slow.wait()
        return "slow"

    # Both run under the limit, but only `fast` can finish. A driver that waited
    # for *all* in-flight awaitables (ALL_COMPLETED) would block here until `slow`
    # is released; yielding as-completed (FIRST_COMPLETED) surfaces `fast` at once.
    results = limit_concurrency([slow(), fast()], limit=2)
    first = await asyncio.wait_for(anext(results), timeout=timedelta(seconds=5).total_seconds())
    assert first.result() == "fast"

    release_slow.set()
    second = await anext(results)
    assert second.result() == "slow"


async def test_limit_concurrency_keeps_at_most_limit_in_flight() -> None:
    active = 0
    peak = 0

    async def work() -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1

    async for _ in limit_concurrency((work() for _ in range(9)), limit=3):
        pass

    assert peak == 3


async def test_limit_concurrency_pulls_the_source_lazily_only_below_the_limit() -> None:
    pulled = 0
    blocked = asyncio.Event()

    async def wait_blocked() -> None:
        await blocked.wait()

    async def source() -> AsyncIterator[Awaitable[None]]:
        nonlocal pulled
        while True:
            pulled += 1
            yield wait_blocked()

    async def consume() -> None:
        # The in-flight items block forever, so the loop never yields a value and
        # never exits normally; consume is cancelled instead.
        async for _ in limit_concurrency(source(), limit=4):  # pragma: no cover
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    try:
        # The four in-flight items never complete, so the source is never advanced
        # past the limit: it was pulled exactly four times, not a fifth.
        assert pulled == 4
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_limit_concurrency_cancels_in_flight_awaitables_on_early_exit() -> None:
    cancelled = 0

    async def work() -> None:
        nonlocal cancelled
        try:
            await sleep_forever()
        except asyncio.CancelledError:
            cancelled += 1
            raise

    async def consume() -> None:
        # The in-flight work blocks forever, so the loop never yields a value and
        # never exits normally; consume is cancelled instead.
        async for _ in limit_concurrency((work() for _ in range(7)), limit=3):  # pragma: no cover
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

    assert cancelled == 3


async def test_limit_concurrency_surfaces_an_awaitable_failure_through_the_future() -> None:
    async def boom() -> None:
        raise ValueError("work failed")

    async for future in limit_concurrency([boom()], limit=2):
        with pytest.raises(ValueError, match="work failed"):
            future.result()


@pytest.mark.parametrize("limit", [0, -3])
async def test_limit_concurrency_rejects_a_non_positive_limit(limit: int) -> None:
    empty: list[Awaitable[int]] = []
    with pytest.raises(ValueError, match="limit must be at least 1"):
        async for _ in limit_concurrency(empty, limit=limit):
            pass  # pragma: no cover - limit_concurrency raises before the first iteration


async def test_resolved_next_turn_drops_its_result_when_cancelled_first() -> None:
    # Cancelling before the scheduled turn cancels the future, so the call_soon
    # callback must skip set_result rather than raise InvalidStateError.
    task = asyncio.create_task(resolved_next_turn(42))
    await yield_once()  # let the task schedule its resolver and park on the future
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
