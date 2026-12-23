# without-logging

`without-logging` turns logger calls into a stream of records,
which you filter, enrich, and render with ordinary processors
and drain into a sink you own.
This guide explains how the pipeline fits together,
why each piece is shaped the way it is, and what the package leaves to you.
The [`without_logging` API reference](../without-logging/reference.md)
lists every name it exports.

## The pipeline at a glance

Every setup runs the same steps from a logger call to a sink,
and a queue splits those steps into two phases:

- The **emit phase** runs synchronously, on the task that made the logger call.
  It parses the stdlib `LogRecord` into a `Record`
  and adds the context bound at the call site.
- The **sink phase** runs in a task of its own.
  It drains the queue as a `Stream`, runs the composed processors
  (filter, enrich, render), and feeds the terminal sink.

When the sink falls behind, the queue is where records wait,
and where they are dropped once it is full.

```mermaid
flowchart TD
    logger(["logger call"])
    subgraph emit["emit phase · caller's task · sync"]
        parse["parse · bind"]
    end
    queue[["queue"]]
    subgraph sinkp["sink phase · sink task · async"]
        proc["processors<br/>filter · enrich · render"]
        term(["sink"])
    end
    logger --> parse --> queue --> proc --> term
```

[Fan-out](#fan-out-to-several-sinks) splits the sink phase across several sinks.

## The bet: a log record is a value

Stdlib `logging` and `structlog` are both configured through mutable,
global state with a vocabulary of its own.
Stdlib `logging` adds two more problems.
A `LogRecord` is a mutable object that filters and formatters rewrite in place,
so what a handler sees depends on which handlers ran before it.
And a handler bundles unrelated decisions (when to flush, how to rotate,
how to encode) into one object that you configure rather than compose.

`without-logging` separates those decisions with three choices:

- **A record is an immutable value.**
  A `Record` always means the same thing,
  so one stage can filter, enrich, or write it without affecting another stage.
  Enrichment returns a new record (`with_fields`).
- **Middleware is composed processors.**
  Level filtering, field enrichment,
  and sampling are each a `Processor[Record, Record]`, chained with `compose`.
  They take the place of stdlib's `Filter`, `Formatter`, and `Handler` classes.
- **A sink is a function that consumes the stream.**
  `from_sink` builds one from a step that handles a single item.
  Batching and encoding are separate processors in front of it,
  so you compose the combination you want
  instead of choosing from a menu of handlers.

## The ingestion edge cannot be pure, so name it and contain it

A `log.info(...)` call can happen anywhere,
often deep inside code that is otherwise pure.
It has to reach the pipeline without a logger argument threaded
through every call in between, so it goes through global state,
which the rest of `without` avoids.

`capture` confines that global state to one place.
A logger is a push source, and `stream_from_queue` (from `without-streams`)
adapts a push source into a stream that a consumer pulls from.
Inside its block, `capture` attaches a `CaptureHandler` to a logger.
The handler parses each `LogRecord` into a `Record`
and offers it to an `asyncio.Queue`,
and everything after the queue is composed processors:

```python
async with capture(pipeline, level=Level.INFO):
    ...  # any code in here that logs is captured
```

A log call MAY come from a thread other than the event loop's.
The handler then hands the parsed record to the loop
with `call_soon_threadsafe`.

When the block exits, `capture` detaches the handler,
lets records already handed to the loop reach the queue,
shuts the queue down so that the stream ends, and waits for the sink to finish.

## Third-party capture: stdlib as a one-way source

Libraries log through `logging.getLogger(__name__)`,
so an application that wants their records has to read them
from stdlib `logging`.
Configurations that combine stdlib `logging` with `structlog` are often
confusing because control passes back and forth between the two.

`capture` keeps the flow one-way.
It installs one handler, on the root logger unless you pass `logger=`,
and nothing in the pipeline calls back into stdlib `logging`.

Stdlib applies a level check at the logger as well as at the handler.
The root logger's default level is `WARNING`,
so a handler set to `INFO` would never see an `INFO` record.
`capture` therefore sets the target logger's level to `level`
for the duration of the block, and restores the previous level on exit.

## Parse, don't validate: `LogRecord` to `Record`

`parse_record` is a pure function from a `LogRecord` to a `Record`,
so you can test the whole translation without any logging machinery.
It sets each field as follows:

- `message` is the final text, with the `%`-style arguments filled in.
- `exception` is a `TracebackException`,
  or `None` when the call carried no exception.
- `fields` is every attribute outside the set stdlib defines (`RESERVED`).
  Those are the attributes `extra=` added, and they are exposed read-only.
- `level` is a plain `int`.
  The `Level` enum is for writing readable predicates
  (`at_least(Level.WARNING)`).
  A library that logs at a non-standard level keeps its number,
  because rejecting it would drop a record over a choice
  the application doesn't control.
- `timestamp` is the record's creation time, in UTC.

### Why the exception is kept as structure

A live traceback pins its frames and their locals in memory,
and it isn't safe to hand to another thread.
Stdlib's own `QueueHandler` formats it to a string for that reason.
`parse_record` converts it during the emit phase, while it is still live,
into a value that references no live frames.

A message has one sensible rendering, but a traceback has many:
with or without locals, with or without the exceptions it was raised from,
as text or as JSON.
So the record holds the traceback's structure, and you choose the format later.
`"".join(record.exception.format())` gives the stdlib text,
and `record.exception.stack` holds the frames.

### What `parse_record` deliberately drops, and how to keep it

A `LogRecord` also carries its source location
(`pathname`, `lineno`, and `funcName`)
and where it ran (`thread`, `process`, and `taskName`).
`parse_record` leaves these out.
Stdlib fills them in for a formatter's `%(pathname)s`-style placeholders,
rather than taking them from the caller.
The module flags `logThreads`, `logProcesses`, and `logAsyncioTasks` can turn
some of them off, and an application can replace the record factory,
so any of them may be `None` or absent.
As typed `Record` fields, each would have to model "maybe missing".

If you want them, pass `capture` a `parse=` function that copies them
into `fields`:

```python
import logging

from without_logging import capture, merge_context, parse_record


def parse_with_source(log_record: logging.LogRecord):
    return merge_context(
        parse_record(log_record).with_fields(
            file=log_record.filename,
            line=log_record.lineno,
            func=log_record.funcName,
            task=log_record.taskName,
        )
    )


async with capture(pipeline, parse=parse_with_source):
    ...  # every record now carries file/line/func/task in its fields
```

`merge_context` adds
the [bound context](#call-site-context-bind-at-the-edge-not-downstream).
`capture`'s default parser applies it after `parse_record`,
so a custom parser that should keep bound context applies it too.
Leave it out to ignore bound context.

### Call-site context: bind at the edge, not downstream

In a server handling many requests at once,
you usually want each record to carry the id of the request that logged it.
`bind` adds fields to every record logged inside its block:

```python
from without_logging import bind, capture


async def handle(scope):
    with bind(request_id=scope["request_id"]):  # scoped to this block, on this task
        log.info("handling")  # emit runs here; the bind is read here
        ...  # every log call inside carries request_id


async with capture(pipeline):  # default parser merges the bind, so it just works
    ...
```

The fields apply inside the block, on that task, and are gone after it.
Nested binds accumulate, and each is undone as its block exits.
A field passed through `extra=` wins over a bound field of the same name,
so `bind` supplies defaults.

`bind` writes a [`ContextVar`](https://docs.python.org/3/library/contextvars.html),
which is local to the current task.
`merge_context`, a function from `Record` to `Record`,
copies its value onto each record.
That has to happen in the emit phase, on the task that made the call.
A processor runs in the sink task, where the same `ContextVar` reads
as its empty default.
It can't recover the value with `current()` either:
a `Context` holds one value shared by the whole pipeline,
and a concurrent server has no single current request.

Once the fields are on the record they travel with it through the queue,
so two requests interleaving on different tasks each keep their own.

`structlog` also offers a logger object that carries context
(`log.bind(...)` returns a new logger).
`without-logging` has no equivalent: a bind lasts as long as its `with` block,
not as long as a logger.

### Where to put a piece of enrichment

`capture` takes one argument for each phase,
and what the enrichment needs to read decides which one it belongs in:

|  | Emit phase | Sink phase |
| --- | --- | --- |
| when | before the queue | after the queue |
| runs | synchronously, in the handler's `emit`, on the caller's task | asynchronously, in the sink task |
| enrichment | a `Record -> Record` function, called on the parser's result | a `Processor`, chained with `compose` |
| can | read call-site context (`ContextVar`s) | `await` I/O, and read shared state with `current()` |
| `capture` argument | `parse=` | `sink` |

The emit phase is synchronous because stdlib calls `emit` synchronously.

## Filter and enrich with ordinary processors

A `Processor` is any function from a `Stream` to a `Stream`,
so it may yield any number of outputs for each input.
A filter yields one or none, and needs nothing specific to logs.
`without-streams` therefore provides the
[filters](../without-streams/reference.md):
`from_selector(keep)` keeps the items that match a predicate,
and `from_filter(reject)` drops them.
`without-logging` adds the predicate that is about logs:

```python
from without_streams import compose, from_selector, from_sink
from without_logging import Level, at_least

pipeline = compose(from_selector(at_least(Level.WARNING)), from_sink(write))
```

`at_least(level)` is `async` because `from_selector` awaits its predicate,
although this one only compares two integers.

Enrichment yields one output per input, so `add_fields` is a `from_map`.
To enrich from state the whole pipeline shares
(the current config revision, a sampling rate),
write a `from_map` step that reads a `Context` with `current()`.
Fields that belong to one call site
[need `bind`](#call-site-context-bind-at-the-edge-not-downstream) instead.

## Overflow is a boundary decision the app owns

If a sink is slow, logging shouldn't stall the application,
and it shouldn't lose records without saying so.
The queue holds up to `capacity` records (1024 unless you set it).
When a burst fills it, `capture` drops the records that don't fit
and counts them in `handler.dropped`:

```python
async with capture(pipeline) as handler:
    ...
if handler.dropped:
    ...  # surface it; a silent drop reads as "we logged everything"
```

Raise `capacity` to absorb larger bursts.
With `capacity=None` the queue is unbounded and a burst never overflows it,
but its memory grows for as long as the sink is behind.

## Writing to a file, off the event loop

Writing to a file blocks the event loop.
Async file libraries such as `aiofiles` avoid that by sending each operation
to a worker thread, so a busy log pays for a round trip on every write.
`offload` uses one thread for the whole block instead,
and the event loop only appends to its queue.

`offload(work)` is a context manager that yields a `Sink`.
`work` is ordinary synchronous Python that consumes the items on that thread.
It comes from [`without-streams`](../without-streams/index.md),
since nothing in it is specific to logs.

Each time `work` asks for more, it gets a burst: everything queued at that moment.
The writers here flush after each burst, which is when they have caught up.
Under load the bursts are large and the flushes few,
and when the application is idle each line is flushed at once,
so there is no flush frequency to configure.

`without-logging` ships two writers, named for where they write:

- `to_rotating_file` opens, rotates, and closes files it owns.
  You MUST choose how it rotates, with at least one of `max_bytes`, `max_age`,
  or `schedule`, and it raises `ValueError` without one.
  There is no writer for a single file that grows forever.
- `to_stream` writes to a text stream you own, such as `sys.stderr`,
  and never closes it.

Both take strings and add the newline after each,
so put a processor that renders a `Record` to `str` in front of them:

```python
from datetime import timedelta

from without_streams import compose, from_map, from_selector
from without_streams import offload
from without_logging import Level, at_least, capture, to_rotating_file


async def render(record):
    line = f"{record.timestamp:%H:%M:%S} {record.level_name} {record.message}"
    if record.exception is not None:  # format the captured traceback here
        line += "\n" + "".join(record.exception.format()).rstrip("\n")
    return line


writer = to_rotating_file(
    lambda i, when: directory / f"app.{i}.log",  # (index, open time) -> path; 0 is the current file
    max_bytes=64 * 1024 * 1024,  # rotate at 64 MiB, and/or ...
    max_age=timedelta(hours=1),  # ... rotate hourly, whichever comes first
)
async with (
    offload(writer) as sink,
    capture(compose(from_selector(at_least(Level.WARNING)), compose(from_map(render), sink))),
):
    ...  # WARNING+ records are rendered and written on the worker thread
```

Composing a processor with a sink gives a sink,
so the filter, the renderer, and `sink` become the one sink that `capture` runs.

Two things follow from using a thread:

- **`offload` goes outside `capture`.**
  The thread then outlives the records still draining when `capture` exits.
  As `offload` exits, the thread writes what remains, flushes,
  and closes the file before the block returns.
- **The queue to the thread is unbounded.**
  It never blocks the event loop or drops a line,
  so its memory grows if the disk stalls.
  `capture`'s `capacity` does not limit it.

### Rotation lives in the worker

Rotation could be a separate component that tells the writer when to start
a new file.
That works for time, because a clock doesn't depend on the writes.
It doesn't work for size, which is a function of the bytes written.
Once size is decided in the writer, time has to be decided there too:
rotating on time changes which file is current,
and a separate size trigger would be measuring the old one.

So `to_rotating_file` makes both decisions,
and rotates on whichever of these conditions comes first:

| Argument | Rotates when |
| --- | --- |
| `max_bytes` | the next line would take the file past this size |
| `max_age` | this long has passed since the file was opened |
| `schedule` | the clock reaches the next boundary the function returns |

Formatting, filtering, and flushing stay outside it.
Stdlib has one handler for size and another for time,
and neither rotates on both.

The writer counts the bytes it writes rather than asking the filesystem,
whose reported size can lag behind.
It decides before each write, so a file exceeds `max_bytes`
only when a single line is longer than the limit.
It never rotates an empty file.
It reads the clock through the `now` argument,
so a test can control time-based rotation.

`schedule(t)` returns the first boundary strictly after `t`.
The writer calls it when it opens a file.
If several boundaries pass while nothing is logged,
the next line causes one rotation.
`at_times` builds a schedule from times of day, in UTC unless you pass `tz`:

```python
from datetime import time

from without_logging import at_times, to_rotating_file

writer = to_rotating_file(
    lambda i, when: directory / f"app.{when:%Y%m%d}.{i}.log",
    max_bytes=64 * 1024 * 1024,  # rotate at 64 MiB, or ...
    schedule=at_times(time(0, 0)),  # ... at midnight UTC, whichever comes first
)
```

## Rendering: `render_json` and `render_console`

How a record becomes text is the application's decision,
so nothing in `capture` formats one.
Two renderers ship for the common cases, `render_json()` for machines
and `render_console()` for people.
Each is a `Processor[Record, str]` that you compose in front of a string sink,
and each includes the record's `fields`,
whether they came from `extra=`, `add_fields`, or `bind`:

```python
import sys

from without_streams import compose
from without_streams import offload
from without_logging import capture, render_console, render_json, to_stream

async with (
    offload(to_stream(sys.stdout)) as out,
    capture(compose(render_json(), out)),  # one JSON object per line
):
    ...
```

A renderer runs on the event loop, and `offload`'s thread does the writing.
Under the [GIL](https://docs.python.org/3/glossary.html#term-global-interpreter-lock),
a write releases the lock, so the loop can run during it.
Rendering is Python code that holds the lock,
so moving it to the thread would gain nothing.
A sink that awaits its I/O, such as one that sends to a network service,
needs no thread: `compose(render_json(), network_sink)`.

### JSON output

`render_json()` puts `timestamp`, `level`, `logger`, `message`,
and every field at the top level of one object,
where a log aggregator can index them.
If a field has the same name as one of those four keys,
the key keeps the record's own value.

It encodes an exception as data.
This call, inside a `raise ValueError(...) from KeyError(...)`,
produces one line holding the object below:
`log.exception("charge failed", extra={"order_id": "ord-7788"})`.

```json
{
  "timestamp": "2026-07-05T14:56:09.468581+00:00",
  "level": "ERROR",
  "logger": "billing",
  "message": "charge failed",
  "order_id": "ord-7788",
  "exception": {
    "type": "ValueError",
    "message": "ValueError: token expired",
    "frames": [{"file": "app.py", "line": 49, "function": "charge", "code": "raise ValueError(...) from missing"}],
    "cause": {
      "type": "KeyError",
      "message": "KeyError: 'region'",
      "frames": [{"file": "app.py", "line": 47, "function": "charge", "code": "raise KeyError('region')"}]
    }
  }
}
```

`cause` follows Python's own rule: the exception named by `raise ... from`,
or else the one being handled at the time, unless it was suppressed.

Two arguments change the encoding:

- `exception=` takes a function from a `TracebackException`
  to anything JSON can hold.
  The default is `exception_to_dict`,
  and `exception_to_text` gives the traceback as one string.
- `timestamp=` takes a function from a `datetime`.
  The default is `iso_timestamp`,
  and `lambda when: when.timestamp()` gives a number of seconds since the epoch.

A renderer of your own can reuse `exception_to_dict` and `exception_to_text`.

A field value that JSON can't represent is converted with `str`,
which reads more cleanly in an index than `repr` does.

### Console output

`render_console()` renders the same record
as `TIMESTAMP LEVEL logger "message" {key=value, ...}`.
The quotes and braces keep the message and the fields apart.
They also escape control characters,
so a newline in logged text can't forge a second log line.
A traceback follows on indented lines.

## Fan-out to several sinks

Most applications want more than one destination:
the console and a file, or a file and the network.
[`tee`](../without-streams/reference.md), from `without-streams`,
takes several sinks and returns one that feeds every record to each of them.
There is still one `capture`, and each record is parsed once.

What you compose before the `tee` runs once for all the branches.
Each branch is a sink with its own filtering, rendering, and destination:

```python
import logging
import sys

from without_streams import compose, from_selector, offload, tee
from without_logging import (
    Level,
    add_fields,
    at_least,
    capture,
    render_console,
    render_json,
    to_rotating_file,
    to_stream,
)

depth = 1024  # capture's queue and each tee branch: the tee absorbs any burst the queue holds

async with (
    offload(to_stream(sys.stderr)) as console,
    offload(to_rotating_file(name, max_bytes=64 * 1024 * 1024)) as file,
    capture(
        compose(
            add_fields(service="api"),  # shared: parsed + enriched once
            tee(
                compose(render_console(), console),  # console: everything, human-readable
                compose(  # file: WARNING+, as JSON
                    from_selector(at_least(Level.WARNING)),
                    compose(render_json(), file),
                ),
                buffer=depth,
            ),
        ),
        level=logging.DEBUG,
        capacity=depth,
    ),
):
    ...
```

`add_fields` runs once per record, and then the stream splits:

```mermaid
flowchart TD
    log(["log.info(...)<br/>logger at DEBUG"])
    subgraph emit["emit phase"]
        parse["parse_record · merge_context"]
    end
    queue[["queue"]]
    subgraph sinkp["sink phase"]
        shared["add_fields(service='api')"]
        tee{{tee}}
        rc["render_console"]
        console(["offload → to_stream(sys.stderr)"])
        sel["from_selector(at_least(WARNING))"]
        rj["render_json"]
        file(["offload → to_rotating_file"])
    end
    log --> parse --> queue --> shared --> tee
    tee --> rc --> console
    tee --> sel --> rj --> file
```

`capture` lets everything from `DEBUG` up through,
and the file branch's own `from_selector` keeps `WARNING` and above.
Each branch writes on its own `offload` thread,
so a slow disk doesn't hold up the console.
A branch MAY be another `tee`.

### Choosing `buffer`

`buffer` is how many records each branch may queue ahead of its sink.
It has no default, because the right depth depends on how the program logs.

The `tee` pauses whenever one branch's queue is full,
and resuming takes iterations of the event loop.
If the buffer is smaller than a burst,
only part of each burst gets through per iteration.
Consider a UI that logs a dozen records per frame and yields once.
With a small buffer it falls behind on every frame,
the backlog fills `capture`'s queue,
and `capture` then drops records and counts them in `handler.dropped`.

Setting `buffer` to `capture`'s `capacity`, as above,
lets the `tee` absorb anything the queue in front of it can hold.
A smaller buffer also keeps up if it covers the largest burst between yields,
and it uses less memory: each branch holds at most `buffer` records.

## What is deliberately not here

- **A required formatter.**
  `render_json` and `render_console` are optional.
  For logfmt, msgpack, or a schema of your own, write a `from_map`.
- **Network sinks.**
  You write the step that sends, and `from_sink` makes it a sink.
  [`debounce`](../without-streams/index.md#batching-in-time),
  from `without-streams`, groups records by count and time in front of it.
- **`stack_info`.**
  `parse_record` keeps the exception's traceback,
  and drops the call stack that `stack_info=True` captures.
  A custom `parse=` can copy it into `fields`.
- **Rendering on the writer's thread.**
  Under the GIL it would gain nothing.
  On a free-threaded build it could run in parallel with the event loop,
  but it needs renderers that are synchronous functions
  and a way to compose them onto `offload`'s thread.
  Neither exists.
- **Merging several record streams into one.**
  `tee` splits a stream, and nothing here joins streams that come and go,
  such as one per request.
  [Issue #13](https://github.com/JoshKarpel/without/issues/13)
  tracks that connector.
