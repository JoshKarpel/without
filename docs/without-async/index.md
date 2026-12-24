# without-async

The asyncio primitives the rest of the family is built from:
scoped background tasks, bounded concurrency, an optional timeout,
and durations that are exact in whole seconds or milliseconds.
The [`without_async` API reference](reference.md) lists every symbol.

## What is in here, and how you can tell

Every signature in this package mentions standard library types and nothing else.
That is the membership rule, and it is why the package exists.
If you want a scoped background task,
you can take it without also taking `without-streams`.
`without-durability-sqlite` does this:
it sets a `busy_timeout` with `Milliseconds`, and never touches a `Stream`.

A reviewer can apply the rule by reading one line,
which keeps the package from collecting whatever has no other home.
A package called "utilities" gives a reviewer no way to argue a symbol out.

`without-async` imports no other `without` package,
so it sits at the bottom of the [dependency graph](../architecture/package-graph.md).
It has no third-party dependencies either, and that isn't a promise.
If an async helper came to need a fundamental one,
we would take it on [the same terms as anywhere else](../philosophy.md#a-dependency-is-a-choice-so-take-only-the-ones-that-arent).

The name covers everything here except `Seconds` and `Milliseconds`,
which are not asyncio.
They are here because every duration they carry is one that something waits out:
a reconnect delay, a keepalive probe, or a lock acquisition.
`timeout` and `sleep_forever` are about waiting too.
That is a reason and not an exact fit.
An exact fit would have cost a third package of about ninety lines.

## Tasks (`without_async.tasks`)

- **`background_task`** runs a coroutine as a task for the length of a `with` block.
  It cancels the task on exit and then awaits it, so the task can't leak.
- **`timeout`** bounds a block by a `timedelta`, or leaves it unbounded for `None`.
  It wraps `asyncio.timeout`, which takes a float.
- **`limit_concurrency`** runs awaitables with at most `limit` in flight,
  and yields each one as it finishes.
  It takes the next awaitable from the source only while it is below the limit,
  so a lazy source never runs ahead.
  An accept loop driven this way never accepts a connection it can't serve.
- **`settled`** awaits a future whose work has already happened,
  such as a store write that records an effect.
  Cancelling the caller there wouldn't undo the work, and would lose the record of it.
  So `settled` shields the future.
  If the caller is cancelled, it waits for the future to finish
  before the cancellation propagates.
- **`cancel_futures`** cancels a set of futures and then awaits them all,
  so they tear down concurrently.
  If the caller is cancelled meanwhile, the cancellation propagates
  once every future has been awaited,
  so put cleanup that has to follow the call in a `finally`.
- **`as_async_iterator`** turns a sync or async iterable into one async iterator.
- **`sleep_forever`** suspends the current task until something cancels it.

[`sample`](../without-streams/index.md#wiring-without_streamswiring)
in `without-streams` keeps its held value current inside a `background_task`.

## Durations that cross an integer boundary (`without_async.durations`)

A `timedelta` is the right type for a duration everywhere in this project,
because it names its unit.
What it can't tell you is whether the duration survives being written down.
Several protocols and libraries carry a whole number:

- A TCP keepalive option carries whole seconds.
- An SSE `retry:` line carries whole milliseconds.
- SQLite's `busy_timeout` carries whole milliseconds.

Converting a finer `timedelta` to one of these truncates it, and nothing says so.
Half a millisecond of `retry:` becomes `retry: 0`,
which tells the client to reconnect immediately.

A parameter of that kind takes a `Seconds` or a `Milliseconds` instead:

```python
tcp_keepalive(idle=Seconds(60), interval=Seconds(10))
yield Retry(Milliseconds(30_000))
```

Each is a count, so neither can hold anything finer than its unit.
`duration` gives you a `timedelta` back, for arithmetic
or for anything that takes a plain duration.
`of` converts the other way, and is the only place that checks for a remainder:

```python
Seconds.of(settings.keepalive_idle)  # raises on a duration finer than a second
```

Code that receives a `Seconds` has nothing left to check.

## Testing (`without_async.testing`)

A test sometimes has to wait on code that gives it no signal.
Two helpers each take exactly one turn of the event loop:

- **`yield_once`** gives a task you just scheduled one turn.
  The task runs to its first suspension point,
  so asserting that it is still pending means something.
- **`resolved_next_turn`** returns a value one turn later.
  A step under test then suspends and resumes, as it would around real I/O.

Use them only when you can't instrument the code you are waiting on.
Where a real signal exists, wait on that:
an `asyncio.Event` that a worker sets, `Sample.updated()`,
or a stream driven to completion.
Yielding once and hoping is a race, however many times you repeat it.

## What is deliberately absent

There is no task group, nursery, supervisor, retry helper, or rate limiter.
Each is a policy that the code above should own,
and every other package would inherit it from here.
The package holds what the workspace's own code needed, and grows on the same evidence.
