from __future__ import annotations

import asyncio
from collections import Counter
from collections import deque
from collections.abc import AsyncGenerator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from graphlib import TopologicalSorter

# A *name*, not an identity. Any hashable would do to key a run in memory, but a
# key that outlives the process is what lets a run's `(key, value)` completions be
# sunk to a store and handed back as a checkpoint, so the interface is narrowed to the
# one shape every store can hold. A frontend wanting richer keys encodes them.
type NodeKey = str


@dataclass(frozen=True, slots=True)
class Node:
    """
    One async step in a graph, named by `key` and wired by `dependencies`.

    The narrow interface a graph-defining frontend lowers onto: a `Node` is a
    value, not a place. `run` receives its dependencies' results as a tuple in
    `dependencies` order and returns this node's single result. Results cross
    this interface as `object` (the executor cannot know each step's type); a typed
    frontend restores precision above it, exactly as `without-web`'s `Extractor`
    values are collected with `object` values and re-typed by `into`.
    """

    key: NodeKey
    dependencies: tuple[NodeKey, ...]
    run: Callable[[tuple[object, ...]], Awaitable[object]]


@dataclass(frozen=True, slots=True)
class Plan:
    """
    A node set compiled into its input-independent scheduling structure.

    Everything a run needs that does *not* depend on the input values: the nodes
    by key; for every key (a node, or a source only ever depended on), how many
    dependency edges it waits on and which keys wait on it, so a run unlocks a key
    by counting down rather than re-deriving the order; and the number of
    consumers per key (so a result can be freed once its last dependent has read
    it). Computed once and reused across runs as a value, so a fixed graph driven
    per event never rebuilds any of it, and never re-checks it for cycles.
    """

    by_key: Mapping[NodeKey, Node]
    waiting_on: Mapping[NodeKey, int]
    successors: Mapping[NodeKey, tuple[NodeKey, ...]]
    consumers: Mapping[NodeKey, int]

    @classmethod
    def of(cls, nodes: Iterable[Node]) -> Plan:
        """
        Compile a node set into a reusable `Plan`, proving it acyclic.

        A cycle raises `graphlib.CycleError` here, once, rather than on every run.
        """
        by_key = {node.key: node for node in nodes}
        TopologicalSorter({key: node.dependencies for key, node in by_key.items()}).prepare()
        # Built in `graphlib`'s order (each node, then its dependencies, by first
        # appearance), so keys become ready in the order a `TopologicalSorter` over the
        # same nodes would hand them out. A dependency listed twice is two edges.
        waiting_on: dict[NodeKey, int] = {}
        successors: dict[NodeKey, list[NodeKey]] = {}
        for key, node in by_key.items():
            waiting_on[key] = len(node.dependencies)
            successors.setdefault(key, [])
            for dependency in node.dependencies:
                waiting_on.setdefault(dependency, 0)
                successors.setdefault(dependency, []).append(key)
        consumers: Counter[NodeKey] = Counter()
        for node in by_key.values():
            consumers.update(node.dependencies)
        return cls(
            by_key=by_key,
            waiting_on=waiting_on,
            successors={key: tuple(waiting) for key, waiting in successors.items()},
            consumers=consumers,
        )


