# How processors connect. `compose` chains one processor into the next on the
# event edge (pure composition, nothing running), or a processor onto a terminal
# `Sink` to yield a `Sink`. `tee` is the terminal fan-out: it splits one stream
# across several `Sink` branches, each with its own tail, so a shared prefix runs
# once and each branch consumes its own copy. `stack` composes middleware
# (handler-wrapping functions) into one. `sample` is the behavior edge: it
# exposes a stream's latest value as a Context, which needs a `background_task`
# running, the thin boundary where the imperative shell shows up.
# `stream_from_queue` sits at that same boundary from the other side: not a
# connector between processors but a source adapter that turns a push-based queue
# into a pull-based stream to feed the rest. `spool` uses that same queue to drive
# a pull source ahead of its consumer in a background task, decoupling their pace
# (read-ahead). `stream_from_blocking` is the same read-ahead for a source that
# is not async at all, running its iteration on a worker thread so a blocking
# `next` never parks the loop. `offload` is its counterpart in the other
# direction: a blocking *consumer* on one thread, fed by an async `Sink`.
# `stream_from_iterable` (from a fixed iterable) and `collect` (drain to a list)
# are the in-memory source and terminal at that edge. `debounce` batches a stream
# in time, yielding each burst once the source goes quiet or the burst hits a bound.

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections.abc import AsyncGenerator
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Sized
from contextlib import asynccontextmanager
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import assert_never
from typing import cast
from typing import overload

from without_async import background_task
from without_async import cancel_futures

from without_streams.interfaces import Processor
from without_streams.interfaces import Sink
from without_streams.interfaces import Stream


async def stream_from_iterable[T](values: Iterable[T]) -> AsyncIterator[T]:
    """
    Expose a fixed iterable as a `Stream`: the simplest source.

    Turns already-in-hand values into the pull-based `Stream` the rest of
    `without` consumes, e.g. to emit a fixed reply or to feed a processor under
    test. `stream_from_queue` is the push-source counterpart.
    """
    for value in values:
        yield value


def utc_now() -> datetime:
    return datetime.now(UTC)


async def ticks(every: timedelta, *, now: Callable[[], datetime] = utc_now) -> AsyncGenerator[datetime]:
    """
    A `Stream` of moments, one now and one every `every` after: the clock as a source.

    The source periodic work runs off, so that *when* something happens is a stream a
    caller supplies rather than a loop inside the thing being done. A cache sweep, a
    config refresh, a queue's housekeeping: each becomes a `Sink` that says only what
    happens per event, and composing it with this says how often. A `while True` with a
    `sleep` in it can only ever be a timer, and it buries the schedule inside the work;
    a sink over a stream runs off this, off `stream_from_queue` when an operator pokes
    it, or off `stream_from_iterable` in a test that chooses the instants.

    Each tick *carries* its moment, so a consumer needs no clock of its own and a test
    controls time by choosing values rather than by patching one.

    It yields before it sleeps, so the first event lands at once rather than one interval
    later, and it never ends on its own: drive it inside a `background_task`, a task
    group, or anything else that will cancel it.

    The sleep goes *after* the yield rather than being measured from it, so the period is
    `every` plus however long the consumer took, and the moments drift later by that much
    each time. That is the right trade for the work this drives: a sweep that runs on a
    fixed period instead of a fixed cadence can never overlap itself, where a scheduler
    that chased a wall-clock grid would fire back-to-back to catch up after one slow pass,
    which is exactly the wrong response to a dependency that has gone slow. What it means
    for a caller is that `every` is a floor on the gap between events rather than a
    promise about when each one lands, so a consumer that needs the true elapsed time
    reads the moment it is handed rather than counting ticks.

    An interval that is not positive is refused rather than run, for the same reason
    `drive` refuses a `limit` below one: it has no sensible reading, and taken literally
    it is a loop that yields as fast as the sink can consume, which pins a core to do
    housekeeping. A zero arrives from a configured duration whose setting was never set,
    so it is worth one comparison here.
    """
    if every <= timedelta():
        raise ValueError(f"every must be a positive duration, but got {every}")
    every_seconds = every.total_seconds()
    while True:
        yield now()
        await asyncio.sleep(every_seconds)


