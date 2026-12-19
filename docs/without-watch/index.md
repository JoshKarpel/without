# without-watch

A file watcher: a stream of settled batches of filesystem changes under a set of roots,
on Linux, macOS, and Windows,
built on the operating systems' own interfaces through `ctypes`,
with no compiled extension and no async framework underneath.
The design is in
[`plans/file-watching.md`](https://github.com/JoshKarpel/without/blob/main/plans/file-watching.md),
and the [`without_watch` API reference](reference.md) lists what the package exports.

This page covers the platform-independent core, the prunes, and the polling backend:
how a burst of reports from a platform becomes a set of `Change`s,
and what a backend has to report for that to come out right.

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