async def drive(
    plan: Plan,
    inputs: Mapping[NodeKey, object],
    limit: int | None,
    *,
    pause_every: timedelta | None = None,
) -> AsyncGenerator[tuple[NodeKey, object]]:
    """
    Run a compiled `Plan`, yielding each `(key, result)` the instant it completes.

    The streaming core, and the *events* half of the model. Yields completions in
    whatever order nodes finish; the only ordering guarantee is the causal one, a
    node after the dependencies it consumed. `limit` caps how many nodes run
    concurrently (`None` is unbounded).

    `inputs` pre-supplies values by key: a key found there is marked done without
    running and is never yielded, and its value is fed to its dependents as if it
    had just been computed. A source key the graph is opened over and a node whose
    result was captured by an earlier run are the same thing to the scheduler,
    which is what makes a run resumable from a checkpoint of the `(key, value)`
    pairs a previous one yielded. Only a node's own key is consulted, so a node
    absent from `inputs` runs even when a dependent of it is already supplied; a
    checkpoint captured from a run is closed under ancestry anyway, since a node
    completes only after its dependencies did.

    Each node starts eagerly: its task runs to its first suspension inside the
    spawn, so a node that never suspends (a pure step, a cache hit) is finished
    before the next is spawned and is handled inline, costing no event loop
    iteration. A node that does suspend reports through a done-callback attached
    once at spawn, onto an `asyncio.Queue` the scheduler drains, rather than
    `asyncio.wait(..., FIRST_COMPLETED)` re-registering a callback on every
    in-flight future each step (O(W) callback churn per completion for a graph W
    nodes wide). It reuses `without.limit_concurrency`'s bounded-concurrency shape
    but not its call, since the scheduler needs the completed task's `NodeKey` to
    unlock successors, which that lazy source hides. Unlocking counts down a copy
    of the plan's per-key wait counts, so a run neither rebuilds the order nor
    re-checks for cycles, which `Plan.of` did once. Each node runs once; a result
    is dropped as soon as its last dependent has captured it. A node that raises
    fails the whole run, cancelling in-flight siblings, which is also how closing
    the iterator early tears the run down.

    Handling a node inline means a stretch of nodes that never suspend runs without
    giving the event loop a turn: other tasks wait, and a timeout or cancellation
    aimed at the caller lands only once the run next awaits a node that did
    suspend. That is the same as awaiting a coroutine that never suspends, and it
    is the default because a turn per node more than doubles a no-op node's cost.
    `pause_every` bounds it: the run gives the loop a turn
    (`await asyncio.sleep(0)`) before handling a completion,
    or before starting another node in a fill that already started one,
    once that long has passed since the run last gave the loop a turn
    (by pausing or by waiting for a node that suspended).
    So the run holds the loop for at most about `pause_every` plus one node,
    even across a fan-out, and `timedelta(0)` gives at least one turn per node.
    `None`, the default, never gives one.
    """
    if limit is not None and limit < 1:
        raise ValueError(f"limit must be at least 1 or None, but got {limit}")
    if pause_every is not None and pause_every < timedelta(0):
        raise ValueError(f"pause_every must not be negative, but got {pause_every}")

    waiting = dict(plan.waiting_on)
    consumers: Counter[NodeKey] = Counter(plan.consumers)
    results: dict[NodeKey, object] = dict(inputs)
    running: dict[asyncio.Future[object], NodeKey] = {}
    completed: asyncio.Queue[asyncio.Future[object]] = asyncio.Queue()
    # Nodes that finished inside their own spawn, handled before awaiting the queue.
    settled: deque[asyncio.Future[object]] = deque()
    loop = asyncio.get_running_loop()
    ready: deque[NodeKey] = deque(key for key, count in waiting.items() if not count)
    interval = pause_every.total_seconds() if pause_every is not None else None
    paused_at = loop.time()

    def unlock(key: NodeKey) -> None:
        """Count `key` off each key waiting on it, queueing those it was the last wait for."""
        for successor in plan.successors[key]:
            waiting[successor] -= 1
            if not waiting[successor]:
                ready.append(successor)

    def release_dependencies(key: NodeKey) -> None:
        """Drop the result of every dependency `key` was the last consumer of."""
        # A supplied *input* names no node, so it has no dependencies to release; the
        # lookup rather than an index is what lets both branches call this.
        consumed = plan.by_key.get(key)
        if consumed is None:
            return
        for dependency in consumed.dependencies:
            consumers[dependency] -= 1
            if consumers[dependency] == 0:
                del results[dependency]

    try:
        while True:
            # Whether this fill has started a node yet. A fill can start a whole fan-out,
            # each node running to its first suspension, so `pause_every` is checked
            # before every node after the first too, or one fill could hold the loop for
            # the whole fan-out. The first needs no check: one just ran before handling
            # the completion that unlocked it.
            spawned = False
            while ready and (limit is None or len(running) < limit):
                key = ready.popleft()
                if key in results:
                    # A supplied node still *consumes* its dependencies, in the only
                    # sense that matters here: it is the last thing that will ever want
                    # them. Dropping their counts keeps a resumed run's memory bounded by
                    # what is left to do, rather than pinning every ancestor of a
                    # checkpointed node for the whole run because nothing claimed to have
                    # read it.
                    release_dependencies(key)
                    unlock(key)
                    continue
                if key not in plan.by_key:
                    raise KeyError(f"{key!r} is neither a supplied input nor a defined node")
                if spawned and interval is not None and loop.time() - paused_at >= interval:
                    await asyncio.sleep(0)
                    paused_at = loop.time()
                node = plan.by_key[key]
                args = tuple(results[dependency] for dependency in node.dependencies)
                release_dependencies(key)
                future = loop.create_task(_awaited(node.run(args)), eager_start=True)
                spawned = True
                running[future] = key
                if future.done():
                    settled.append(future)
                else:
                    future.add_done_callback(completed.put_nowait)
            if not running:
                # Nothing is in flight, so no completion is coming and awaiting one would
                # hang the run forever. Nothing is left to do either: an empty pool means
                # the loop above drained `ready` (a free slot always takes the next key),
                # and every key it drained was either marked done or spawned, so no key is
                # still waiting on one that could finish. That holds at the end of every
                # run, and early in one whose checkpoint covers a graph's last nodes.
                return
            if not settled and completed.empty():
                # Nothing has finished yet, so this wait suspends the run, and that is
                # the loop's turn: `pause_every` counts from here.
                done = await completed.get()
                paused_at = loop.time()
            else:
                if interval is not None and loop.time() - paused_at >= interval:
                    await asyncio.sleep(0)
                    paused_at = loop.time()
                done = settled.popleft() if settled else completed.get_nowait()
            key = running.pop(done)
            value = done.result()
            results[key] = value
            unlock(key)
            yield key, value
    finally:
        # Tearing the run down must not change what it is reporting, and this is the only
        # place that can guarantee it. A node in `running` may have *already failed* (a
        # sibling that raised while the consumer was away between two yields) or may fail
        # *as it is cancelled* (a node whose own cleanup raises), and either one re-raises
        # from this `finally` and replaces whatever brought the run down: a caller that
        # closed this generator on a lost claim is handed a node's error instead, and the
        # nodes behind it are never awaited at all, so their effects run on past the call
        # that told the caller to stop.
        #
        # So this waits rather than awaits. `asyncio.wait` reports that the tasks are
        # finished without raising what they finished with, which leaves the exception the
        # caller came here with intact, and leaves *this* task's own cancellation the only
        # thing that can interrupt the teardown.
        for unfinished in running:
            unfinished.cancel()
        if running:
            await asyncio.wait(running)
        for finished in running:
            if not finished.cancelled():
                # Retrieved and dropped: there is nobody left to report a node's failure
                # to, and an unretrieved one is logged by the loop at some later moment as
                # an error nothing can act on.
                finished.exception()


