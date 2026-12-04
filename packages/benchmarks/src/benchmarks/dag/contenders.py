"""
The DAG benchmark's contenders: the graph shapes, the node steps, each scheduler, and the
agreement check on the value they compute.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Coroutine
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from graphlib import TopologicalSorter

from without_dag import Node
from without_dag import Plan
from without_dag import evaluate

from benchmarks.timing import agreed

FLOOR = "sequential"

# One node's work: its key and its dependencies' results, in declaration order.
type Step = Callable[[str, tuple[int, ...]], Coroutine[object, object, int]]
# A contender prepared for one shape and step: call it to run the graph once.
type Run = Callable[[], Awaitable[int]]


@dataclass(frozen=True, slots=True)
class Shape:
    """A graph to run: each key's dependencies, in order, and the key whose value is read."""

    name: str
    description: str
    dependencies: Mapping[str, tuple[str, ...]]
    target: str


def chain(nodes: int) -> Shape:
    dependencies = {f"n{index}": ((f"n{index - 1}",) if index else ()) for index in range(nodes)}
    return Shape("chain", f"{nodes} nodes in a line", dependencies, f"n{nodes - 1}")


def wide(nodes: int) -> Shape:
    middle = tuple(f"n{index}" for index in range(nodes))
    dependencies = {"source": (), **dict.fromkeys(middle, ("source",)), "sink": middle}
    return Shape("wide", f"one source, {nodes} parallel nodes, one sink", dependencies, "sink")


def lattice(layers: int, width: int) -> Shape:
    dependencies: dict[str, tuple[str, ...]] = {}
    for layer in range(layers):
        for column in range(width):
            above = () if layer == 0 else (f"l{layer - 1}c{column}", f"l{layer - 1}c{(column + 1) % width}")
            dependencies[f"l{layer}c{column}"] = above
    last = tuple(f"l{layers - 1}c{column}" for column in range(width))
    dependencies["sink"] = last
    return Shape("lattice", f"{layers} layers of {width}, each node reading two above", dependencies, "sink")


async def no_op(_key: str, inputs: tuple[int, ...]) -> int:
    return sum(inputs) + 1


def sleeper(shape: Shape, *, seed: int, low: float, high: float) -> tuple[Step, float]:
    """A step that sleeps a seeded duration per node, and the graph's critical path."""
    durations = {key: random.Random(f"{seed}:{key}").uniform(low, high) for key in shape.dependencies}

    async def step(key: str, inputs: tuple[int, ...]) -> int:
        await asyncio.sleep(durations[key])
        return sum(inputs) + 1

    @cache
    def finish(key: str) -> float:
        return durations[key] + max((finish(dependency) for dependency in shape.dependencies[key]), default=0.0)

    return step, max(finish(key) for key in shape.dependencies)


def without_dag(shape: Shape, step: Step) -> Run:
    """The `Plan` is compiled once and reused, as the API intends for a fixed graph."""

    def node(key: str, dependencies: tuple[str, ...]) -> Node:
        async def run(inputs: tuple[object, ...]) -> object:
            return await step(key, inputs)  # type: ignore[arg-type]  # every result is an int

        return Node(key, dependencies, run)

    plan = Plan.of(node(key, dependencies) for key, dependencies in shape.dependencies.items())

    async def call() -> int:
        return await evaluate(plan, shape.target, {}, None)  # type: ignore[return-value]  # the target's int

    return call


def awaiting_tasks(shape: Shape, step: Step) -> Run:
    """One task per node, created up front, each awaiting its dependencies' tasks."""

    async def call() -> int:
        tasks: dict[str, asyncio.Task[int]] = {}

        async def run(key: str) -> int:
            inputs = [await tasks[dependency] for dependency in shape.dependencies[key]]
            return await step(key, tuple(inputs))

        async with asyncio.TaskGroup() as group:
            for key in shape.dependencies:
                tasks[key] = group.create_task(run(key))
        return tasks[shape.target].result()

    return call


def graphlib_wait(shape: Shape, step: Step) -> Run:
    """`graphlib` readiness, spawning each ready node and `asyncio.wait`ing for any."""

    async def call() -> int:
        sorter = TopologicalSorter(shape.dependencies)
        sorter.prepare()
        results: dict[str, int] = {}
        running: dict[asyncio.Task[int], str] = {}
        while sorter.is_active():
            for key in sorter.get_ready():
                inputs = tuple(results[dependency] for dependency in shape.dependencies[key])
                running[asyncio.create_task(step(key, inputs))] = key
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                key = running.pop(task)
                results[key] = task.result()
                sorter.done(key)
        return results[shape.target]

    return call


def levels(shape: Shape) -> tuple[tuple[str, ...], ...]:
    """The graph's topological generations: each node one past its deepest dependency."""
    depth: dict[str, int] = {}
    for key in TopologicalSorter(shape.dependencies).static_order():
        depth[key] = 1 + max((depth[dependency] for dependency in shape.dependencies[key]), default=-1)
    grouped: dict[int, list[str]] = {}
    for key, level in depth.items():
        grouped.setdefault(level, []).append(key)
    return tuple(tuple(grouped[level]) for level in sorted(grouped))


def level_gather(shape: Shape, step: Step) -> Run:
    """A `gather` per topological level: concurrent within a level, a barrier between."""
    generations = levels(shape)

    async def call() -> int:
        results: dict[str, int] = {}
        for generation in generations:
            values = await asyncio.gather(
                *(step(key, tuple(results[dependency] for dependency in shape.dependencies[key])) for key in generation)
            )
            results.update(zip(generation, values, strict=True))
        return results[shape.target]

    return call


def sequential(shape: Shape, step: Step) -> Run:
    """Every node awaited in turn, in topological order: no concurrency, least bookkeeping."""
    order = tuple(TopologicalSorter(shape.dependencies).static_order())

    async def call() -> int:
        results: dict[str, int] = {}
        for key in order:
            results[key] = await step(key, tuple(results[dependency] for dependency in shape.dependencies[key]))
        return results[shape.target]

    return call


CONTENDERS: dict[str, Callable[[Shape, Step], Run]] = {
    FLOOR: sequential,
    "without-dag": without_dag,
    "tasks awaiting tasks": awaiting_tasks,
    "graphlib + wait": graphlib_wait,
    "gather per level": level_gather,
}


async def prepared(shape: Shape, step: Step) -> dict[str, Run]:
    """Every contender prepared for `shape`, having proven they all compute the same value."""
    runs = {name: prepare(shape, step) for name, prepare in CONTENDERS.items()}
    agreed(shape.name, {name: await run() for name, run in runs.items()})
    return runs
