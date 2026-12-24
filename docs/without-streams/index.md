# without-streams

The interfaces that the rest of the family composes through,
and the functions that connect them.
The [Philosophy](../philosophy.md) explains why the model has this shape,
and the [`without_streams` API reference](reference.md) lists every symbol.

The asyncio primitives it uses, such as `background_task`,
are in [`without-async`](../without-async/index.md).
You can use that package without this one.

## The substrate (`without_streams.interfaces`)

Three types carry the whole model:

- A `Stream[T]` is an asynchronous sequence of values.
  A socket, a file watcher, and an in-memory list are all streams.
  Whoever does the I/O, the consumer sees the same type.
- A `Processor[In, Out]` turns a stream of inputs into a stream of outputs.
  It is the only kind of node, and the only thing you write.
  One processor's output is another's input.
- A `Context[T]` is a stream viewed as its latest value.
  `current()` returns that value and never blocks,
  which is how you read long-lived state such as config or a connection pool.

### Building a processor

You build a processor from a function that handles one event, called a `step`.
Four builders cover the combinations of two questions:
does the step carry state, and does it emit as it goes?

| | emits one output per event | collapses to a final value |
|---|---|---|
| **stateless** | `from_map(step)` | `from_sink(step)` (effects only) |
| **stateful** | `from_scan(initial, step)` (a _scan_) | `from_fold(initial, step)` (a reduce) |

A scan emits at every step.
A fold returns only the final accumulated value, when the stream ends.

The `step` is always `async`, so it MAY `await` I/O,
reading its dependencies from injected `Context` values.
The effect MUST complete within the call.
A step can't hand back a half-open resource.

### Keeping a subset of a stream

Two more builders drop events without changing the rest:

- `from_selector(keep)` re-emits the events that match,
  as Python's built-in `filter` does.
- `from_filter(reject)` drops the events that match.

Their predicate is `async`, like every other step.
A predicate that has to `await` I/O works with no extra machinery,
and a pure one never awaits.

No builder emits _several_ outputs per event.
To send each event to several sinks,
use [`tee`](#connecting-processors).
Connectors that broadcast to processors or merge streams don't exist yet,
and are tracked in
[issue #13](https://github.com/JoshKarpel/without/issues/13).

## Wiring (`without_streams.wiring`)

### Connecting processors

- **`compose`** chains one processor into the next.
  It is pure composition, and needs nothing running.
  If its second argument is a `Sink`, the result is a `Sink` too.
  That is how you put a filter or an enrichment
  in front of a terminal consumer.
- **`tee`** splits a stream across several sinks:
  `tee(*sinks, buffer=...)` returns one `Sink`.
  Anything composed ahead of it runs once,
  and every branch sees every event.
- **`stack`** composes middleware into one function.
  A middleware is any `(handler, *context) -> handler`,
  so `stack` serves both server handlers and HTTP clients.

`buffer` bounds how far each branch of a `tee` may run ahead.
It has no default, because the right depth depends on the source.
If the buffer is smaller than the bursts the source delivers
between yields to the event loop,
throughput is capped by how often the program yields.
Size it to the largest burst.

### Reading the latest value

`sample` exposes a stream's latest value as a `Context`.
A background task keeps the value current for the life of the `with` block.
It drops intermediate values, and applies no backpressure to the source.

### Getting values into and out of a stream

- **`stream_from_iterable`** turns values you already have into a `Stream`.
- **`collect`** drains a stream into a list.
- **`stream_from_queue`** turns a queue into a `Stream`,
  for a source that pushes, such as an accept loop or a callback-based client.
- **`spool`** drives a source ahead of its consumer.
  A background task pumps the source into a bounded queue.
- **`ticks`** is the clock as a source.
  It emits a moment now, and another every interval after.
  _When_ periodic work happens is then a stream the caller supplies,
  and not a loop inside the work.

If your consumer can stop before its stream ends,
call **`close_stream`** on the stream.
A source may be a generator whose `finally` releases a file, a task,
or a connection.
Without the call, that cleanup waits for garbage collection,
so the source outlives its consumer by an unpredictable amount.
A `Stream` promises only `__aiter__`, so not every source can be closed.
`close_stream` checks, and does nothing to a source that isn't a generator.

### Crossing the sync boundary

Some code that has to feed or consume a stream blocks.
Two functions move it to a thread of its own:
one for sources, and one for sinks.

**`stream_from_blocking`** is for a source that blocks between items:
a pipe, `sys.stdin`, or a driver with no async client.
`stream_from_iterable` would pull each value on the event loop's thread,
and every other task would wait.
`stream_from_blocking` runs the whole iteration on one worker thread,
and passes values across a bounded queue.
The producer runs at most `ahead` items in front of the consumer
before backpressure reaches it.
Because the thread runs the whole loop, it fetches the next value
while the consumer is still working on the last.
The cost is that it holds a thread for the source's lifetime.

**`offload`** is for a consumer that blocks, such as a file writer.
It yields a `Sink`.
Your `work` function drains that sink's items on its own thread,
in bursts of whatever is queued at that instant.
`work` stays ordinary synchronous Python.
It also avoids the thread hop per item
that an async file library pays when it sends each operation to a thread.

The two treat a slow partner differently:

- `stream_from_blocking` has a bounded queue, because its source is pulled.
  When the queue is full, the producer waits.
- `offload` has an unbounded queue, because its sink is pushed to.
  A bound would need a policy for when the worker falls behind,
  either blocking the async side or dropping items, and `offload` has neither.
  Memory therefore grows if the worker can't keep up.

A blocked thread can't be cancelled.
If you abandon a `stream_from_blocking` stream,
its thread lives until the source produces one more item or ends.
The worker is a daemon thread, so it doesn't keep the process from exiting.

### Batching in time

`debounce` turns a stream into a stream of bursts.
A file watcher uses it to turn the hundreds of events from a `git checkout`
into one pass.
A burst ends at whichever of these comes first:

- The source has been quiet for `quiet`.
- `max_wait` has passed since the burst began.
  Without this bound, a trickle faster than `quiet` would never end a burst.
- The burst holds `max_items`.
  Without this bound, only time would limit a burst's memory.

All three are required.

`debounce` keeps every item of a burst.
[Lodash's](https://lodash.com/docs/4.17.15#debounce)
and [RxJS's](https://rxjs.dev/api/operators/debounceTime) keep only the last.
Each burst is a list unless you choose another collection.
For items that repeat and whose order means nothing,
pass `into=set, add=set.add`.
You own each collection once it is yielded.

Three properties matter if you write the source:

- `debounce` never cancels a pull because a burst timed out.
  Cancelling a pending `anext` closes an async generator,
  so it keeps that pull in flight for the next burst.
- Every pull runs in one task.
  A source that holds an `asyncio.timeout` or a `TaskGroup` open
  across its yields works as it would under a plain `async for`.
- Closing the bursts closes the source, in that same task.
  The consumer closes the bursts and has nothing else to close.

A separate pure function, `deadline`, computes when a burst ends,
so you can test that logic without a clock.
