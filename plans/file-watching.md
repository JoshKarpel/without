# Watching files without watchfiles
Artifact: https://claude.ai/code/artifact/b35154c5-fcf8-4921-9d58-805ce82c56ff

A file watcher for the `without` family:
a stream of settled batches of filesystem changes under a set of roots,
on Linux, macOS, and Windows,
built on the operating systems' own interfaces through `ctypes`,
with no compiled extension and no async framework underneath.
It replaces [watchfiles](https://github.com/samuelcolvin/watchfiles)
in `without-configmap` and in `without-site`'s dev server,
and it starts by adding a generic `debounce` to `without-streams`,
which the watcher composes rather than owns.
This plan covers the contract, the layers, a code sketch of each
(including consumers that do and don't care what changed),
and the slices to build.
It does not cover restarting a process on change
(what the `watchfiles` command does for `just watch` and `just blog`),
which is process supervision rather than watching.

## Why not watchfiles, or another package

watchfiles has the right top-level interface,
an async iterator of `set[(Change, path)]` per settled burst,
but what sits under it is a choice made for every user downstream.
It is a Rust extension over the [`notify`](https://crates.io/crates/notify) crate,
and `awatch` is not event-loop-native:
it parks an `anyio` worker thread per watcher
(`anyio.to_thread.run_sync(watcher.watch, ...)` in a loop on a Rust-side timeout),
so each watch holds a slot in anyio's thread limiter.
Its signature bundles debounce, filtering, polling,
and stop-event policy into thirteen keyword arguments on one call.

The pure-Python packages on PyPI were each read at their current release:

| Package | Shape | Why not |
|---|---|---|
| [`asyncinotify`](https://pypi.org/project/asyncinotify/) 4.4.4 | ctypes, asyncio, typed | Linux only. `Watch` has a mutable `path`, each `Event` holds a weakref to its `Watch`, events buffer in a list consumed by `pop(0)`, and recursion is a subclass that `warn()`s on events it can't place. |
| [`inotify_simple`](https://pypi.org/project/inotify-simple/) 2.0.1 | ctypes, ~200 lines, sync | Linux only, untyped, `INotify` subclasses `FileIO`, `read()` uses `poll` and `time.sleep`. Its pure `parse_events` is the right shape, and is about forty lines. |
| [`minotaur`](https://pypi.org/project/minotaur/) 0.3.0 | C extension, asyncio | Linux only, needs a compiler, `assert`s runtime conditions, and slices its buffer quadratically. |
| [`watchdog`](https://pypi.org/project/watchdog/) 7.1.1 | threads, observer and handler classes | Cross-platform, but a framework: you subclass a handler and an observer thread calls it. |
| `pyinotify`, `aionotify`, `butter`, `inotifyrecursive` | | Abandoned or stale (last releases 2015, 2024 after four releases in eight years, 2021, 2020). |

Under [the dependency test](../PHILOSOPHY.md#a-dependency-is-a-choice-so-take-only-the-ones-that-arent),
this is a case where real alternatives with different trade-offs exist,
so taking any of them decides something on the user's behalf.
And no package here is *the* implementation the way Google's bindings are for brotli:
the operating system is, through three small interfaces the stdlib can reach with `ctypes`.

## What each platform reports

The platforms differ in exactly the place that makes watchers hard:
whether a watch is recursive, and what identifies the thing that changed.

**Linux: inotify.**
`inotify_init1()` returns one fd,
and `inotify_add_watch(fd, path, mask)` returns a watch descriptor (`wd`)
for one inode.
A watch on a directory reports its direct children by name; it is not recursive.
Reading the fd yields packed records:

```text
struct inotify_event { int wd; uint32 mask; uint32 cookie; uint32 len; char name[len]; }
```

The mask carries `CREATE`, `DELETE`, `MODIFY`, `CLOSE_WRITE`,
`MOVED_FROM`/`MOVED_TO` (paired by `cookie`), `ISDIR`,
`IGNORED` (this `wd` is gone), and `Q_OVERFLOW` (`wd = -1`, events were dropped,
by default past 16384 queued).
A `wd` follows its inode, so after a watched directory is renamed
its events still arrive under the old `wd`,
and only the caller's own table says where it lives now.
A recursive watch is one `add_watch` per directory,
plus a new one each time a directory appears,
with a race: anything created inside a new directory
before its watch exists is never reported.
The fd is pollable, so asyncio reads it with `loop.add_reader`;
a probe of exactly that on Python 3.15 (ctypes, `add_reader`,
`struct.Struct("iIII")`) reported create, close-write, and delete correctly.

**macOS: FSEvents.**
`FSEventStreamCreate(paths, since, latency, flags)` is recursive by design.
The `fseventsd` daemon delivers batches of `(absolute path, flags, event id)`
to a callback on a dispatch queue.
With `kFSEventStreamCreateFlagFileEvents` the records are per file,
but flags accumulate on one record across the latency window,
so a file created, modified, and removed can arrive as one record with all three set,
in no stated order.
Renames are `ItemRenamed` with no reliable pairing,
overflow is `MustScanSubDirs`,
and `WatchRoot` adds `RootChanged` when the root itself moves.
The alternative, the stdlib's `select.kqueue`,
needs an open fd per *file* to see content changes,
against a default soft limit of 256 fds, so it does not scale to a source tree.

**Windows: `ReadDirectoryChangesW`.**
One handle on the root, with `bWatchSubtree=TRUE`, is recursive.
Each call fills a buffer with records:

```text
FILE_NOTIFY_INFORMATION { NextEntryOffset, Action, FileNameLength, FileName (UTF-16, relative to the root) }
```

`Action` is `ADDED`, `REMOVED`, `MODIFIED`,
or a `RENAMED_OLD_NAME`/`RENAMED_NEW_NAME` pair.
On overflow the call succeeds with zero bytes,
and a parent directory reports `MODIFIED` whenever its contents change.
The call blocks, or completes through overlapped I/O.

> [!WARNING]
> Only the Linux path has been run.
> FSEvents and `ReadDirectoryChangesW` through `ctypes` are believed workable
> (ctypes takes the GIL for a callback on a foreign thread)
> but are unverified, which is why probing them is the first watcher slice.

## The shape

### Hints, not events

The three platforms report different things for one edit:
FSEvents merges flags, Windows splits a rename across two records,
and inotify reports `CLOSE_WRITE` where the others report a modification.
A cross-platform contract built on their events
would promise what only some backends provide.

What every backend can honestly report is a **hint**:
`Touched(path)`, this path may have changed,
or `Rescan(path)`, something under here changed and the backend cannot say what.
Overflow on every platform is `Rescan(root)`.
A hint is never the answer; the filesystem is.

### Snapshot and diff: the platform-independent core

The watcher keeps a **snapshot** of the watched tree,
each path mapped to an `Entry` of `(inode, size, mtime_ns, is_dir)` from `lstat`.
A settled batch of hints becomes a **survey**,
the set of paths to re-stat and directories to re-list,
and the stat results become an **observation**.
`apply(snapshot, observation)` is pure:
it returns the next snapshot and the `Change`s between them
(`ADDED`, `REMOVED`, `MODIFIED`).
A file the backend `Touched` counts as modified even when its stat did not move,
since a same-size write inside one `mtime_ns` tick is otherwise invisible.

This makes every platform's output identical for the same edits,
and makes the hard cases ordinary:
overflow is a `Rescan` of the root,
a rename is a removal and an addition,
and a polling backend is a timer that hints the root.
A directory the diff reports as added is walked in full on the next pass,
which repeats until no new directory appears,
so a tree copied in all at once is seen whole.

### Feeding back the desired directories

Linux is the one backend whose source needs state from downstream:
which directories to hold watches on.
That set is a function of the snapshot,
`directories(snapshot)`, every directory the caller's `prune` keeps,
so the watcher feeds it back as a stream of desired sets,
and the Linux backend reconciles its watches against the latest one,
the way a Kubernetes controller reconciles against a spec.

This is why the libraries end up as a blob or an object model:
the recursion state and the syscalls that act on it are fused,
so the loop between them is invisible.
Here the feedback is one value (a set of paths) on one edge,
read as a [behavior](../PHILOSOPHY.md#the-model-has-two-halves-events-and-behaviors)
since only the latest set matters,
and everything that decides is a pure function on either side of it.
FSEvents, Windows, and polling recurse on their own and ignore the input.

Adding a watch makes the Linux backend emit `Rescan(directory)` itself,
which closes the new-directory race:
the rescan happens after the watch exists,
so anything created before it is found by the listing
and anything after it is reported by the watch.

Reconciling has one ordering hazard.
A directory renamed within the tree keeps its `wd`,
and `inotify_add_watch` on the new path returns that same `wd`,
so reconcile adds the desired paths first,
rebinds a returned `wd` that is already in the table,
and only then removes the `wd`s no desired path claimed.
Removing first would drop the watch the rename kept.

### Debounce, in `without-streams`

A burst of hints (a `git checkout`, an editor's write-rename-chmod)
should become one survey, not hundreds.
That is a time-based batching of any stream, with nothing file-specific about it,
so it is a combinator in `without-streams`:
`debounce(source, quiet=..., max_wait=...)` yields a tuple of every item in a burst,
once the source has been quiet for `quiet`,
or once `max_wait` has passed since the burst began, whichever comes first.
watchfiles' `step=50` and `debounce=1600` are those two numbers.

The name follows [lodash's `debounce`](https://lodash.com/docs/4.17.15#debounce),
whose `maxWait` it also borrows.
It differs from lodash and from RxJS's `debounceTime` in one way:
those keep only the last item of a burst, and this yields all of them.
That is a superset (the last item is `burst[-1]`),
and a file watcher needs every hint in the burst.

Two constraints shape its implementation.
A timeout around `anext()` on the source cancels it,
and cancelling a pending `anext()` closes an async generator,
so `debounce` keeps one pending `__anext__` task across timeouts,
waiting on it with `asyncio.wait(..., timeout=...)`, which does not cancel.
That keeps backpressure (nothing is pulled while a burst is being consumed)
without a queue.
And the decision of when a burst ends is a pure function of arrival times,
so it is tested without a clock.

### The layers

```mermaid
flowchart LR
    subgraph backend["backend (per platform)"]
        L["inotify: reconcile watches, read fd"]
        M["FSEvents: one recursive stream"]
        W["ReadDirectoryChangesW: one recursive handle"]
        P["polling: ticks"]
    end
    backend -- "Hint" --> D["debounce (without-streams)"]
    D -- "tuple[Hint, ...]" --> S["survey: pure plan, then stat/scandir"]
    S -- "Observation" --> A["apply: pure snapshot + diff"]
    A -- "frozenset[Change]" --> C["consumer"]
    A -. "directories(snapshot)" .-> L
```

The solid edges are the stream; the dotted one is the fed-back behavior.

## Code sketch

A sketch of names and shapes, not finished code:
signatures are the proposal, bodies are elided where they say nothing new.

### Pre-step: `debounce` in `without-streams`

```python
@dataclass(frozen=True, slots=True)
class Burst:
    """When the burst being collected began and when its latest item arrived."""

    started: float
    latest: float


def deadline(burst: Burst, quiet: timedelta, max_wait: timedelta | None) -> float:
    """The moment the burst ends if nothing else arrives: pure, so tested with no clock."""
    end = burst.latest + quiet.total_seconds()
    if max_wait is None:
        return end
    return min(end, burst.started + max_wait.total_seconds())


async def debounce[T](
    source: Stream[T],
    *,
    quiet: timedelta,
    max_wait: timedelta | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[tuple[T, ...]]:
    """
    Every item of each burst from `source`, once it has been quiet for `quiet`
    or `max_wait` has passed since the burst began.
    """
    iterator = aiter(source)
    pending = asyncio.ensure_future(anext(iterator))
    try:
        while True:
            items = [await pending]  # an idle source costs nothing: no timer runs between bursts
            now = clock()
            burst = Burst(started=now, latest=now)
            pending = asyncio.ensure_future(anext(iterator))
            while True:
                remaining = deadline(burst, quiet, max_wait) - clock()
                done, _ = await asyncio.wait({pending}, timeout=max(remaining, 0))
                if not done:
                    break
                items.append(pending.result())
                burst = Burst(started=burst.started, latest=clock())
                pending = asyncio.ensure_future(anext(iterator))
            yield tuple(items)
    finally:
        pending.cancel()
```

The end of the source (`StopAsyncIteration` from `pending`)
flushes the burst in hand and ends the stream; the sketch elides it.

### The vocabulary

```python
@dataclass(frozen=True, slots=True)
class Touched:
    """This path may have changed: trust it as modified even if its stat did not move."""

    path: Path


@dataclass(frozen=True, slots=True)
class Rescan:
    """Something under this path changed, and the backend cannot say what."""

    path: Path


type Hint = Touched | Rescan


class Kind(Enum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


@dataclass(frozen=True, slots=True)
class Change:
    path: Path
    kind: Kind


type Prune = Callable[[Path], bool]  # true for a path whose subtree is never watched or listed

type Backend = Callable[[tuple[Path, ...], Stream[frozenset[Path]]], Stream[Hint]]
"""Roots and the desired directories in, hints out; a backend that recurses itself ignores the second."""
```

### The core

```python
@dataclass(frozen=True, slots=True)
class Entry:
    inode: int
    size: int
    mtime_ns: int
    is_dir: bool


type Snapshot = frozendict[Path, Entry]


class Depth(Enum):
    ENTRY = "entry"  # stat this path
    LISTING = "listing"  # stat it and its direct children
    TREE = "tree"  # stat everything under it


type Survey = frozendict[Path, Depth]


@dataclass(frozen=True, slots=True)
class Observation:
    """What a survey found: everything under each surveyed region, as it is now."""

    survey: Survey
    entries: frozendict[Path, Entry]
    touched: frozenset[Path]


@dataclass(frozen=True, slots=True)
class Applied:
    snapshot: Snapshot
    changes: frozenset[Change]


def plan(snapshot: Snapshot, hints: Iterable[Hint], roots: tuple[Path, ...], prune: Prune) -> Survey:
    """
    The least survey that answers every hint.

    `Rescan` is a `TREE`; `Touched` is a `LISTING` for a known directory and an `ENTRY`
    otherwise. Hints outside the roots or under a pruned path are dropped, and a region
    inside another region's `TREE` is subsumed by it.
    """


def survey(regions: Survey, prune: Prune) -> Observation:
    """The I/O half: `lstat` and `scandir` over each region, never following a symlink."""


def apply(snapshot: Snapshot, observation: Observation) -> Applied:
    """Replace each surveyed region in the snapshot, and report what differs."""


def unexplored(applied: Applied) -> Survey:
    """A `TREE` for every directory the last pass added, so the next pass walks it."""


def directories(snapshot: Snapshot) -> frozenset[Path]:
    return frozenset(path for path, entry in snapshot.items() if entry.is_dir)
```

### The Linux backend

The pure half parses records, turns them into hints, and decides the watches;
the shell owns the fd and the `wd` table and does nothing but syscalls.

```python
@dataclass(frozen=True, slots=True)
class RawEvent:
    wd: int
    mask: Mask  # an IntFlag of the IN_* bits
    cookie: int
    name: str | None


def parse(data: bytes) -> tuple[RawEvent, ...]:
    """Unpack the packed `inotify_event` records one `read` returned."""


def to_hints(table: frozendict[int, Path], events: Iterable[RawEvent], roots: tuple[Path, ...]) -> tuple[Hint, ...]:
    """
    `Q_OVERFLOW` is a `Rescan` of every root; a `CREATE` or `MOVED_TO` with `ISDIR` is a
    `Rescan` of that directory; anything else with a name is `Touched`. An event whose `wd`
    the table no longer holds (one queued before its `IGNORED`) is dropped.
    """


@dataclass(frozen=True, slots=True)
class Reconciliation:
    add: frozenset[Path]
    remove: frozenset[int]


def reconcile(table: frozendict[int, Path], desired: frozenset[Path], added: frozendict[Path, int]) -> Reconciliation:
    """
    The watches to drop, once `added` holds the `wd` each desired path's `add_watch`
    returned: a `wd` some desired path claimed is kept even if the table filed it under
    a path that moved.
    """


async def inotify(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
    """
    Read the fd with `add_reader` and, concurrently, reconcile the watches against each
    desired set: add first, record the returned `wd`s, then remove. Each new watch
    emits a `Rescan` of its directory.
    """
```

### The other backends

```python
async def fsevents(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
    """One recursive FSEvents stream; the callback hands batches over with `call_soon_threadsafe`."""


async def read_directory_changes(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
    """One blocking `ReadDirectoryChangesW` per root through `stream_from_blocking`, cancelled with `CancelIoEx`."""


def polling(every: timedelta) -> Backend:
    """A `Rescan` of every root on each tick: for mounts the kernel does not notify about."""

    async def backend(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
        async for _ in ticks(every):
            for root in roots:
                yield Rescan(root)

    return backend


def native() -> Backend:
    """The backend for `sys.platform`: chosen per platform, never switched to on failure."""
```

### The loop

The serial owner of the snapshot, and the one place the feedback edge is closed:

```python
async def watch(
    *roots: Path,
    prune: Prune = never,
    quiet: timedelta = timedelta(milliseconds=50),
    max_wait: timedelta = timedelta(milliseconds=1600),
    backend: Backend | None = None,
) -> AsyncIterator[frozenset[Change]]:
    """Each settled batch of changes under `roots`, after an initial snapshot."""
    backend = backend or native()
    snapshot = survey(...).entries  # the initial walk of every root
    desired = Latest(directories(snapshot))  # a latest-wins value, read as a stream
    hints = backend(roots, desired.stream())
    async for burst in debounce(hints, quiet=quiet, max_wait=max_wait):
        changes: frozenset[Change] = frozenset()
        regions = plan(snapshot, burst, roots, prune)
        while regions:
            applied = apply(snapshot, await asyncio.to_thread(survey, regions, prune))
            snapshot, changes = applied.snapshot, changes | applied.changes
            regions = unexplored(applied)
        desired.set(directories(snapshot))
        if changes:
            yield changes
```

`survey` runs off the loop with `asyncio.to_thread`,
one region set per hop, since `stat` and `scandir` block on a slow filesystem.

### A consumer that doesn't care what changed

`without-configmap` reparses the whole mount on any change,
so the batch is only a signal.
Its injected `changes` argument already takes this shape,
so the migration is its default:

```python
async def mount_changes(mount: Path) -> AsyncIterator[object]:
    async for batch in watch(mount):
        yield batch


def watch_config[T](mount: Path, parse: Callable[[Path], T], *, changes: Changes = mount_changes) -> Stream[T]:
    async def source() -> AsyncIterator[T]:
        yield parse(mount)
        async for _ in changes(mount):
            yield parse(mount)

    return source()


async with sample(watch_config(mount, Settings.from_mount)) as settings:
    ...  # settings.current() is the latest parse
```

The kubelet swaps a ConfigMap by renaming a new `..data` symlink over the old one,
which changes the symlink's inode under `lstat`,
so the snapshot reports it as modified with no ConfigMap-specific code.

### A consumer that does

Mirroring a tree acts on each change,
creating parents before children and removing children before parents:

```python
async def mirror(source: Path, target: Path, prune: Prune) -> None:
    async for batch in watch(source, prune=prune):
        for change in sorted(batch, key=lambda change: order(change)):
            destination = target / change.path.relative_to(source)
            match change.kind:
                case Kind.ADDED | Kind.MODIFIED:
                    await asyncio.to_thread(copy, change.path, destination)
                case Kind.REMOVED:
                    await asyncio.to_thread(remove, destination)
                case _ as unreachable:
                    assert_never(unreachable)
```

`without-site`'s dev server sits between the two:
today it rebuilds on any change and diffs the built files
to decide whether only stylesheets moved,
and with `Change`s in hand it could skip a rebuild
when every change is under a path the site does not read.

### Descending a layer

Each layer below `watch` is a supported interface, not an escape hatch.
A test drives the core with no backend and no kernel:

```python
def test_a_rename_is_a_removal_and_an_addition() -> None:
    before = frozendict({Path("/r/a"): Entry(inode=7, size=3, mtime_ns=11, is_dir=False)})
    observation = Observation(
        survey=frozendict({Path("/r"): Depth.LISTING}),
        entries=frozendict({Path("/r/b"): Entry(inode=7, size=3, mtime_ns=11, is_dir=False)}),
        touched=frozenset(),
    )
    assert apply(before, observation).changes == {
        Change(Path("/r/a"), Kind.REMOVED),
        Change(Path("/r/b"), Kind.ADDED),
    }
```

And a caller that wants the platform's own events (a log tailer that acts on
`CLOSE_WRITE` and nothing else) reads the Linux records directly,
with no snapshot at all:

```python
async for event in inotify_events(log_directory, mask=Mask.CLOSE_WRITE):
    ...
```

## Alternatives considered

**Recursion inside the Linux backend**, adding a watch on each `CREATE|ISDIR` it reads,
is what `notify` and `asyncinotify` do, and needs no feedback edge.
It keeps a second record of which directories exist (the `wd` table)
beside the snapshot, with `prune` applied in both,
and the two drift when a rename or an overflow is handled differently in each.
Deriving the watch set from the snapshot keeps one source of truth.

**Translating each platform's events into a common event type**
gives callers rename pairing and fewer stats,
but each backend then carries its own state machine for its own quirks,
and the contract promises what FSEvents cannot deliver reliably.

**kqueue on macOS** is in the stdlib and pollable,
but needs an fd per file, so it fails on any tree larger than the fd limit.

**Linux fanotify** with `FAN_MARK_FILESYSTEM` watches a whole filesystem with one mark,
but needs `CAP_SYS_ADMIN`.

## What it costs, and what it does not do

- An initial walk of every root, and memory proportional to the number of watched paths.
- Every burst re-stats what its hints name, where an event-translating watcher would not.
- A rename is a removal and an addition; nothing pairs them.
- A pruned subtree is still reported by FSEvents and Windows, and filtered in `plan`.
  Only on Linux does pruning save watches.
- Linux watches count against `fs.inotify.max_user_watches`;
  exceeding it is an `OSError` from `add_watch` that `watch` raises, not a silent gap.
- No automatic switch to polling: `polling` is a backend the caller chooses,
  for a mount the kernel does not notify about (a Docker volume, NFS).
- No process restarting; the `watchfiles` command stays a dev tool for `just watch` and `just blog`.

## Decisions

- The contract is settled batches of `Change`, recovered from a snapshot, on every platform.
  Backends report hints and nothing downstream reads their native events.
- The backend is an argument, defaulting to the one for `sys.platform`.
- `debounce` lives in `without-streams`, yields whole bursts, and is a prerequisite slice.
- The Linux watch set is fed back as the latest desired directory set and reconciled,
  adds before removes.

## Open questions

- The package's name. `without-watch` names its contents but is broad;
  `without-fswatch` is narrower.
- Whether `without-streams` already wants a latest-wins value with a stream view
  (the `Latest` in the loop sketch), or whether it stays private to the watcher until a second user appears.
- Whether `Touched` on a directory should be a `LISTING` on Windows,
  where every change also reports its parent as `MODIFIED`,
  or be dropped there since the child's own record arrives too.
- Whether the watched root's handle on Windows stops its parent from being renamed,
  and whether that is acceptable for a dev server.

## Slices

- [ ] `debounce` in `without-streams`: the pure `deadline`, the shell, and tests that run with no clock.
- [ ] Probe FSEvents and `ReadDirectoryChangesW` through `ctypes` on the macOS and Windows CI legs, as throwaway scripts.
- [ ] The core (`plan`, `survey`, `apply`, `unexplored`) and the `polling` backend, tested on every platform.
- [ ] The Linux backend, its pure half table-tested, and `watch` replacing watchfiles in `without-configmap`.
- [ ] The macOS and Windows backends, with per-platform coverage pragmas.
- [ ] `without-site`'s dev server on `watch`, and watchfiles dropped from both packages' dependencies.
