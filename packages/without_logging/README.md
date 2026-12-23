# without-logging

`without-logging` turns logger calls,
yours and every third-party library's, into a stream of records.
It parses each one into an immutable `Record`,
which you filter and enrich with ordinary processors
and drain into a sink you own.

It replaces two parts of stdlib `logging` that are hard to work with:
the mutable, global configuration,
and handlers that bundle unrelated decisions (when to flush, how to rotate,
how to format) into one object.

```python
import logging

from without_streams import compose, from_selector, from_sink
from without_logging import Level, at_least, capture


async def write(record):
    print(f"{record.timestamp:%H:%M:%S} {record.level_name} {record.message}")


pipeline = compose(from_selector(at_least(Level.WARNING)), from_sink(write))

async with capture(pipeline):  # attaches to the root logger for the block
    logging.getLogger("app").warning("disk almost full", extra={"free_pct": 3})
```

`capture` is the only impure piece.
It attaches a handler to the root logger for the duration of the block,
and runs your pipeline over the records that arrive.
You can test the processors in the pipeline without any logging machinery.

## Writing to a file

`offload`, from `without-streams`, runs a blocking writer on one thread,
so the event loop doesn't wait on the disk.
The writer flushes each time it catches up with its queue.

- `to_rotating_file` writes to files it owns, and rotates on any combination
  of size (`max_bytes`), age (`max_age`), and times of day
  (`schedule=at_times(...)`).
- `to_stream` writes to a text stream you own, such as `sys.stderr`,
  and never closes it.

Both take strings, so a `from_map` in front of them renders each `Record`:

```python
from datetime import timedelta

from without_streams import compose, from_map, from_selector
from without_streams import offload
from without_logging import Level, at_least, to_rotating_file

writer = to_rotating_file(lambda i, when: directory / f"app.{i}.log", max_bytes=64 << 20, max_age=timedelta(hours=1))
async with offload(writer) as sink:
    lines = compose(from_map(render), sink)  # Record -> str -> file
    async with capture(compose(from_selector(at_least(Level.WARNING)), lines)):
        ...  # WARNING+ records written off the event loop, rotated by size and time
```

The [`without-logging` guide](https://without.help/without-logging/)
covers per-request context, JSON and console rendering,
dropped records, and writing to several sinks.
The [API reference](https://without.help/without-logging/reference/)
lists every name the package exports.
