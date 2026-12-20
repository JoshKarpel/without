# without-watch

A file watcher: a stream of settled batches of filesystem changes under a set of roots,
on Linux, macOS, and Windows,
built on the operating systems' own interfaces through `ctypes`,
with no compiled extension and no async framework underneath.
The design is in
[`plans/file-watching.md`](https://github.com/JoshKarpel/without/blob/main/plans/file-watching.md),
and the [`without_watch` API reference](reference.md) lists what the package exports.

This page starts with `watch`, the loop most consumers want,
then descends: the platform-independent core
that turns a burst of reports from a platform into a set of `Change`s,
the prunes, the backends, and what a backend has to report for the core to come out right.

## Watching a tree

`watch(*roots)` is an async generator of `frozenset[Change]` batches.
Its first batch is the tree as it stands, every path `ADDED`,
and each later batch is what changed in one settled burst:

```python
from pathlib import Path

from without_watch import watch

async for batch in watch(Path("docs"), Path("style.css")):
    build()
```

The first batch is taken on the first `__anext__`, before `build` runs,
so an edit made while `build` is running is in the next batch
whether or not `build` had already read that file.
Acting on the tree and then on each change is one loop with no race at its start.
A consumer that wants only later changes skips one batch (`await anext(batches)`).

A root may be a directory or a file, and is made absolute with `Path.absolute()`,
so one reached through a symlink keeps its spelling in every `Change`.
A root that does not exist raises `FileNotFoundError` before the first batch.
Hints from the backend are collected until none has arrived for `quiet` (50 ms),
`max_wait` (1.6 s) has passed since the first, or `max_hints` distinct hints are held,
and a burst that changes nothing yields no batch.
`prune` keeps paths out of the watch, `CONVENTIONAL` by default (see [Prunes](#prunes)).
Closing the generator (`await batches.aclose()`, or leaving the `async for`) stops the backend
and releases its watches.

The backend is `native()` by default: inotify on Linux.
Elsewhere, and on a filesystem that never notifies, pass `backend=polling(every)`.

### Reloading config from a mounted directory

A consumer that reparses everything on any change uses a batch only as a signal.
Config mounted as a directory (a Kubernetes ConfigMap or Secret) is the usual case,
and the whole source is a few lines,
with `without_streams.sample` keeping the latest parse as a `Context`:

```python
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from without_streams import sample
from without_watch import watch


async def mounted[T](mount: Path, parse: Callable[[Path], T]) -> AsyncIterator[T]:
    async for _ in watch(mount):  # the first batch is the mount as it stands
        yield parse(mount)


async with sample(mounted(Path("/etc/config"), parse_settings)) as settings:
    settings.current()  # the latest parse, without blocking
```

`parse_settings` is yours: the file format, the parser, and the settings model.
A parse that raises ends the stream, so a reload that fails validation is never served.

Watch the mount directory, not a file in it.
The kubelet writes each version of the files into a timestamped directory,
points a `..data` symlink at it,
and gives each key a symlink through `..data` (`config.yaml -> ..data/config.yaml`).
An update renames a fresh `..data` over the old one,
so the per-key symlink a file watch would hold never changes,
while the watched directory reports `..data` as `MODIFIED`
(its inode and modification time are new under `lstat`).

## Changes are differences, not events

A consumer sees `Change(path, kind)` values,
each a difference between the tree before a burst and after it,
at an absolute path spelled under the root as the caller gave it:

- `ADDED` and `REMOVED` for a path that appeared or disappeared.
  A rename is one of each; nothing pairs them.
- `MODIFIED` for a path whose `lstat` moved,
  whose inode changed (an editor saving by renaming over the file, a file replaced by a directory),
  or a file a platform reported written even though its stat did not move,
  since a same-size write inside one `mtime_ns` tick is otherwise invisible.
- Nothing for a path added and removed within one burst.

A directory is never `MODIFIED` because something inside it changed:
that entry's own `Change` reports it.

## How the core finds them

The core holds a `Snapshot` of the watched tree,
each path mapped to an `Entry` of what `lstat` said about it.
A platform's reports become hints:
`Touched(path)` for a path that may have changed, and nothing under it,
and `Rescan(path)` for a subtree the platform lost track of
(an overflow, a watch just placed, a polling tick).
`converge(filesystem, snapshot, hints, roots, prune)` asks the filesystem what is true at each hinted path
and returns the next snapshot with the burst's net changes:

```python
from pathlib import Path

from without_watch import EMPTY, LOCAL, Rescan, Touched, converge, nothing

roots = (Path("/srv/site").absolute(),)
initial = converge(LOCAL, EMPTY, [Rescan(root) for root in roots], roots, nothing)
later = converge(LOCAL, initial.snapshot, [Touched(roots[0] / "index.md")], roots, nothing)
```

`initial.changes` is each root and every path under it as `ADDED`,
and `later.changes` is whatever differs at `index.md` now.
The calls block on `stat` and `scandir`, so async code runs them with `asyncio.to_thread`.

Under `converge`, `plan`, `apply`, `unexplored`, and `merge` are pure,
and `observe` does the I/O through the `Filesystem` it is handed,
so the whole core runs against an in-memory model in the tests,
with case-insensitive, normalization-insensitive, and short-name rules
exercised on every platform.

Every spelling in the snapshot comes from the filesystem, never from a hint.
On a case-insensitive filesystem `lstat("foo.txt")` succeeds when the file is `Foo.txt`,
so a hinted path the snapshot does not hold is looked up in a listing of its nearest held ancestor
and matched by inode,
and a directory a hint reaches into is walked from the spelling that listing supplied.

## Prunes

A `Prune` is a predicate on an absolute path and whether `lstat` found a directory there:
true keeps that path, and everything under it, out of the snapshot and out of every batch.
It is told which it has so that a directory-only pattern can prune the directory itself.
The core asks it only of spellings a stat or a listing supplied,
never of a hint's, which may be spelled differently.

The package ships `named(*names)` and `matching(*patterns)`
on a path's final component (case-sensitive `fnmatch` patterns on every platform),
`any_of(*prunes)` to combine them, `nothing`,
and `CONVENTIONAL`, which prunes version-control and virtual-environment directories,
tool caches, and editor temporary files.
Pruning decides what is never looked at;
which changes a consumer cares about (only `*.py`, say) is a filter on the batches.

## Polling

`polling(every)` is the backend for a filesystem that never notifies:
a Docker bind mount from a macOS or Windows host, NFS and SMB shares,
WSL's view of Windows drives.
Each tick is a `Rescan` of every root, the first at once,
so `every` has to sit well above the time one walk of the tree takes.
Nothing switches to it on its own, since a quiet filesystem and one that does not notify look the same:
choose it per mount.

## The Linux backend

inotify does not recurse: each directory needs a watch of its own.
Which directories to watch is the snapshot's to say,
so `watch` hands the backend the latest set of directories after every burst
(`directories(snapshot, roots)`, with each file root's directory),
and the backend reconciles its watches against it.
Each watch it adds is a `Rescan` of its directory,
so anything created there before the watch existed is found by the listing.
A directory renamed within the tree keeps its watch,
rebound to the new path rather than removed with the old one.

Each watch counts against `fs.inotify.max_user_watches`,
and a watch that cannot be added for any reason but its directory having gone
(that limit, or a directory the process cannot read) ends the stream with the `OSError`,
rather than leaving a directory silently unwatched.
Pruning saves watches, which is one reason `watch` prunes by default.

## Writing a backend

A `Backend` takes the absolute roots and a stream of the directories the watcher wants watches on
(which only a backend that does not recurse on its own reads),
and returns a stream of hints.
Two rules keep the core's answer right:

- It MUST open with a `Rescan` of each root once its watch is in place,
  since the snapshot it starts from was taken before it ran.
- A path that came into existence (created, or the new name of a rename)
  MUST be `Touched` at least once in the spelling the filesystem stores.
  Any other hint MAY use any spelling the filesystem treats as the same.
  After a case-only rename of `a` to `A`,
  a hint spelled `a` names the held path, whose stat still succeeds,
  so only `A` tells the core a new name exists.

Anything more is harmless: duplicate hints, a parent beside its child,
or a hint for a path that did not change costs a stat and reports nothing.

## Limits

- On Windows, `WindowsPath` compares and hashes case-insensitively,
  so the snapshot cannot hold `a` beside `A`,
  and a case-only rename reports no `Change`.
- A directory the watcher cannot read raises `PermissionError`
  rather than being held as empty, which would never report what it holds.
  Prune it.
- On Linux, a root removed while watched reports its removal
  and is not watched again if it comes back, since nothing above it is watched.
