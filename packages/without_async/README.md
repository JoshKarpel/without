# without-async

The asyncio primitives the rest of `without` is built from.
Every signature mentions standard library types and nothing else,
so you can use this package without `without-streams`.

- `background_task` runs a coroutine for the length of a `with` block,
  then cancels it and awaits it.
- `timeout` bounds a block by a `timedelta`, or leaves it unbounded for `None`.
- `limit_concurrency` runs awaitables with at most `limit` in flight,
  and never pulls a lazy source ahead of that limit.
- `Seconds` and `Milliseconds` are whole counts,
  for a protocol field or setting that would silently truncate a finer `timedelta`.
- `without_async.testing` has two helpers for a test
  that waits on code with no signal of its own.

The [guide](https://without.help/without-async/) covers these and the rest,
and the [API reference](https://without.help/without-async/reference/)
lists every symbol.
