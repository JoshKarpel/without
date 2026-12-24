from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Coroutine
from collections.abc import Iterable
from contextlib import asynccontextmanager
from contextlib import suppress
from datetime import timedelta
from typing import NoReturn


@asynccontextmanager
async def timeout(duration: timedelta | None) -> AsyncIterator[None]:
    """
    Bound the `with` block by `duration`, or leave it unbounded when `None`.

    A `timedelta`-typed, nullable wrapper over `asyncio.timeout`: `None` disables the
    bound (an always-open context), and a duration raises `TimeoutError` if the block
    outlives it. Modelling "no limit" as `None` keeps that choice a first-class value at
    the call site, rather than a sentinel float threaded through the same parameter.
    """
    if duration is None:
        yield
        return
    async with asyncio.timeout(duration.total_seconds()):
        yield


async def sleep_forever() -> NoReturn:
    """
    Suspend the current task until it is cancelled.

    The idiom for a coroutine whose job is to stay alive until its surrounding
    scope tears it down: a server's run loop holding a bound socket open, a
    process that should idle until signalled. It awaits a future that never
    resolves, so it consumes nothing and ends only on cancellation.
    """
    never: asyncio.Future[NoReturn] = asyncio.get_running_loop().create_future()
    await never


async def settled[T](future: asyncio.Future[T]) -> T:
    """
    Await `future`, and hold on through a cancellation of the caller until it is done.

    For a future whose work has already happened by the time it is awaited (a store write
    recording an effect that has been performed, a renewal a server has already applied),
    where cancelling the await would not undo the work but would lose the record of it.
    The future is shielded, so the caller's cancellation does not reach it, and when one
    arrives the caller waits for the future to finish before the `CancelledError`
    propagates. What the future came to is then there to read off it, on the cancellation
    path as on the ordinary one.

    It waits through *repeated* cancellation, which is the ordinary case rather than
    stubbornness: a task torn down by a task group or a `gather` is commonly cancelled
    twice, once by the combinator and once by its caller's own teardown. `wait` rather than
    an `await` for that, so the future's own failure belongs to whoever reads it afterwards
    and does not replace the cancellation.
    """
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait([future])
        raise


async def cancel_futures[T](futures: Iterable[asyncio.Future[T] | None]) -> None:
    """
    Cancel every future, then await them all so their teardown completes.

    Two phases on purpose: cancelling the whole set *before* awaiting any of them
    lets them tear down concurrently, instead of serially cancelling and waiting
    for one at a time. `None` entries are skipped, so a caller holding an optional
    task (`task: asyncio.Task | None`) can pass it without a guard. The futures are
    materialized first, so a caller may pass a live set the awaits will mutate. Each
    future's own `CancelledError` is suppressed; any other exception it raises during
    teardown propagates, which also ends the loop, so the futures behind it in the set
    are cancelled but never awaited. That is the right order for a set of *pending*
    futures, where nothing has an exception to raise; pass one that may already hold a
    failure and the ones behind it lose their teardown to it. Filter to what is still
    running when the set can contain both.

    A cancellation of the caller while it waits here cancels the future it is waiting on
    once more, and propagates once every future has been awaited. So cleanup that has to
    follow this call belongs in a `finally` around it.
    """
    caller = asyncio.current_task()
    if caller is None:  # pragma: no cover - a coroutine that awaits a future is always in a task
        raise RuntimeError("cancel_futures has to be awaited from a task")
    cancellations = caller.cancelling()
    present = [future for future in futures if future is not None]
    for future in present:
        future.cancel()
    for future in present:
        with suppress(asyncio.CancelledError):
            await future
    # The caller's own cancellation arrives as the `CancelledError` of whichever future it
    # was awaiting, so the count is the only thing that tells it from the future's.
    if caller.cancelling() > cancellations:
        raise asyncio.CancelledError


@asynccontextmanager
async def background_task[T](coro: Coroutine[object, object, T]) -> AsyncIterator[asyncio.Task[T]]:
    """
    Run `coro` as a task for the duration of the `with` block.

    The task is started on entry and cancelled (then awaited) on exit, so it is
    bounded by the block and never leaks. If it finishes on its own with an
    exception, that surfaces when the block exits.
    """
    task = asyncio.create_task(coro)
    try:
        yield task
    finally:
        await cancel_futures([task])


async def as_async_iterator[T](items: AsyncIterable[T] | Iterable[T]) -> AsyncIterator[T]:
    """
    Normalize a sync or async iterable into a single async iterator.

    Lets code that consumes via `async for`/`anext` accept either kind without
    branching on the iteration protocol at every use.
    """
    if isinstance(items, AsyncIterable):
        async for item in items:
            yield item
    else:
        for item in items:
            yield item


async def limit_concurrency[T](
    aws: AsyncIterable[Awaitable[T]] | Iterable[Awaitable[T]],
    limit: int,
) -> AsyncIterator[asyncio.Future[T]]:
    """
    Run awaitables from `aws` with at most `limit` in flight, yielding each as it finishes.

    A bounded-concurrency driver: it pulls the next awaitable from `aws` only
    while fewer than `limit` are already running. So a *lazy* source (an async
    generator that produces each unit of work on demand) is never advanced past
    the limit. That is what lets it gate a side-effecting source: an accept loop
    whose generator awaits `socket.accept()` only when pulled will never accept
    more connections than it can serve.

    Each completed awaitable is yielded as a `Future`; call `.result()` on it to
    read the value or re-raise its exception. On early exit or cancellation, any
    still-running awaitables are cancelled and awaited, so none outlive the
    iteration.

    `limit` must be at least 1; a non-positive limit is a `ValueError`, since it
    could only ever stall the source rather than run it.

    Adapted from [Limiting concurrency in
    asyncio](https://death.andgravity.com/limit-concurrency).
    """
    if limit < 1:
        raise ValueError(f"limit must be at least 1, but got {limit}")
    source = as_async_iterator(aws)
    ended = False  # pragma: no mutate - only ever read as a bool, never identity-compared
    pending: set[asyncio.Future[T]] = set()
    try:
        while pending or not ended:
            while len(pending) < limit and not ended:
                try:
                    aw = await anext(source)
                except StopAsyncIteration:
                    ended = True
                else:
                    pending.add(asyncio.ensure_future(aw))
            if not pending:
                return
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            while done:
                yield done.pop()
    finally:
        await cancel_futures(pending)
