"""
The stream benchmark's contenders: each pipeline shape over the same items and stages,
the `tee` fan-out, and the agreement check on their sums.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from functools import partial
from itertools import pairwise

import anyio
from aiostream import pipe
from aiostream import stream
from anyio.abc import ObjectReceiveStream
from anyio.abc import ObjectSendStream
from without_streams import Processor
from without_streams import Stream
from without_streams import compose
from without_streams import from_fold
from without_streams import from_map
from without_streams import from_sink
from without_streams import stream_from_iterable
from without_streams import tee

from benchmarks.timing import agreed

FLOOR = "async generators"

type Pipeline = Callable[[int, int], Awaitable[int]]


def expected(items: int, stages: int) -> int:
    """The sum every pipeline must produce: each of `range(items)` plus `stages`."""
    return sum(range(items)) + items * stages


async def generator_chain(items: int, stages: int) -> int:
    """The floor: one hand-written async generator per stage, the addition inline."""

    async def source() -> AsyncIterator[int]:
        for value in range(items):
            yield value

    async def plus_one(inputs: AsyncIterator[int]) -> AsyncIterator[int]:
        async for value in inputs:
            yield value + 1

    chain = source()
    for _ in range(stages):
        chain = plus_one(chain)
    total = 0
    async for value in chain:
        total += value
    return total


async def increment(value: int) -> int:
    return value + 1


async def add(value: int, total: int) -> int:
    return total + value


async def without_streams_chain(items: int, stages: int) -> int:
    """`from_map` stages joined by `compose`, drained by a `from_fold` sum."""
    stage: Processor[int, int] = from_map(increment)
    pipeline = stage
    for _ in range(stages - 1):
        pipeline = compose(pipeline, stage)
    return await from_fold(0, add)(pipeline(stream_from_iterable(range(items))))


async def aiostream_chain(items: int, stages: int) -> int:
    """Aiostream's `map` operator, piped once per stage, with a plain function."""
    chain = stream.iterate(range(items))
    for _ in range(stages):
        chain = chain | pipe.map(lambda value: value + 1)
    total = 0
    async with chain.stream() as streamer:
        async for value in streamer:
            total += value
    return total


async def queue_chain(items: int, stages: int, *, buffer: int) -> int:
    """One task per stage, joined by bounded `asyncio.Queue`s, shut down to end."""
    queues: list[asyncio.Queue[int]] = [asyncio.Queue(maxsize=buffer) for _ in range(stages + 1)]

    async def feed() -> None:
        for value in range(items):
            await queues[0].put(value)
        queues[0].shutdown()

    async def plus_one(inputs: asyncio.Queue[int], outputs: asyncio.Queue[int]) -> None:
        try:
            while True:
                await outputs.put(await inputs.get() + 1)
        except asyncio.QueueShutDown:
            outputs.shutdown()

    total = 0

    async def drain() -> None:
        nonlocal total
        try:
            while True:
                total += await queues[-1].get()
        except asyncio.QueueShutDown:
            return

    async with asyncio.TaskGroup() as group:
        group.create_task(feed())
        for inputs, outputs in pairwise(queues):
            group.create_task(plus_one(inputs, outputs))
        group.create_task(drain())
    return total


async def anyio_chain(items: int, stages: int, *, buffer: int) -> int:
    """One task per stage, joined by anyio memory object streams, closed to end."""
    pairs = [anyio.create_memory_object_stream[int](max_buffer_size=buffer) for _ in range(stages + 1)]

    async def feed(outputs: ObjectSendStream[int]) -> None:
        async with outputs:
            for value in range(items):
                await outputs.send(value)

    async def plus_one(inputs: ObjectReceiveStream[int], outputs: ObjectSendStream[int]) -> None:
        async with inputs, outputs:
            async for value in inputs:
                await outputs.send(value + 1)

    total = 0

    async def drain(inputs: ObjectReceiveStream[int]) -> None:
        nonlocal total
        async with inputs:
            async for value in inputs:
                total += value

    async with anyio.create_task_group() as group:
        group.start_soon(feed, pairs[0][0])
        for (_, inputs), (outputs, _) in pairwise(pairs):
            group.start_soon(plus_one, inputs, outputs)
        group.start_soon(drain, pairs[-1][1])
    return total


def contenders(*, buffer: int) -> dict[str, Pipeline]:
    """Every pipeline under test, the push chains bounded to `buffer` per hop."""
    return {
        FLOOR: generator_chain,
        "without-streams": without_streams_chain,
        "aiostream": aiostream_chain,
        "asyncio queues": partial(queue_chain, buffer=buffer),
        "anyio streams": partial(anyio_chain, buffer=buffer),
    }


async def agreed_total(items: int, stages: int, *, buffer: int) -> int:
    """The sum every pipeline produces, having proven they all produce the right one."""
    totals = {"expected": expected(items, stages)}
    for name, pipeline in contenders(buffer=buffer).items():
        totals[name] = await pipeline(items, stages)
    return agreed(f"{items} items through {stages} stages", totals)


async def fan_out(items: int, *, branches: int, buffer: int) -> tuple[int, ...]:
    """`items` integers `tee`d to `branches` summing sinks, returning each branch's sum."""
    totals = [0] * branches

    def summer(index: int) -> Callable[[Stream[int]], Awaitable[None]]:
        async def step(value: int) -> None:
            totals[index] += value

        return from_sink(step)

    await tee(*(summer(index) for index in range(branches)), buffer=buffer)(stream_from_iterable(range(items)))
    return tuple(totals)
