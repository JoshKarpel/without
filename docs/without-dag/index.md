# without-dag

Suppose one step of a stream processor needs several async sub-steps:
fetch a page, parse it, look something up, and combine the results.
Some of those can run at the same time, and some depend on others.
This package runs them as a directed acyclic graph (DAG) of async functions.
It runs each function as soon as its dependencies finish,
limits how many run at once, and combines the results into one output.

A graph with one input can be used as a `without-streams` `Processor`,
so each event on a stream drives one run of the graph.
The fan-out happens inside the handling of one event.
Splitting a stream across several consumers is a different operation,
which this package doesn't do.

See the [`without_dag` API reference](../without-dag/reference.md)
for every signature.

The package has two parts, which meet at one type, `Node`:

- The execution core runs a set of `Node` values.
- `Graph` is a typed builder that produces them.

The core knows nothing about the builder,
so you could write a different one (a YAML loader, or a decorator
that inspects signatures) that produces the same `Node` values.

## The typed frontend

`Graph` checks the types of the values that pass between steps:

```python
from without_dag import Graph


async def fetch(request: Request) -> Fetched: ...
async def parse(fetched: Fetched) -> Parsed: ...
async def render(fetched: Fetched, parsed: Parsed) -> Report: ...


graph, (request,) = Graph.of(Request)
fetched = graph.node("fetched", fetch, request)
parsed = graph.node("parsed", parse, fetched)  # parse must take a Fetched
report = graph.node("report", render, fetched, parsed)  # render must take (Fetched, Parsed)
run = graph.build(output=report, limit=4)

result: Report = await run(some_request)
```

- `Graph.of` opens a graph over its input types.
  It returns the graph and a tuple with one `Handle` for each input.
- `node` names a step, and connects it to the handles it depends on.
  It returns a handle for the step's own result.
- `build` compiles the graph into a `CompiledGraph[*Ins, Out]`,
  which is an async callable.

If you pass `parse` a handle whose type doesn't match its parameter,
mypy reports an error.
You can depend only on a handle that already exists,
so this API can't express a cycle.

A graph can have several inputs.
`graph, (a, b) = Graph.of(A, B)` opens two,
and you call the compiled graph as `run(a_value, b_value)`.
mypy checks the number of arguments and their types.
`build` takes only the output handle,
because the graph's own type (`Graph[*Ins]`) already carries its inputs.

`build` does the work that doesn't depend on the input values once.
A graph that runs for every event doesn't repeat it.

### Naming a node

You choose each node's key.
The builder could generate unique keys,
but a name written in the source is the same after a crash.
That is what lets a stored result be matched to its node again.

A key must differ from every other key in the graph, including the inputs'.
Inputs are keyed by position (`input:0`, and so on).
You pass them on every call, so they never need to be recovered.

### Reading one result, or all of them

- `run(*inputs)` returns the value of `output`.
- `run.stream(*inputs)` yields each node's `(key, result)` as it completes.
  Compare a yielded key with a `Handle`'s `key` to find one node's result.

Both check the inputs against the graph's input types.

## The execution core

`Plan.of` compiles a set of `Node` values once, and `drive` and `evaluate` run it
with at most `limit` nodes in flight:

```python
class Plan:
    @classmethod
    def of(cls, nodes: Iterable[Node]) -> Plan: ...


async def drive(
    plan: Plan,
    inputs: Mapping[NodeKey, object],
    limit: int | None,
    *,
    pause_every: timedelta | None = None,
) -> AsyncGenerator[tuple[NodeKey, object]]: ...


async def evaluate(
    plan: Plan,
    target: NodeKey,
    inputs: Mapping[NodeKey, object],
    limit: int | None,
    *,
    pause_every: timedelta | None = None,
) -> object: ...
```

A `Node` has a `key`, an ordered tuple of `dependencies`, and an async `run`.
`run` takes the dependencies' results as a tuple and returns the node's result.

A `NodeKey` is a `str`.
Any hashable value could tell nodes apart in memory,
but a run's `(key, result)` pairs also have to be written to a store
and read back later, and every store can hold a string.
A builder that wants richer keys can encode them into one.

Results have the type `object` here,
because the executor can't know what each step returns.
`Graph` restores the precise types.

