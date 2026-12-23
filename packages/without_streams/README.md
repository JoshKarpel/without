# without-streams

The interfaces that every other `without` package is written against,
and the functions that connect them.

Three types carry the whole model:

- A `Stream[T]` is an asynchronous sequence of values, whoever does the I/O.
- A `Processor[In, Out]` turns a stream of inputs into a stream of outputs.
  It is the only kind of node, and the only thing you write.
- A `Context[T]` is a stream viewed as its latest value.
  `current()` returns that value and never blocks.

You build a processor from a function that handles one event,
with `from_map`, `from_scan`, `from_sink`, or `from_fold`.
You connect processors with functions such as `compose`, `tee`, and `sample`.

The [guide](https://without.help/without-streams/) covers both,
and the [API reference](https://without.help/without-streams/reference/)
lists every symbol.
[The philosophy](https://without.help/philosophy/)
explains why the model has this shape.