async def stream_from_queue[T](queue: asyncio.Queue[T]) -> AsyncIterator[T]:
    """
    Expose a queue as a Stream: the bridge from a push source to a pull stream.

    A source that *pushes* (a server's accept loop, a callback-based client, a
    pub/sub subscriber) drops values into a queue; this turns that queue into the
    pull-based `Stream` the rest of `without` consumes. It ends gracefully when
    the queue is shut down (`queue.shutdown()`): remaining items still drain, then
    `get` raises `QueueShutDown` and the stream ends, letting a downstream fold
    return its final value. Shutting the queue down is thus the closable-stream
    signal; without it the stream never ends on its own and must be driven inside
    a `background_task` or otherwise cancelled by its consumer.
    """
    while True:
        try:
            yield await queue.get()
        except asyncio.QueueShutDown:
            return


async def spool[T](source: Stream[T], ahead: int) -> AsyncIterator[T]:
    """
    Drive a source ahead of its consumer through a bounded queue: read-ahead.

    A background task pulls from `source` as fast as backpressure allows and
    drops each value into a queue of at most `ahead` items; the returned stream
    yields from that queue. So the source is *driven* independently of how fast
    the consumer pulls: a pull-based producer (an accept loop, a file's chunks, a
    DAG's `executed` iterator) keeps making progress while a slower consumer
    catches up, up to `ahead` items of slack before `put` blocks and backpressure
    reaches the producer. That overlaps the producer's work with the consumer's,
    e.g. reading the next file chunk while the current one is still being written
    to a socket.

    `ahead` must be at least 1: the bound *is* the backpressure, so an unbounded
    spool (which could let a fast producer grow memory without limit) is a
    `ValueError` rather than a silent default. When `source` ends the queue is
    shut down and the stream ends once drained; if `source` raises, the spooled
    items still drain and then the error surfaces. Closing the stream early
    cancels the background task, so the producer never outlives its consumer.
    """
    if ahead < 1:
        raise ValueError(f"ahead must be at least 1, but got {ahead}")

    queue: asyncio.Queue[T] = asyncio.Queue(ahead)

    async def pump() -> None:
        try:
            async for item in source:
                await queue.put(item)
        finally:
            queue.shutdown()

    async with background_task(pump()):
        async for item in stream_from_queue(queue):
            yield item


def deadline(started: float, latest: float, *, quiet: timedelta, max_wait: timedelta) -> float:
    """
    When a burst that began at `started` and last grew at `latest` ends, if nothing else arrives.

    The pure half of `debounce`: the earlier of `quiet` after the latest arrival and
    `max_wait` after the first, in the same units as the two instants.
    """
    return min(latest + quiet.total_seconds(), started + max_wait.total_seconds())


@overload
def debounce[T](
    source: Stream[T],
    *,
    quiet: timedelta,
    max_wait: timedelta,
    max_items: int,
    clock: Callable[[], float] = ...,
) -> AsyncGenerator[list[T]]: ...


@overload
def debounce[T, B: Sized](
    source: Stream[T],
    *,
    quiet: timedelta,
    max_wait: timedelta,
    max_items: int,
    into: Callable[[], B],
    add: Callable[[B, T], object],
    clock: Callable[[], float] = ...,
) -> AsyncGenerator[B]: ...