async def _awaited(awaitable: Awaitable[object]) -> object:
    """
    Wrap a node's awaitable in a coroutine, the only thing `create_task` takes.

    `Node.run` promises only an `Awaitable`,
    which may be a future or any object with `__await__`.
    """
    return await awaitable


async def evaluate(
    plan: Plan,
    target: NodeKey,
    inputs: Mapping[NodeKey, object],
    limit: int | None,
    *,
    pause_every: timedelta | None = None,
) -> object:
    """
    Run every node in `plan` and return `target`'s value: the *behavior* read.

    A consumer of `drive` that runs the whole graph and keeps the one value the
    caller wants, dropping the rest. `target` is a node whose completion supplies
    the value, or a supplied input returned directly (an identity plan). There is
    deliberately no early return on `target`: the graph is run to completion, so
    the result reflects the whole graph and every node's effects have happened.

    A `target` that is neither a defined node nor a supplied input raises
    `KeyError`, matching `drive`, rather than silently reading back as `None`.
    `pause_every` is `drive`'s.
    """
    if target not in plan.by_key and target not in inputs:
        raise KeyError(f"{target!r} is neither a supplied input nor a defined node")
    # `target` is either a node, whose completion `drive` yields (and overwrites
    # this), or a supplied input, which `drive` never yields: default to its value
    # so an identity graph (the output is an input) returns it.
    result: object = inputs.get(target)
    async for key, value in drive(plan, inputs, limit, pause_every=pause_every):
        if key == target:
            result = value
    return result