`Plan.of` counts each node's dependencies and finds its dependents.
It also checks for cycles with
[`graphlib.TopologicalSorter`](https://docs.python.org/3/library/graphlib.html),
and raises `graphlib.CycleError` if it finds one.
Each run counts down a copy of those numbers to see which nodes are ready.

### What a run guarantees

- **Each node runs once.**
  The executor passes its result to every dependent,
  so two nodes that share a dependency see the same value.
- **Every node runs.**
  The executor doesn't skip a node because the output doesn't depend on it.
  It skips only the nodes whose results you supply.
  By the time `evaluate` returns, every node's effects have happened.
- **A failure stops the run.**
  If a node raises, the executor cancels the nodes in flight,
  waits for them to finish, and raises the first node's exception.
  An error that a cancelled node raises while cleaning up is dropped,
  so it can't replace the original one.

### Reading results as they land

`drive` yields each `(key, result)` as soon as the node finishes.
Nodes finish in any order,
except that a node always comes after its dependencies.
Use it to react to results as they arrive, or to read several outputs.

`evaluate` consumes `drive` and returns the value of `target`.

`drive` is pull-driven: the graph advances only while you iterate.
If you want the graph to keep running while a slow consumer catches up,
wrap it with
[`spool`](../without-streams/index.md) from `without-streams`,
which reads ahead into a bounded queue on a background task.

### Supplying values up front

`inputs` maps keys to values that are already known.
The executor doesn't run or yield a node whose key is in it.
It doesn't distinguish a graph's input
from a node whose result an earlier run computed.
Resuming from a checkpoint is built on that rule alone.

### Holding the event loop

The executor starts each node eagerly:
the node runs to its first suspension point as soon as it is created.
A node that never suspends finishes immediately,
and the executor handles its result without a trip through the event loop.

The cost is that a series of nodes that never suspend
runs without giving the event loop a turn.
Other tasks wait.
A timeout or cancellation aimed at the caller takes effect
only when the run next waits for a node that did suspend.
Awaiting a coroutine that never suspends does the same.
It is the default because giving the loop a turn for every node
more than doubles the cost of a node that does nothing.

Set `pause_every` on `drive`, `evaluate`, or `Graph.build` to limit it:

- `timedelta(milliseconds=10)` lets the run hold the loop
  for about 10 ms plus the time of one node.
  The limit applies even across a wide fan-out of nodes that never suspend.
- `timedelta(0)` gives the loop at least one turn per node.
- `None`, the default, never pauses.

The time counts from the loop's last turn,
which is either a pause or a wait for a node that suspended.

If you install a task factory, it must accept `eager_start` as a keyword argument.
The executor passes it to `loop.create_task`,
and asyncio's `set_task_factory` asks factories to accept such arguments.

### How the executor waits

A node that suspends reports through a callback attached when it starts,
which puts it on an `asyncio.Queue`.
The alternative, `asyncio.wait(..., return_when=FIRST_COMPLETED)`,
attaches a callback to every node in flight each time one finishes,
which is quadratic in the width of the graph.

[`limit_concurrency`](../without-async/index.md) from `without-async`
bounds concurrency in the same way, but the executor can't use it.
The executor needs the key of each finished node to unlock its dependents,
and `limit_concurrency` doesn't report which item finished.

## Resuming from a checkpoint

If a process dies halfway through a graph,
you don't want to repeat the steps that finished.
A **checkpoint** is a mapping from node key to result.
`stream` yields the pairs that make one up,
and `run(...)` and `run.stream(...)` both accept one as `checkpoint=`.
A node named in the checkpoint doesn't run,
and its dependents receive the recorded result:

```python
checkpoint: dict[str, object] = {}
try:
    async for key, result in run.stream(request):
        await store.hset(f"workflow:{workflow_id}", key, encode(result))  # durable before the next step
        checkpoint[key] = result
except Exception:
    ...  # a later process reloads the hash and hands it back
report = await run(request, checkpoint=checkpoint)
```

Two properties make this loop safe to resume:

- **The write comes before the next step.**
  `stream` is pull-driven, so nothing that depends on a completed node starts
  until the loop asks for the next result.
- **A checkpoint never has a gap.**
  A node completes only after its dependencies,
  so a resumed run repeats exactly the nodes that hadn't finished.
  A checkpoint that covers the whole graph runs nothing.

A checkpoint doesn't contain the graph's inputs, so you pass them on every call.
Keep them wherever the request itself is stored, such as the queue message.

A resumed run holds only the values that the remaining nodes need.
The executor drops a result once its last dependent has read it,
and it counts a node in the checkpoint as having read its dependencies.

### Renaming a node

A checkpoint key that names no node raises a `KeyError`.
Such a key usually means that a different version of the graph
wrote the checkpoint.
Resuming from it would silently repeat work whose effects already happened.

Renaming a node is therefore a breaking change for workflows in flight.
Temporal has
[worker versioning](https://docs.temporal.io/production-deployment/worker-deployments/worker-versioning)
for the same problem.
Here you put a version in the workflow id or in the graph,
and decide how the old workflows finish.

### What this doesn't give you

The loop lets one runner resume after an interruption.
It doesn't stop two runners from working at once.
If two processes drive the same workflow id,
both see a step as unfinished, and both perform its effect.
Only the store sees every writer, so only the store can prevent that.
Temporal runs a server for this, and DBOS uses a SQL database.

[`without-durability`](../without-durability/index.md) provides both halves.
Its `run_durably` runs this loop against a store that you pass in,
and the store refuses a write from any runner that has lost its claim.

To undo a failed run, use another graph.
Read the failed run's checkpoint to see how far it got,
and run the graph that reverses those steps in the same way.

## Lifting into a Processor

A stream carries one value per event,
so only a graph with one input can become a `Processor`.
Such a graph is already an async `(In) -> Out` callable,
which is what `from_map` takes:

```python
from without_streams import collect, from_map, stream_from_iterable

processor = from_map(run)  # Processor[Request, Report]
reports = await collect(processor(stream_from_iterable([request_a, request_b])))
```

Each event runs the graph once and yields its output,
and the result works with `compose` and the other stream connectors.
If a step needs several values, put them in one dataclass or tuple
so that the graph keeps a single input.