def debounce(
    source: Stream[object],
    *,
    quiet: timedelta,
    max_wait: timedelta,
    max_items: int,
    into: Callable[[], Sized] = list,
    add: Callable[..., object] = list.append,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncGenerator[Sized]:
    """
    Every item of each burst from `source`, collected `into` a fresh collection, once the
    source has been quiet for `quiet`, `max_wait` has passed since the burst began, or the
    collection holds `max_items`, whichever comes first.

    A burst of activity (a `git checkout` touching hundreds of files, an editor's
    write-rename-chmod) usually wants handling once rather than once per item, and when a
    burst ends is a decision about time with nothing specific to what the items are. The
    name follows [lodash's `debounce`](https://lodash.com/docs/4.17.15#debounce), whose
    `maxWait` it also borrows, with one difference: lodash and RxJS's `debounceTime` keep
    only a burst's last item, and this keeps all of them, which the default `list` makes
    `burst[-1]` away.

    All three bounds are REQUIRED, with no defaults. Without `max_wait`, a trickle faster
    than `quiet` never ends a burst; without `max_items`, a burst's memory is bounded only
    by time. Like `spool`'s `ahead`, the bound is the caller's decision, and `max_items`
    below 1 is a `ValueError`.

    `into` makes each burst's collection and `add` puts one item in it, defaulting to a
    `list`. A `set` (`into=set, add=set.add`) suits items that repeat and whose order
    means nothing: `max_items` counts what the collection holds (`len`), so a set's bound
    counts distinct items. Each collection is yielded and never touched again, so the
    caller owns it and nothing is copied.

    It pulls one item at a time and starts a pull only when it wants the item, so a full
    burst is yielded with nothing pulled ahead and backpressure reaches the source with
    no queue in between. A burst that ends on time keeps the one pull it started, for
    the next burst, rather than cancelling it, since cancelling a pending `anext` closes
    an async generator. An idle source costs nothing: no timer runs between bursts. When the source
    ends or raises, the burst in hand is yielded first, and the end or the error follows.
    Closing the stream cancels the pull in flight, closes the source if it is a generator,
    and waits for both, so the source's own cleanup has run by the time this is closed.

    Every pull runs in one task of its own, started on the first pull, so a source that
    holds a task-bound scope across its yields (an `asyncio.timeout`, a `TaskGroup`) sees
    one task throughout, as it would under a plain `async for`.

    `clock` is the monotonic clock the deadlines are read from, in seconds, for a test
    that wants to end a burst without waiting one out.
    """
    if max_items < 1:
        raise ValueError(f"max_items must be at least 1, but got {max_items}")
    return bursts(source, quiet=quiet, max_wait=max_wait, max_items=max_items, into=into, add=add, clock=clock)


async def bursts[T, B: Sized](
    source: Stream[T],
    *,
    quiet: timedelta,
    max_wait: timedelta,
    max_items: int,
    into: Callable[[], B],
    add: Callable[[B, T], object],
    clock: Callable[[], float],
) -> AsyncGenerator[B]:
    """`debounce` once its arguments are checked, as a generator so they are checked at the call."""
    puller = Puller.start(aiter(source))
    # The pull in flight, if any. A burst that ends on time leaves its pull here for the
    # next burst rather than cancelling it, and a source's end or error waits here to be
    # raised once the burst in hand has been yielded.
    pending: asyncio.Future[T] | None = None
    try:
        while True:
            if pending is None:
                pending = puller.pull()
            try:
                first = await pending
            except StopAsyncIteration:
                return
            pending = None
            burst = into()
            add(burst, first)
            started = latest = clock()
            while len(burst) < max_items:
                # `asyncio.wait` with no time left still returns an item that is ready, so a
                # passed deadline is checked here rather than left to the timeout.
                remaining = deadline(started, latest, quiet=quiet, max_wait=max_wait) - clock()
                if remaining <= 0:
                    break
                pending = puller.pull()
                done, _ = await asyncio.wait({pending}, timeout=remaining)
                if not done or pending.exception() is not None:
                    break
                add(burst, pending.result())
                latest = clock()
                pending = None
            yield burst
    finally:
        await puller.stop()


@dataclass(frozen=True, slots=True)
class Puller[T]:
    """
    The one task `debounce` runs every `anext` of its source in, one pull per request.

    A pull per task would enter a source's `asyncio.timeout` or `TaskGroup` in one task
    and run the rest of its body in others, where the timeout cancels a finished task and
    never fires. Stopping cancels the pull in flight, if there is one, and waits for the
    task to close the source.
    """

    requests: asyncio.Queue[asyncio.Future[T]]
    task: asyncio.Task[None]

    @classmethod
    def start(cls, iterator: AsyncIterator[T]) -> Puller[T]:
        requests: asyncio.Queue[asyncio.Future[T]] = asyncio.Queue()
        return cls(requests=requests, task=asyncio.create_task(drive(iterator, requests)))

    def pull(self) -> asyncio.Future[T]:
        """A future for the source's next item, or for its end or error."""
        future: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        self.requests.put_nowait(future)
        return future

    async def stop(self) -> None:
        await cancel_futures([self.task])


async def drive[T](iterator: AsyncIterator[T], requests: asyncio.Queue[asyncio.Future[T]]) -> None:
    """
    Answer each request with the source's next item, until the source ends or raises,
    which answers the request that reached it, or this is cancelled, which closes the source.

    A request is only ever cancelled by its consumer being cancelled while awaiting it.
    This task may already be due to resume with an answer by then, and runs before the
    consumer's `finally` stops it, so an answer to a cancelled request is dropped.
    """
    try:
        while True:
            future = await requests.get()
            try:
                item = await anext(iterator)
            except Exception as error:  # noqa: BLE001 - handed to the consumer, who raises it; the end is an answer too
                refuse(future, error)
                return
            except BaseException as error:
                # A source that raises `CancelledError` of its own accord ends this task too, and
                # a request left unanswered would hold its consumer forever.
                refuse(future, error)
                raise
            if not future.done():
                future.set_result(item)
    finally:
        # Cancelling a pull closes the source, but between pulls there is none to cancel.
        await close_stream(iterator)


def refuse[T](request: asyncio.Future[T], error: BaseException) -> None:
    """
    Answer a request with the end or error its source reached, unless it was cancelled.

    The error is marked retrieved at once, because a consumer that stops first never
    raises it, and asyncio would report it as lost. One that awaits the request still does.
    """
    if request.done():
        return
    request.set_exception(error)
    request.exception()


@dataclass(frozen=True, slots=True)
class _Produced[T]:
    value: T


@dataclass(frozen=True, slots=True)
class _Failed:
    error: Exception


@dataclass(frozen=True, slots=True)
class _Exhausted:
    pass


type _FromThread[T] = _Produced[T] | _Failed | _Exhausted


async def stream_from_blocking[T](values: Iterable[T], *, ahead: int = 1) -> AsyncIterator[T]:
    """
    Expose a *blocking* iterable as a `Stream`, without stalling the event loop.

    `stream_from_iterable` is the right adapter for values already in hand, but
    it pulls each one on the loop's own thread, so a source that blocks between
    items (a pipe, `sys.stdin`, a driver with no async client, a `Queue.get`)
    parks every other task while it waits. This runs the whole iteration on one
    worker thread instead and hands each value across a bounded queue, so the
    loop stays free and the producer runs ahead by at most `ahead` items before
    backpressure reaches it. It is `spool`'s counterpart for a source that is not
    async in the first place.

    Handing the whole loop to the thread, rather than awaiting one `next` at a
    time, is what makes it pipeline: the producer fetches the next value while
    the consumer is still working on the last, which per-item offloading cannot
    do. The cost is the thread being held for the source's whole lifetime rather
    than one read, which is the right trade for a long-lived source and the wrong
    one for many short ones.

    Two consequences worth knowing, both from the fact that **a blocked thread
    cannot be cancelled**:

    - Abandoning the stream stops the handover immediately, but the thread itself
      lives until its source produces one more item or ends. For `sys.stdin` that
      can be forever, so the worker is a daemon thread: the process exits without
      waiting for it, where a pooled thread would hang `asyncio.run`'s shutdown.
    - The producer's own cleanup runs when that thread unwinds, which may be
      after the consumer has moved on. A *generator* source is closed explicitly
      there rather than left to garbage collection, so its `finally` is as prompt
      as it can be, but a source that must release a resource on a deadline wants
      an async adapter rather than this one. Anything else is left open, because
      it belongs to whoever passed it in and may well be read again.
    """
    if ahead < 1:
        raise ValueError(f"ahead must be at least 1, but got {ahead}")

    loop = asyncio.get_running_loop()
    handoff: asyncio.Queue[_FromThread[T]] = asyncio.Queue()
    room = threading.Semaphore(ahead)
    abandoned = threading.Event()

    def hand_over(item: _FromThread[T]) -> None:
        # A closed loop means the consumer went away and there is nothing left to
        # hand this to, which is the ordinary end of an abandoned stream rather
        # than a failure.
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(handoff.put_nowait, item)

    def drain() -> None:
        iterator = iter(values)
        try:
            while True:
                # Wait for room *before* fetching, so an abandoned stream never
                # pulls one more value out of a source it will not deliver.
                room.acquire()
                if abandoned.is_set():
                    return
                try:
                    value = next(iterator)
                except StopIteration:
                    hand_over(_Exhausted())
                    return
                hand_over(_Produced(value))
        except Exception as error:  # noqa: BLE001 - whatever the source raised belongs to the consumer, so it is carried across the thread boundary rather than narrowed here
            hand_over(_Failed(error))
        finally:
            # The generator's `finally` runs here rather than whenever the last
            # reference happens to be dropped, so a source holding a resource
            # releases it as soon as this thread unwinds. Only a generator is
            # closed: `iter(f) is f` for a file, so closing whatever has a `close`
            # would dispose of a source the caller still owns and still reads
            # (`sys.stdin` being the one this exists to wrap).
            if isinstance(iterator, Generator):
                iterator.close()

    threading.Thread(target=drain, name="stream_from_blocking", daemon=True).start()
    try:
        while True:
            match await handoff.get():
                case _Produced(value):
                    room.release()
                    yield value
                case _Failed(error):
                    raise error
                case _Exhausted():
                    return
                case _ as unreachable:
                    assert_never(unreachable)
    finally:
        # Tell the producer to stop, then hand it the capacity it may be parked
        # on, so it wakes to notice rather than waiting on a semaphore nobody
        # will ever post to.
        abandoned.set()
        room.release()


@asynccontextmanager
async def offload[T](work: Callable[[Iterator[list[T]]], None]) -> AsyncIterator[Sink[T]]:
    """
    Run a blocking `work` on a dedicated thread, fed by the yielded async `Sink`.

    The async-to-sync direction, and the exact counterpart of
    `stream_from_blocking`: there a blocking *source* feeds an async consumer,
    here an async producer feeds a blocking *consumer*. Both put one long-lived
    thread on the blocking side and bridge with a queue, because the alternative
    (an async wrapper library hopping to a worker thread *per operation*) pays
    that round trip on every item. Here a single thread owns the resource and
    does all the I/O: `work` is plain blocking Python, and the yielded `Sink`
    drops each item onto a thread-safe queue the worker drains. No per-item
    thread hop, and the consumer body stays ordinary synchronous code.

    The two are not mirror images, and the asymmetry is real rather than an
    oversight. A source has to be *pulled*, so `stream_from_blocking` bounds its
    queue and pushes backpressure into the producer; a sink is *pushed*, so the
    bound here would have to become a decision about what to do when the worker
    falls behind (block the async side, or drop). See the note on the queue
    below: this first cut takes neither, deliberately.

    Items arrive in *bursts*: each element of the iterator is everything available
    on the queue at that instant (at least one item, blocking for the first). A
    burst boundary is therefore exactly the moment the worker has caught up, which
    is where a writer flushes: under load bursts are large and flushes are few, and
    when idle each burst is a single item flushed at once. So durability needs no
    flush-frequency knob; it falls out of the queue's own backlog.

    Lifecycle is bounded by the `with` block: the thread starts on entry, and on
    exit the queue is shut down so the worker drains what remains and then ends,
    and the thread is joined (so a file is closed before the block returns). If
    `work` raises, that surfaces when the block exits.

    Nest this *outside* the consumer that drives the sink, so the worker outlives
    the draining: `async with offload(...) as writer:` around whatever drives
    `writer`, not the other way round.

    The queue is unbounded in this first cut: the async side never blocks or drops,
    at the cost of growing memory if the worker cannot keep up with a sustained
    burst (a stalled disk). A bounded, drop-counting variant is a deliberate
    follow-up. The bidirectional case (a full `Processor` bridged onto a thread,
    with an output queue as well) is intentionally out of scope; this covers the
    terminal-sink need (writing) without that extra state.
    """
    items: queue.Queue[T] = queue.Queue()

    def drain() -> Iterator[list[T]]:
        while True:
            try:
                batch = [items.get()]
            except queue.ShutDown:
                return
            # Take everything queued at this instant into the burst. No Empty to catch and no
            # get_nowait-in-a-try for control flow: the worker is the queue's *only* consumer, so
            # qsize() is an exact count of items still present to take (a producer may add more,
            # which simply waits for the next burst; nobody else removes), and each get succeeds.
            batch.extend(items.get_nowait() for _ in range(items.qsize()))
            yield batch

    worker = asyncio.create_task(asyncio.to_thread(work, drain()))

    async def sink(inputs: Stream[T]) -> None:
        async for item in inputs:
            items.put_nowait(item)

    try:
        yield sink
    finally:
        items.shutdown()
        await worker


async def close_stream(source: Stream[object]) -> None:
    """
    Close `source` if it is a generator: how a consumer releases a stream it abandons.

    `Stream` is `__aiter__`-only, so a source may be a generator holding a `finally` (a
    file, a task, a connection) or an object with nothing to release. This is the
    difference between the two, in one place, because the alternative is every consumer
    that can stop early carrying the same check.

    Reach for it wherever a consumer may not drain what it was given, which is the case
    whenever it can raise or be closed part-way through: without it the generator's
    cleanup waits on garbage collection, so a long-lived source outlives the consumer by
    an indeterminate amount. `contextlib.aclosing` is the same guarantee for a source
    already known to be a generator.
    """
    if isinstance(source, AsyncGenerator):
        await source.aclose()


async def collect[T](source: Stream[T]) -> list[T]:
    """
    Drain a `Stream` into a list: the terminal that materializes every value.

    The dual of `stream_from_iterable`. It runs until the source ends, so it suits bounded
    streams (a finished request, a shut-down queue); an endless source never
    returns.
    """
    return [value async for value in source]


@overload
def compose[A, B, C](first: Processor[A, B], second: Processor[B, C]) -> Processor[A, C]: ...


@overload
def compose[A, B](first: Processor[A, B], second: Sink[B]) -> Sink[A]: ...


def compose[A, B, C](first: Processor[A, B], second: Processor[B, C] | Sink[B]) -> Processor[A, C] | Sink[A]:
    """
    Compose two processors on the event edge: `first` then `second`.

    The join type `B` may differ from `A` and `C`, so this adapts as well as
    chains. Pure composition (the only event-edge connector that needs nothing
    running); nest for three or more stages. When `second` is a `Sink` rather than
    a `Processor` the result is a `Sink` too: the same wiring, terminated, which is
    how a middleware chain (a filter, an enrichment) is prefixed onto a terminal
    consumer such as a writer.
    """

    def composed(inputs: Stream[A]) -> Stream[C] | Awaitable[None]:
        return second(first(inputs))

    return cast("Processor[A, C] | Sink[A]", composed)  # pragma: no mutate - cast is a runtime no-op


def tee[T](*sinks: Sink[T], buffer: int) -> Sink[T]:
    """
    Fan one stream out to every `sink`: the terminal counterpart to `compose`.

    Where `compose` chains a processor onto a *single* sink, `tee` splits the stream
    across several, after the Unix tool that writes one input to many destinations.
    Every sink sees every event, in order, and the input is consumed exactly once.
    The caller controls the split point purely by placement, since each argument is
    itself a `Sink`: whatever is composed *before* the `tee` is the shared prefix
    (parsed and enriched once), and each branch is its own `Sink`, carrying its own
    filtering, rendering, and terminal. A branch MAY itself be another `tee`, so
    "one input, several sink groups" nests without new machinery.

    One pump reads the source once and pushes each value onto every branch's bounded
    queue; each sink drains its own queue concurrently, and when the source ends the
    queues are shut so each branch's stream ends and its sink returns. Every branch
    MUST be consumed to completion and concurrently: a sink that stops early leaves
    its queue to fill and stalls the pump (real sinks, a filter that drops events
    included, drain every input). A sink failure tears the whole `tee` down and
    surfaces as an `ExceptionGroup`, so a broken branch fails loud rather than
    silently starving the rest.

    `buffer` is how far a branch may run ahead: the queues are bounded to it, so the
    slowest branch gates the pump (and thus backpressure onto the source), and the
    `tee` holds at most `buffer * len(sinks)` values. It is REQUIRED because no one
    depth suits every source. The pump suspends whenever a branch's queue is full, and
    resuming it costs event loop iterations, so a buffer smaller than the bursts the
    source delivers caps throughput by how often the program yields rather than by
    CPU, and the backlog lands upstream, where a bounded queue drops it. Size it to
    the largest burst the source delivers between yields to the loop: a program that
    logs a dozen records per frame wants at least 12, and matching the capacity of a
    bounded queue upstream (such as the one `without_logging.capture` reads from)
    ensures the `tee` is never the narrower bound. `buffer=1` runs the branches in
    lockstep, which suits only a source that yields once per value anyway. At least
    one sink is REQUIRED, and `buffer` MUST be at least 1 (an unbounded branch could
    grow memory without limit).
    """
    if not sinks:
        raise ValueError("tee requires at least one sink")
    if buffer < 1:
        raise ValueError(f"buffer must be at least 1, but got {buffer}")

    async def teeing(inputs: Stream[T]) -> None:
        queues: list[asyncio.Queue[T]] = [asyncio.Queue(maxsize=buffer) for _ in sinks]

        async def pump() -> None:
            try:
                async for value in inputs:
                    for branch in queues:
                        await branch.put(value)
            finally:
                for branch in queues:
                    branch.shutdown()

        async def drive(sink: Sink[T], queue: asyncio.Queue[T]) -> None:
            await sink(stream_from_queue(queue))

        async with asyncio.TaskGroup() as group:
            group.create_task(pump())
            for sink, branch in zip(sinks, queues, strict=True):  # pragma: no mutate - lengths always equal
                group.create_task(drive(sink, branch))

    return teeing


type Endo[T] = Callable[[T], T]


def stack[H, *Ctx](*middleware: Callable[[H, *Ctx], H]) -> Callable[[H, *Ctx], H]:
    """
    Compose middleware into one, first argument outermost; `stack()` is identity.

    A *middleware* is `(handler, *context) -> handler`: it wraps a handler, given some
    fixed context, into a new handler of the same type. The context is whatever the
    setting threads through unchanged: nothing for a client exchange (`Endo[H]`), the
    connection state and scope for a server handler. `stack` threads the *same* context
    into every middleware and chains the handler through them, first outermost, so
    `stack(f, g)(handler, *context)` is `f(g(handler, *context), *context)`.

    Generic over the handler `H` (the value each middleware transforms) and the context
    pack `*Ctx`, which is bound once per call: every middleware in one `stack(...)` must
    therefore share a shape, and mixing shapes is a type error. The pack passes through
    untouched (never wrapped element-wise), which is exactly why one variadic generic
    covers every arity here where a heterogeneous ladder would be needed.
    """

    def composed(handler: H, *context: *Ctx) -> H:
        for one in reversed(middleware):
            handler = one(handler, *context)
        return handler

    return composed


@dataclass(slots=True)
class Sample[T]:
    _value: T
    _waiters: set[asyncio.Future[T]] = field(default_factory=set, init=False, repr=False, compare=False)
    _error: BaseException | None = field(default=None, init=False, repr=False, compare=False)

    def current(self) -> T:
        return self._value

    async def updated(self) -> T:
        """
        Wait for the drain to publish the next value, then return it.

        The deterministic counterpart to `current` on the behavior edge: where
        `current` reads the latest value and never blocks, `updated` blocks until
        the background drain consumes and publishes the *next* value from the
        source, then returns it. It is the "await next update" signal a reader
        waits on (a test asserting on post-reload state, a control loop reacting
        to a config change) instead of guessing how long the background task
        needs. If the source raises instead of yielding, the wait raises that
        error rather than hanging, and the failure is terminal: once the source
        has failed, every later call re-raises it rather than registering a
        waiter that can never resolve. If the context closes first, the wait is
        cancelled.

        Each call registers its own one-shot future resolved by the next publish,
        so concurrent waiters are independent: cancelling one deregisters it at
        once and never disturbs another. Like `current`, it inherits latest-wins: a waiter sees only
        publishes after it starts waiting, and a source that publishes faster
        than the reader re-arms collapses the values it missed. So `updated` is a
        "the state has moved on" signal, not a way to observe every value;
        consume the stream for that.
        """
        if self._error is not None:  # the source already failed; fail fast rather than wait forever
            raise self._error
        waiter: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            return await waiter
        finally:
            self._waiters.discard(waiter)

    def _publish(self, value: T) -> None:
        self._value = value
        self._settle(lambda waiter: waiter.set_result(value))

    def _fail(self, error: BaseException) -> None:
        self._error = error
        self._settle(lambda waiter: waiter.set_exception(error))

    def _settle(self, outcome: Callable[[asyncio.Future[T]], None]) -> None:
        while self._waiters:
            waiter = self._waiters.pop()
            if not waiter.done():  # skip a waiter cancelled in the window before its own cleanup ran
                outcome(waiter)

    def _close(self) -> None:
        while self._waiters:
            self._waiters.pop().cancel()


@asynccontextmanager
async def sample[T](source: Stream[T]) -> AsyncIterator[Sample[T]]:
    """
    Connect to a stream on the behavior edge: read its latest value, not each.

    The first value is sampled eagerly, so the context is never "not ready". A
    background task keeps the held value current while the `with` block is open,
    dropping intermediate values (latest-wins, no backpressure). A reader reads
    the held value through `current` (latest, non-blocking) or waits for the next
    one through `updated` (the deterministic "await next update" signal); the held
    value is mutated only by the drain. The yielded `Sample` is a `Context`, so a
    caller that only reads `current` can treat it as one. When the block exits,
    any still-pending `updated` waits are cancelled, so a task awaiting one is not
    left hanging on a context that has closed.
    """
    iterator = source.__aiter__()
    try:
        first = await anext(iterator)
    except StopAsyncIteration:
        raise ValueError("sample requires at least one value, but the source stream was empty") from None
    sampled = Sample(first)

    async def drain() -> None:
        try:
            async for value in iterator:
                sampled._publish(value)  # noqa: SLF001 - the drain is the sole publisher of the sampled value by design
        except Exception as error:
            sampled._fail(error)  # noqa: SLF001 - the drain hands a source failure to anyone awaiting `updated`
            raise

    async with background_task(drain()):
        try:
            yield sampled
        finally:
            sampled._close()  # noqa: SLF001 - the context owns the sample's lifecycle, so it releases the waiters
