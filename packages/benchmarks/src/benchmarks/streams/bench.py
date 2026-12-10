"""
Per-stage cost of a stream pipeline: N integers through K stages that each add one.

The stage does almost nothing on purpose, so what is timed is what a pipeline charges
to move one item across one stage boundary. The contenders split into two shapes:
*pull* chains, where each stage is an async iterator over the one before it and
everything runs in one task (an async-generator chain, without-streams, aiostream),
and *push* chains, where each stage is its own task connected to the next by a
bounded buffer (asyncio queues, anyio memory object streams). A push chain pays a
task switch per hop; a pull chain pays an `__anext__` per hop.

A second table sweeps `tee`'s buffer, the one tuning knob without-streams exposes:
`buffer=1` runs the branches in lockstep, and the sweep shows how much of a fan-out's
cost that lockstep is.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterable
from functools import partial

from benchmarks.streams.contenders import FLOOR
from benchmarks.streams.contenders import agreed_total
from benchmarks.streams.contenders import contenders
from benchmarks.streams.contenders import fan_out
from benchmarks.timing import Timing
from benchmarks.timing import measure_async
from benchmarks.timing import print_comparison


async def compare(*, items: int, stages: int, buffer: int, number: int, repeat: int, collect: bool) -> None:
    await agreed_total(items, stages, buffer=buffer)
    print(f"\n{items:,} items through {stages} stage{'s' * (stages != 1)}, push chains buffered {buffer} per hop")
    timings = {
        name: await measure_async(partial(pipeline, items, stages), number=number, repeat=repeat, collect=collect)
        for name, pipeline in contenders(buffer=buffer).items()
    }
    print_comparison(timings, per=items * stages, unit="item-stage", floor=FLOOR)


async def tee_sweep(
    *, items: int, branches: int, buffers: Iterable[int], number: int, repeat: int, collect: bool
) -> None:
    print(f"\ntee: {items:,} items to {branches} summing sinks, by buffer size")
    timings: dict[str, Timing] = {}
    for buffer in buffers:
        if await fan_out(items, branches=branches, buffer=buffer) != (sum(range(items)),) * branches:
            raise SystemExit(f"tee with buffer={buffer} lost or duplicated items")
        timings[f"buffer={buffer}"] = await measure_async(
            partial(fan_out, items, branches=branches, buffer=buffer), number=number, repeat=repeat, collect=collect
        )
    print_comparison(timings, per=items, unit="item", floor=None)


async def run(arguments: argparse.Namespace) -> None:
    collect = not arguments.gc_off
    for stages in arguments.stages:
        await compare(
            items=arguments.items,
            stages=stages,
            buffer=arguments.buffer,
            number=arguments.number,
            repeat=arguments.repeat,
            collect=collect,
        )
    await tee_sweep(
        items=arguments.items,
        branches=arguments.branches,
        buffers=arguments.tee_buffers,
        number=arguments.number,
        repeat=arguments.repeat,
        collect=collect,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--items", type=int, default=20_000, help="items through each pipeline")
    parser.add_argument("--stages", type=int, nargs="+", default=[1, 4, 16], help="stage counts to run")
    parser.add_argument("--buffer", type=int, default=64, help="buffer per hop in the push chains")
    parser.add_argument("--branches", type=int, default=2, help="sinks in the tee sweep")
    parser.add_argument("--tee-buffers", type=int, nargs="+", default=[1, 8, 64, 512], help="tee buffers to sweep")
    parser.add_argument("--number", type=int, default=1, help="pipeline runs per timed batch")
    parser.add_argument("--repeat", type=int, default=7, help="timed batches per contender")
    parser.add_argument("--gc-off", action="store_true", help="measure with the collector disabled")
    arguments = parser.parse_args()
    if min(arguments.stages) < 1:
        parser.error("--stages takes counts of at least 1")
    print(f"garbage collection {'off' if arguments.gc_off else 'on'}, best of {arguments.repeat} batches")
    asyncio.run(run(arguments))


if __name__ == "__main__":
    main()
