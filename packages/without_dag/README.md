# without-dag

This package runs a directed acyclic graph (DAG) of async functions.
It runs each function as soon as its dependencies finish,
limits how many run at once, and combines the results into one output.
A graph with one input can be used as a `without-streams` `Processor`,
so each event on a stream drives one run of the graph.

`Graph` is a typed builder.
A step connected to the wrong type is a mypy error,
and the API can't express a cycle.
It compiles once into a `CompiledGraph`,
an async callable that you can reuse for every event:

```python
from without_dag import Graph


async def fetch(request: Request) -> Fetched: ...
async def parse(fetched: Fetched) -> Parsed: ...
async def render(fetched: Fetched, parsed: Parsed) -> Report: ...


graph, (request,) = Graph.of(Request)
fetched = graph.node("fetched", fetch, request)
parsed = graph.node("parsed", parse, fetched)
report = graph.node("report", render, fetched, parsed)
run = graph.build(output=report, limit=4)

result: Report = await run(some_request)
```

Each node runs once, and every node that depends on it receives the same result.

You choose each node's key, so it means the same thing after a crash.
`run.stream(...)` yields each `(key, result)` as it lands.
If you store those pairs and pass them back as `run(..., checkpoint=...)`,
the graph skips every step they name.
That lets one runner resume after an interruption.
Stopping two processes from running the same workflow at once
is the store's job, and
[`without-durability`](https://pypi.org/project/without-durability/)
provides stores that do it.

See the [`without-dag` guide](https://without.help/without-dag/)
for resuming, limiting how long a run holds the event loop,
and the untyped execution core.
The [API reference](https://without.help/without-dag/reference/)
has every signature.
