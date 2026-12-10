"""
DAG executor overhead and scheduling quality, against hand-written schedulers.

Two questions, one table each:

- **What does a node cost to schedule?** Every node is a no-op coroutine (the sum of
  its dependencies plus one), so the time per node is the executor's bookkeeping alone:
  readiness tracking, task creation, result passing. Three shapes stress it
  differently: a *chain* has no parallelism (one node in flight), *wide* fans out to
  every node at once, and a *lattice* is layers where each node reads two neighbours
  from the layer above.
- **Does it reach the critical path?** Every lattice node sleeps a seeded duration,
  so the best any scheduler can do is the longest path through the graph. A scheduler
  that starts each node the moment its dependencies finish reaches it; one that waits
  for a whole layer (level-by-level `gather`) pays for each layer's slowest node.

The contenders are the ways a project schedules a DAG without a library: tasks that
await their dependencies' tasks (the shortest correct concurrent version), `graphlib`
with `asyncio.wait`, a `gather` per topological level, and plain sequential awaits.
"""

from __future__ import annotations

import argparse
import asyncio

from benchmarks.dag.contenders import FLOOR
from benchmarks.dag.contenders import Shape
from benchmarks.dag.contenders import chain
from benchmarks.dag.contenders import lattice
from benchmarks.dag.contenders import no_op
from benchmarks.dag.contenders import prepared
from benchmarks.dag.contenders import sleeper
from benchmarks.dag.contenders import wide
from benchmarks.timing import format_duration
from benchmarks.timing import measure_async
from benchmarks.timing import print_comparison


async def overhead(shape: Shape, *, number: int, repeat: int, collect: bool) -> None:
    runs = await prepared(shape, no_op)
    print(f"\n{shape.name}: {shape.description}, no-op nodes")
    timings = {
        name: await measure_async(run, number=number, repeat=repeat, collect=collect) for name, run in runs.items()
    }
    print_comparison(timings, per=len(shape.dependencies), unit="node", floor=FLOOR)


async def makespan(shape: Shape, *, seed: int, low: float, high: float, repeat: int) -> None:
    step, critical = sleeper(shape, seed=seed, low=low, high=high)
    runs = await prepared(shape, step)
    print(
        f"\nmakespan: {shape.description}, each node sleeping {format_duration(low * 1e9)}"
        f" to {format_duration(high * 1e9)}; the critical path is {format_duration(critical * 1e9)}"
    )
    print(f"  {'contender':<22}{'best':>10}{'vs critical path':>18}")
    for name, run in runs.items():
        if name == FLOOR:
            continue  # the sum of every sleep: known without timing it, and slow to repeat
        timing = await measure_async(run, number=1, repeat=repeat)
        print(f"  {name:<22}{format_duration(timing.best):>10}{timing.best / (critical * 1e9):>17.2f}x")


async def run(arguments: argparse.Namespace) -> None:
    collect = not arguments.gc_off
    shapes = (chain(arguments.nodes), wide(arguments.nodes), lattice(arguments.layers, arguments.width))
    for shape in shapes:
        await overhead(shape, number=arguments.number, repeat=arguments.repeat, collect=collect)
    await makespan(
        lattice(arguments.layers, arguments.width),
        seed=arguments.seed,
        low=arguments.low_ms / 1e3,
        high=arguments.high_ms / 1e3,
        repeat=arguments.makespan_repeat,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--nodes", type=int, default=200, help="nodes in the chain and wide shapes")
    parser.add_argument("--layers", type=int, default=10, help="layers in the lattice")
    parser.add_argument("--width", type=int, default=20, help="nodes per lattice layer")
    parser.add_argument("--number", type=int, default=20, help="graph runs per timed batch")
    parser.add_argument("--repeat", type=int, default=9, help="timed batches per contender")
    parser.add_argument("--gc-off", action="store_true", help="measure with the collector disabled")
    parser.add_argument("--seed", type=int, default=7, help="seed for the makespan sleeps")
    parser.add_argument("--low-ms", type=float, default=1.0, help="shortest node sleep in the makespan run")
    parser.add_argument("--high-ms", type=float, default=10.0, help="longest node sleep in the makespan run")
    parser.add_argument("--makespan-repeat", type=int, default=3, help="runs per contender in the makespan table")
    arguments = parser.parse_args()
    print(f"garbage collection {'off' if arguments.gc_off else 'on'}, best of {arguments.repeat} batches")
    asyncio.run(run(arguments))


if __name__ == "__main__":
    main()
