# without

`without` is a family of small Python packages for building asyncio programs
out of streams of events and the stateful processors that consume them.
This page describes the idea they share, and lists the packages.

## The bet

ASGI apps, Kafka consumers, asyncio protocols, and config reloaders
have similar shapes, and you can't plug one into another,
because none of them names the layer they share.
`without` names that layer as a narrow interface.
Pieces written independently then compose,
and your own code keeps the control flow, as it would with a library.

I/O is kept out of the logic rather than banned.
Sources produce events at the edge of the program,
long-lived state is read as its latest value,
and an effect completes inside the step that starts it.
You can test each part by passing it different arguments.

The [Philosophy](philosophy.md) page makes the case for the design:
thin layers that you can use, combine, and replace one at a time.

## The substrate

Three types in `without_streams.interfaces` carry the whole model:

- A `Stream[T]` is an asynchronous sequence of values.
  A socket, a file watcher, a clock, and an in-memory list are all streams.
- A `Processor[In, Out]` turns a stream of inputs into a stream of outputs.
  It is the only kind of node, and the only thing you write.
- A `Context[T]` is a stream viewed as its latest value.
  `current()` returns that value and never blocks,
  which is how you read long-lived state such as config or a connection pool.

## The packages

Each package has its own top-level import, and all of them share one version.

The model, and what it is built from:

- [`without-streams`](without-streams/index.md):
  the three types above, and the functions that connect them.
- [`without-async`](without-async/index.md):
  asyncio primitives such as scoped background tasks and bounded concurrency.

HTTP:

- [`without-http`](without-http/index.md):
  an ASGI server and an HTTP client,
  over the `h11`, `h2`, and `wsproto` protocol libraries.
- [`without-asgi`](without-asgi/index.md):
  adapters that turn an ASGI app's `receive` and `send`
  into typed event streams, and back.
- [`without-web`](without-web/index.md):
  an HTTP and WebSocket router with typed path parameters, mounting,
  middleware, exception handlers, and OpenAPI.

HTML and sites:

- [`without-html`](without-html/index.md):
  HTML as immutable Python values,
  with escaping and HTML's own constraints in the types.
- [`without-markdown`](without-markdown/index.md):
  Markdown into `without-html` trees,
  with one replaceable function per node type.
- [`without-site`](without-site/index.md):
  a static site as a mapping from URL paths to bytes,
  which your own script builds and this package checks, writes, and serves.

Workflows:

- [`without-dag`](without-dag/index.md):
  runs a graph of async steps with bounded concurrency.
- [`without-durability`](without-durability/index.md):
  workflows that survive a crash, by recording each step in a checkpoint.
  The checkpoint lives in [Redis](without-durability-redis/index.md),
  [Postgres](without-durability-postgres/index.md),
  or [SQLite](without-durability-sqlite/index.md).

Commands, processes, and logs:

- [`without-cli`](without-cli/index.md):
  command-line parsing, where one typed value is the parse, the help,
  and the read.
- [`without-watch`](without-watch/index.md):
  a stream of settled batches of file changes,
  and a command that reruns on each.
- [`without-subprocess`](without-subprocess/index.md):
  runs a command, stops its whole process tree, and restarts it on a trigger.
- [`without-logging`](without-logging/index.md):
  standard library log records as immutable values,
  filtered and enriched by processors.

The [package dependency graph](architecture/package-graph.md)
shows which packages depend on which.

## Installing

Install the packages you need.
Each one brings in the packages it depends on.

```bash
pip install without-streams   # the substrate interfaces
pip install without-web       # plus whichever plugins you need
```

## Development

```bash
uv sync
just test        # start the services in compose.yaml, then mypy + pytest
just docs        # serve this site with live reload
```

Some tests need a real Redis or Postgres.
`just test` starts both from `compose.yaml`
with [Docker](https://www.docker.com) or [Podman](https://podman.io),
whichever it finds, and stops them when it exits.
If you have neither installed, those tests are skipped.

The contributing pages cover
[how the repository is laid out](contributing/workspace-layout.md),
[how the packages are released](contributing/releasing.md),
and [how to run mutation tests](contributing/mutation-testing.md).
