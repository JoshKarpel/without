# Watching files without watchfiles
Artifact: https://claude.ai/code/artifact/b35154c5-fcf8-4921-9d58-805ce82c56ff

A file watcher for the `without` family, `without-watch`:
a stream of settled batches of filesystem changes under a set of roots,
on Linux, macOS, and Windows,
built on the operating systems' own interfaces through `ctypes`,
with no compiled extension and no async framework underneath.
Beside it, `without-subprocess` runs a child process as a tree it can stop whole,
and restarts it on any stream of triggers,
and a command composes the two into watchfiles' one-liner.
Together they replace [watchfiles](https://github.com/samuelcolvin/watchfiles)
in `without-site`'s dev server
and in the `just watch` and `just blog` recipes,
and they start by adding a generic `debounce` to `without-streams`,
which the watcher composes rather than owns.
`without-configmap`, watchfiles' other user, is deleted rather than migrated,
along with `without-env`:
each is a few lines the caller writes,
and the `without-watch` guide carries the reloading one as a recipe.
This plan covers the contract, the layers, a code sketch of each
(including consumers that do and don't care what changed),
the prune predicates the watcher ships, restarting, the command, and the slices to build.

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
The paths are expected to be resolved ones (`/private/var/...` for a root under `/var`),
in the case the filesystem stores,
which the backend maps back onto the root as the caller spelled it.
So it finds the root's own resolved spelling once at start
(`fcntl` with `F_GETPATH` on the root, since `os.path.realpath` follows symlinks
but is not expected to correct case),
or a root given as `~/Projects` for `~/projects` would match no reported path.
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
or a `RENAMED_OLD_NAME`/`RENAMED_NEW_NAME` pair,
and nothing says whether the name is a file or a directory.
Where a file has both a long name and an 8.3 short name,
the record carries
[one of them, "unspecified which one"](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-file_notify_information).
On overflow the call succeeds with zero bytes,
and a parent directory reports `MODIFIED` whenever its contents change.
The call blocks, or completes through overlapped I/O.

> [!WARNING]
> Only the Linux path has been run.
> FSEvents and `ReadDirectoryChangesW` through `ctypes` are believed workable
> (ctypes takes the GIL for a callback on a foreign thread)
> but are unverified, as is FSEvents reporting resolved paths,
> which is why probing them is the first watcher slice.

## The shape

### What a consumer sees: absolute paths and net changes

A consumer of `watch` sees one type,
`Change(path, kind)` with `kind` one of `ADDED`, `REMOVED`, or `MODIFIED`,
in batches of `frozenset[Change]`.
`path` is always absolute, under the root as the caller spelled it:
`watch` makes each root absolute where it enters (`Path.absolute()`, not `resolve()`,
so a root reached through a symlink keeps its spelling),
and a backend reporting a resolved path maps it back.
The survey follows a symlink at a root itself (`stat`, where everything below it gets `lstat`),
since a root named `current` that links to `releases/v2` would otherwise be a lone symlink
with nothing under it walked or watched.
A caller never reassembles a path from a relative one and its own knowledge of the roots.
A root may be a file (`without-site`'s dev server watches `style.css` beside `content/`):
no platform watches a file well (inotify and Windows need a directory,
and an editor replaces a file by renaming over it),
so the backend watches the file's parent,
and `plan` drops hints for the parent's other children.

A batch is a set because a `Change` describes the net difference
between the tree before a burst and after it, not the history inside it.
Removing `a` then adding `b` and the reverse end in the same tree,
and FSEvents could not say which happened first anyway.
A rename is `REMOVED` for the old path and `ADDED` for the new,
a rename over an existing file is `REMOVED` for the old path and `MODIFIED` for the target,
and a swap of two files is `MODIFIED` for both, since each path's inode changed.
A consumer that needs an order to apply changes in
(parents before children, say) derives it from the paths.

### The first batch: the tree as it stands

The first batch `watch` yields is its initial snapshot, every path `ADDED`:
the net difference from an empty tree, so the contract needs no second shape for it.
It is always yielded, with no flag to turn it off.

The common consumer acts once and then again on each change
(build the docs, then rebuild on every edit),
and written as an action before the loop, that pattern loses edits.
`watch` is an async generator, so it takes no snapshot until its first `__anext__`,
which comes after the action returns.
An edit during the action, to a file the action has already read,
lands before the snapshot, so it is never a change
and the output stays stale until something else is edited.
`without-site`'s dev server has this race today:
it builds (`dev.py:297`), and only then starts pulling from `awatch` (`dev.py:301`).
With the snapshot as the first batch, the order holds by construction:
snapshot, then the action, then every edit after the snapshot reported,
which the backend's opening `Rescan` covers even before its watch is in place.

Every kind of consumer then has one loop and no separate start:

- One that rebuilds is `async for _ in watch(root): rebuild()`.
- A mirror's initial copy is the same code path as every later change,
  instead of a walk of its own that races the watcher's.
  This is the list-then-watch shape of a Kubernetes informer,
  whose existing objects arrive as adds before the first update.
- `restarting` starts the command on each trigger,
  so the first run comes from the first batch
  rather than from a run before any trigger.

A consumer that wants only later changes skips one batch (`await anext(batches)`),
which is the convenience given up for every other consumer starting correctly.
The `Change`s in the first batch can share their `Path`s with the snapshot,
so the batch is expected to cost little beyond the snapshot itself; that is unmeasured.

### Hints: what a backend says

Below that, at the layer a backend author sees,
the three platforms report different things for one edit:
FSEvents merges flags, Windows splits a rename across two records,
and inotify reports `CLOSE_WRITE` where the others report a modification.
A contract built on their events would promise what only some backends provide.

What every backend can honestly report is a **hint**,
and the two kinds differ in depth, not in what sort of path they carry:

- `Touched(path)`: this path, and nothing under it.
  Any path the platform names becomes one, file or directory,
  including a directory that was just created or moved in,
  since Windows cannot say which it is.
  Every backend reports a directory's entries by their own paths,
  so a directory's own record never needs a listing to explain it:
  a directory that turns out to be new or replaced is walked by the next pass,
  and one that is merely modified costs a single stat.
- `Rescan(path)`: everything under this path,
  for when the backend has lost track of what happened there.
  That is overflow (`Q_OVERFLOW`, `MustScanSubDirs`, a zero-byte Windows read),
  the root itself moving (`RootChanged`, or `IN_MOVE_SELF` or `IN_DELETE_SELF` on a root's `wd`),
  a new Linux watch or one rebound to a renamed directory
  (the race in [the feedback section](#feeding-back-the-desired-directories)),
  every tick of the polling backend,
  and every backend's start: each emits a `Rescan` of every root once its watch is in place,
  since `watch` takes its initial snapshot before the backend runs,
  and a change between the two would otherwise never be reported.

A hint is never the answer; the filesystem is.
Nothing about hints reaches a consumer of `watch`, so the type system need not
promise that a `Touched` path is a file: the survey stats it and finds out.

### Snapshot and diff: the platform-independent core

The watcher keeps a **snapshot** of the watched tree,
each path mapped to an `Entry` of `(inode, size, mtime_ns, is_dir)` from `lstat`.
A directory's entry keeps its inode and zeroes its size and mtime:
both move whenever an entry inside it is added or removed,
which that entry's own `Change` already reports,
and only some surveys re-stat the parent (a `LISTING` does, an `ENTRY` of a deleted file does not),
so keeping them would leave the snapshot's copy stale
and report the parent `MODIFIED` on one backend and not another for the same edit.
A settled batch of hints becomes a **survey**,
the set of paths to re-stat and subtrees to re-walk,
and the stat results become an **observation**.
`apply(snapshot, observation)` is pure:
it returns the next snapshot and the `Change`s between them.
A file the backend `Touched` counts as modified even when its stat did not move,
since a same-size write inside one `mtime_ns` tick is otherwise invisible.
A directory the diff reports as added, or as replaced (its inode changed),
is walked in full on the next pass,
which repeats until no new directory appears,
so a tree copied in all at once is seen whole.
A path two passes both report keeps one net `Change`,
measured against the snapshot the burst began with:
a directory the first pass `ADDED` is not also `MODIFIED` because the walk re-stated it.

Every spelling in the snapshot comes from the filesystem, never from a hint.
On a case-insensitive filesystem (the default on macOS and Windows)
`lstat("foo.txt")` succeeds when the file is `Foo.txt`,
so surveying a hint in its own spelling would add a second key for one file,
report it `ADDED`, and leave a phantom behind once the file is removed under its real name.
Comparing names by some rule of our own cannot fix that:
APFS also ignores Unicode normalization, NTFS folds case by a per-volume table,
Windows may name a file by its 8.3 short name (`PROGRA~1`),
and case sensitivity varies per volume and even per directory.
So the filesystem answers it.
`plan` gives a `Touched` path the snapshot already holds an `ENTRY`,
and any other path a **lookup**:
a `LISTING` of the nearest ancestor the snapshot holds, whose `scandir` supplies the spellings.
The survey stats the hinted path one component below that ancestor
and takes the listed child with the same inode as the one meant.
If the hint reaches deeper than that child, or is a `Rescan`,
the child is walked as a `TREE`,
being a directory either new or held under another spelling.
A path the filesystem no longer has matches nothing,
and the listing reports it `REMOVED` under the snapshot's own spelling.
Every created file is such a path, so a create costs a listing of its directory
where it would otherwise cost one stat.
On Linux the directory part of a hint comes from the `wd` table,
already in the snapshot's spelling, so only a created entry takes the lookup.

The snapshot is what decouples the platforms from the contract.
It answers "what is different" rather than trusting "what was reported":
Windows reporting a parent directory `MODIFIED` beside every change inside it
costs one stat of that directory and reports nothing unless the directory itself changed,
while the child's own record reports the child;
an FSEvents record with created, modified, and removed all set
yields whatever is true now;
and overflow, renames, and polling need no code of their own.

It costs a walk and memory, measured on this repository (Python 3.15, warm cache):

| Tree | Paths | Directories | Walk | Memory | Per path |
|---|---|---|---|---|---|
| Pruned of `.git`, `.venv`, and caches | 631 | 139 | 27 ms | 0.8 MB | ~1.3 KB |
| Everything | 11,925 | 1,959 | 669 ms | 18.1 MB | ~1.5 KB |

Most of each entry is its `Path` key:
a hashed `Path` caches its string, its parsed components (each a `str` of its own),
and the inputs it was built from, roughly five times the string alone.
Keyed by `str`, the same unpruned walk measured 187 ms and 4.1 MB (345 bytes per path).
The watcher keeps `Path` throughout anyway, hints and snapshot included,
so there is one path type from backend to consumer
and no backend has to reproduce the snapshot's exact spelling of a path by hand;
a leaner `Path` upstream shrinks all of it at once.
The bigger lever is pruning,
which is why `watch` prunes conventional and git-ignored paths by default.
The walk itself is not new: a recursive inotify watcher has to visit every directory
at start to place its watches, so the snapshot adds a `stat` per file and holding the result.

### Feeding back the desired directories

Linux is the one backend whose source needs state from downstream:
which directories to hold watches on.
That set is a function of the snapshot and the roots,
`directories(snapshot, roots)`, every directory the caller's `prune` keeps
and the parent of each root that is a file,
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
A rebind emits `Rescan` of the new path, as a new watch does:
until it lands, the table still files the `wd` under the old path,
so an edit inside the renamed directory after the walk that found it
arrives as a hint under a path that no longer exists and matches nothing.
Every `add_watch` passes `IN_ONLYDIR | IN_DONT_FOLLOW`,
so a directory replaced by a symlink between the walk and the reconcile
fails to watch rather than watching whatever the symlink points at.

### Polling

Some filesystems never notify:
a Docker bind mount from a macOS or Windows host, NFS and SMB shares,
and WSL's view of Windows drives under `/mnt`.
For those, `polling(every)` is a backend in its own right,
emitting `Rescan` of every root on each tick.
The snapshot core does the rest,
so the backend is a few lines over `without-streams`' `ticks`,
and it runs on every platform, which also makes it the backend the core's tests drive.

Each tick re-walks every root,
so the interval has to sit well above the walk time:
27 ms for this repository pruned,
as [measured for the snapshot](#snapshot-and-diff-the-platform-independent-core),
against watchfiles' default poll delay of 300 ms.
The interval is the caller's, per mount,
and polling is never switched to automatically,
since the watcher cannot tell a quiet filesystem from one that does not notify.

### Debounce, in `without-streams`

A burst of hints (a `git checkout`, an editor's write-rename-chmod)
should become one survey, not hundreds.
That is a time-based batching of any stream, with nothing file-specific about it,
so it is a combinator in `without-streams`:
`debounce(source, quiet=..., max_wait=..., max_items=...)` yields every item of a burst
once the source has been quiet for `quiet`,
once `max_wait` has passed since the burst began,
or once the burst holds `max_items`, whichever comes first.
watchfiles' `step=50` and `debounce=1600` are the first two.

All three bounds are required, with no defaults.
Without `max_wait`, a trickle faster than `quiet` never ends a burst,
and the burst grows for as long as the trickle lasts;
without `max_items`, its memory is bounded only by time.
Like `spool`'s `ahead`, the bound is a decision `debounce` leaves to its caller,
and `max_items` below 1 is a `ValueError`.
The watcher passes its own defaults.

The caller also chooses what a burst is collected into,
with `into` (a factory) and `add` (how one item goes in),
defaulting to a `list`.
`debounce` yields that collection itself and never touches it again,
so the caller owns it and nothing is copied.
A `set` is the right choice where items repeat and their order means nothing,
which is the watcher's case:
an editor rewriting one file a hundred times is one hint, not a hundred,
and `max_items` counts what the collection holds (`len`), so it counts distinct hints.
Hint order means nothing to the watcher because the survey asks the filesystem
what is true now.

The name follows [lodash's `debounce`](https://lodash.com/docs/4.17.15#debounce),
whose `maxWait` it also borrows.
It differs from lodash and from RxJS's `debounceTime` in one way:
those keep only the last item of a burst, and this keeps all of them,
a superset that the default `list` makes `burst[-1]` away.

Two constraints shape the implementation.
A timeout around `anext()` on the source cancels it,
and cancelling a pending `anext()` closes an async generator
(`spool` is one too, so it cannot sit in between),
so `debounce` keeps one pending `__anext__` task across timeouts,
waiting on it with `asyncio.wait(..., timeout=...)`, which does not cancel.
That keeps backpressure (nothing is pulled while a burst is being consumed)
without a queue.
And when a burst ends is a pure function of two arrival times,
so it is tested without a clock.

### Prune predicates

A `Prune` is a predicate on an absolute path and whether `lstat` found a directory there:
true means that path and everything under it is neither watched, listed, nor reported.
It applies to files as well as directories, so one predicate covers `.git` and `*.pyc`.
It is told which one it has because gitignore's directory-only patterns need to know:
`pathspec` matches `build/` against `build/x` and `build/`, but not against `build`,
so a predicate that saw only the path would leave each such directory itself unpruned,
reporting a `dist` or `mutants` directory created and removed by every build
(this repository's `.gitignore` writes most of its directories that way).
`survey` passes what it stats,
and `plan` drops a hint under a directory the snapshot holds and the predicate prunes.
Pruning is not selecting:
which changes a consumer cares about (only `*.py`, say) is a filter on the batches,
downstream of `watch`, and pruned paths cost nothing upstream of it.

The watcher ships a few, composed rather than configured:

- `named(*names)` and `matching(*patterns)`, on a path's final component
  (`fnmatch` patterns), and `any_of(*prunes)` to combine them.
- `CONVENTIONAL`: version-control and virtual-environment directories, tool caches,
  and editor temporary files, after watchfiles' `DefaultFilter` list
  with `.ruff_cache` added.
- `gitignored(*roots)`, which reads every ignore file that applies to each root,
  each scoped to its own directory.
  That is the `.gitignore` in the root and in every unpruned directory below it,
  those in its ancestors up to the repository's top level
  (since watching `packages/` is still governed by the repository's own `.gitignore`),
  the repository's `info/exclude`,
  and the user's global ignore file,
  a `global_ignore` argument that defaults to git's default location
  (`$XDG_CONFIG_HOME/git/ignore`, else `~/.config/git/ignore`).
  A global file moved by `core.excludesFile` is not found on its own:
  finding it means reading git's configuration files,
  their includes, and their conditional includes,
  which is a parser of git's own to keep in step with git.
  A user who moved it passes its path, or `None` for no global file.
  The top level is the nearest ancestor holding a `.git`,
  which in a worktree is a file naming the git directory rather than the directory itself,
  and there `info/exclude` lives in the common git directory, not the worktree's own.
  gitignore's pattern syntax is an external standard
  (negation, anchoring, directory-only patterns, `**`),
  so matching goes through [`pathspec`](https://pypi.org/project/pathspec/)'s `GitIgnoreSpec`
  rather than a hand-rolled copy.
  pathspec matches patterns but does not discover ignore files;
  that walk is ours.

The default for `watch` is both:
`CONVENTIONAL` plus `gitignored` over the roots it was given,
since a watched source tree is almost always a git repository
and what git ignores is what a developer expects a watcher to ignore too.
A root no repository holds (a ConfigMap mount) finds no ignore files
beyond the global one, and the global one's patterns are about source trees,
so it prunes nothing that matters there.
A caller opts out by passing `prune` explicitly, `prune=CONVENTIONAL` for instance.
The default is why pathspec is an ordinary dependency of the package rather than an extra:
every default `watch` uses it.
It is pure Python with no required dependencies and releases since 2013,
and the one alternative, asking git, is weighed under the alternatives.

A root the caller names is watched even when git ignores it:
watching a build's output directory is a deliberate choice that no `.gitignore` overrides.
So `gitignored` skips a root that is itself ignored, or under an ignored directory,
rather than pruning everything beneath it.

A `.gitignore` edited during a watch changes what should be pruned.
`gitignored` reads the files once, so an edit takes effect on restart;
a prune that follows edits would be derived from the snapshot,
which holds the `.gitignore` files anyway, and waits for a user who needs it.

### Restarting a process: `without-subprocess`

Restarting a command on change is mostly the problem of stopping it,
and the hard part of stopping is that a command is a tree.
`just test` and `uv run python -m integration.blog` each start children of their own,
and a signal sent to the direct child's pid alone leaves them running.
An orphaned dev server keeps its port, so the next start fails with `EADDRINUSE`.
watchfiles stops only the pid it started
(`os.kill(self.pid, SIGINT)`, then `SIGKILL`),
and this repository already met the same problem outside of watching:
the benchmark harness's server fixture notes that a `SIGTERM`
"kills it with an empty profile and leaves the server running as an orphan",
works around it by choosing the signal per command,
and waits on the exit with no timeout.

A probe on Linux and Python 3.15 shows both halves.
`sh -c 'sleep 300 & echo $!; wait'` signalled by pid exits,
and its background `sleep` stays alive;
started with `process_group=0` and stopped with `os.killpg(SIGTERM)`, the `sleep` dies with it.
With `os.killpg(SIGINT)` the shell exits and the `sleep` survives,
since a non-interactive shell starts its background jobs with `SIGINT` ignored,
and only the group's `SIGKILL` ends it.
So a stop always ends by killing the group, even when the leader exits within the grace,
since the leader's exit says nothing about the rest of its group.

Nothing about this is file-specific, so it is a package of its own, `without-subprocess`,
whose subject is the lifetime of a child process this one starts, tree and all.
The name is the stdlib's word for that subject
(`subprocess`, `asyncio.create_subprocess_exec`),
and it keeps out what a bare "process" would admit:
the current process's own concerns, such as its signal handlers or a pidfile.
It holds:

- `Stop`, a value saying how to stop a tree:
  the signal every process in it gets (`SIGINT` on POSIX, so Python runs its `finally` blocks
  and a profiler writes its profile; `CTRL_BREAK_EVENT` on Windows),
  and the `grace` to wait before killing them all.
  A shell's background job ignores `SIGINT`,
  so a command that starts one waits out the full grace on every stop,
  and a caller with such a command passes `Stop(signal=SIGTERM)`.
- `spawned(command, stop=...)`, an async context manager holding the command
  in a process group of its own,
  `process_group=0` on POSIX and `CREATE_NEW_PROCESS_GROUP`
  plus a Job Object with kill-on-close on Windows.
  On exit, cancellation included, it signals the group,
  waits for the leader's exit for at most the grace,
  kills the group whether or not the leader has exited,
  and reaps the child, so no exit path leaves a process behind.
  The stop is shielded, and a second cancellation (a second Ctrl+C) skips to the kill.
- `restarting(command, triggers, stop=..., interactive=False)`, built on `spawned`,
  which starts the command on each trigger, stopping the run in hand first,
  and yields an `Exited(returncode, stopped)` each time a run ends,
  so the caller decides what an exit means and whether to log it.
  Triggers that arrive while a run is stopping or starting collapse into one restart,
  a run that ends on its own waits for the next trigger,
  and the end of the triggers stops the run in hand and ends the stream.
  Nothing runs before the first trigger:
  a watch's first batch is one,
  and a caller whose triggers don't fire at start puts one in front
  (an async generator that yields once, then yields from the triggers).

The triggers are any `AsyncIterable`, which every `Stream` is,
so `without-subprocess` needs no stream vocabulary and depends on no other `without` package
beyond `without-async`.
A watch is one source of triggers;
a config change, a deploy signal, or a timer is another.

What a process group does not hold:
a descendant that leaves it (`setsid`, a server that daemonizes) escapes the stop on POSIX,
where a cgroup or `PR_SET_CHILD_SUBREAPER` on Linux would hold it,
and that is left for a user who meets it.
On Windows, a child can start children of its own
before it is assigned to the Job Object,
unless it is created suspended and resumed after assignment,
which `subprocess` does not expose; the Windows probe checks how wide that gap is.

A child in a process group of its own is not the terminal's foreground group,
so on POSIX it cannot read from the terminal (it stops on `SIGTTIN`),
which breaks a `breakpoint()` in a restarted server.
watchfiles does not meet this, because it leaves the child in the supervisor's process group,
which is also why it orphans the child's children.
`interactive=True` hands the terminal over the way a shell does:
when stdin is a terminal, the child's group becomes the foreground group (`tcsetpgrp`)
once it starts, and the supervisor takes the terminal back before each stop
and as soon as a run ends on its own,
ignoring `SIGTTOU` while it is in the background.
Otherwise a run that crashed would leave the foreground on a group with no members,
and a Ctrl+C while `restarting` waits for the next trigger would reach nobody.
A `breakpoint()` then prompts, and Ctrl+C reaches the child rather than the supervisor,
so a run that ends from Ctrl+C while it holds the terminal ends `restarting` too,
which is what the person pressing it meant.
The supervisor sees only the exit status,
so it reads a run killed by `SIGINT` (or exiting 130, a shell's report of one) as Ctrl+C.
A child that catches the interrupt and exits cleanly
(`integration.blog` suppresses `KeyboardInterrupt` and exits 0) looks like a run that ended on its own,
so `restarting` waits for the next trigger,
and a second Ctrl+C, now that the supervisor holds the terminal again, ends it.
It is off by default, since it makes a run's behavior depend on whether stdin is a terminal,
and it does nothing on Windows, where a child in its own process group
already reads the console and only Ctrl+C is withheld from it
(the Windows probe confirms both).

### The command: one opinionated layer

`without-watch -- <command>` is `watch` and `restarting` composed,
for the one-liner watchfiles' command gives:
it runs the command on the first batch,
and on each later batch stops the whole tree and runs it again.
`--path` (repeatable, default `.`) names the roots,
`--prune` adds prunes to the default and `--no-gitignore` drops `gitignored` from it,
`--poll 300ms` chooses the polling backend,
`--select` keeps only changes whose final component matches a pattern
(so `--select '*.py'` is watchfiles' `--filter python`),
`--grace` sets the stop's grace,
and `--interactive` hands the restarted process the terminal.

It is one opinion about how those layers fit,
and the guide says so in its first lines:
a project whose needs outgrow the flags writes its own script from the same two functions,
and the guide shows the command's own body as that script,
so the exemplar is the implementation rather than a second copy of it.
Flags are added for what most projects need, not for what one project needs:
a predicate a glob cannot say belongs in a script.

The command is parsed with `without-cli`,
so it lives in the watcher's `cli` extra, which also pulls in `without-subprocess`,
rather than making every library user install either.

The command is not told what changed,
where watchfiles sets `WATCHFILES_CHANGES` to a JSON list.
An environment variable has a size limit (`MAX_ARG_STRLEN`, 128 KiB on Linux),
so a large batch would fail the `exec`,
and a program that needs the changes is better served by `watch` as a library.
Nor does it run a Python function by dotted path in a spawned process,
watchfiles' `--target-type function`; a command covers that with `python -c`.

### The layers

```mermaid
flowchart LR
    subgraph backend["backend (per platform)"]
        L["inotify: reconcile watches, read fd"]
        M["FSEvents: one recursive stream"]
        W["ReadDirectoryChangesW: one recursive handle"]
        P["polling: ticks"]
    end
    backend -- "Hint" --> D["debounce into a set (without-streams)"]
    D -- "set[Hint]" --> S["survey: pure plan, then stat/scandir"]
    S -- "Observation" --> A["apply: pure snapshot + diff"]
    A -- "frozenset[Change]" --> C["consumer"]
    A -- "frozenset[Change] as triggers" --> R["restarting (without-subprocess)"]
    A -. "directories(snapshot)" .-> L
```

The solid edges are the stream; the dotted one is the fed-back behavior.
The command is the edge into `restarting`, with flags.

## Code sketch

A sketch of names and shapes, not finished code:
signatures are the proposal, bodies are elided where they say nothing new.

### Pre-step: `debounce` in `without-streams`

```python
def deadline(started: float, latest: float, quiet: timedelta, max_wait: timedelta) -> float:
    """When a burst that began at `started` and last grew at `latest` ends, if nothing else arrives."""
    return min(latest + quiet.total_seconds(), started + max_wait.total_seconds())


@overload
def debounce[T](
    source: Stream[T], *, quiet: timedelta, max_wait: timedelta, max_items: int
) -> AsyncIterator[list[T]]: ...
@overload
def debounce[T, B: Sized](
    source: Stream[T],
    *,
    quiet: timedelta,
    max_wait: timedelta,
    max_items: int,
    into: Callable[[], B],
    add: Callable[[B, T], object],
) -> AsyncIterator[B]: ...
async def debounce(source, *, quiet, max_wait, max_items, into=list, add=list.append, clock=time.monotonic):
    """
    Every item of each burst from `source`, collected `into` a fresh collection the
    caller then owns, once the source has been quiet for `quiet`, `max_wait` has passed
    since the burst began, or the collection holds `max_items`.
    """
    if max_items < 1:
        raise ValueError(f"max_items must be at least 1, but got {max_items}")
    iterator = aiter(source)
    pending = asyncio.ensure_future(anext(iterator))
    try:
        while True:
            burst = into()
            add(burst, await pending)  # an idle source costs nothing: no timer runs between bursts
            started = latest = clock()
            pending = asyncio.ensure_future(anext(iterator))
            while len(burst) < max_items:
                remaining = deadline(started, latest, quiet, max_wait) - clock()
                done, _ = await asyncio.wait({pending}, timeout=max(remaining, 0))
                if not done:
                    break
                add(burst, pending.result())
                latest = clock()
                pending = asyncio.ensure_future(anext(iterator))
            yield burst
    finally:
        # Await the cancelled pull, so the source's own cleanup (a backend closing its fd)
        # has run by the time `debounce` is closed, as `spool`'s `background_task` does.
        pending.cancel()
        with suppress(asyncio.CancelledError, StopAsyncIteration):
            await pending
```

The end of the source (`StopAsyncIteration` from `pending`)
flushes the burst in hand and ends the stream; the sketch elides it.

### The vocabulary

```python
class Kind(Enum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


@dataclass(frozen=True, slots=True)
class Change:
    """A difference between the tree before a burst and after it, at an absolute path."""

    path: Path
    kind: Kind


type Prune = Callable[[Path, bool], bool]
"""
True for an absolute path that, with everything under it, is neither watched nor
reported, given whether `lstat` found a directory there.
"""
```

And at the backend layer, which only a backend author sees:

```python
@dataclass(frozen=True, slots=True)
class Touched:
    """This path, and nothing under it, may have changed."""

    path: Path


@dataclass(frozen=True, slots=True)
class Rescan:
    """Something under this path changed, and the backend has lost track of what."""

    path: Path


type Hint = Touched | Rescan

type Backend = Callable[[tuple[Path, ...], Stream[frozenset[Path]]], Stream[Hint]]
"""Absolute roots and the desired directories in, hints under those roots out."""
```

### The core

```python
@dataclass(frozen=True, slots=True)
class Entry:
    """
    What `lstat` says about one path. A directory's `size` and `mtime_ns` are zero, since
    they move with every entry added or removed inside it, which that entry reports.
    """

    inode: int
    size: int
    mtime_ns: int
    is_dir: bool


type Snapshot = frozendict[Path, Entry]


class Depth(Enum):
    ENTRY = "entry"  # stat this path
    LISTING = "listing"  # stat this path and its direct children
    TREE = "tree"  # stat everything under it


@dataclass(frozen=True, slots=True)
class Survey:
    regions: frozendict[Path, Depth]
    lookups: frozendict[Path, frozenset[Path]]
    """Hinted paths the snapshot holds no key for, by the `LISTING` region that spells them."""


class Filesystem(Protocol):
    """The two calls a survey makes: `os` in production, a model with its own name rules in tests."""

    def lstat(self, path: Path) -> Entry | None: ...
    def scandir(self, path: Path) -> Iterable[tuple[str, Entry]]: ...


@dataclass(frozen=True, slots=True)
class Observation:
    """What a survey found: everything under each surveyed region, as it is now."""

    survey: Survey
    entries: frozendict[Path, Entry]
    touched: frozenset[Path]  # in the filesystem's spelling
    unwalked: frozenset[Path]  # listed children a lookup resolved to that need a walk


@dataclass(frozen=True, slots=True)
class Applied:
    snapshot: Snapshot
    changes: frozenset[Change]


def plan(snapshot: Snapshot, hints: Iterable[Hint], roots: tuple[Path, ...], prune: Prune) -> Survey:
    """
    The least survey that answers every hint.

    `Rescan` is a `TREE`. `Touched` is an `ENTRY` when the snapshot holds the path, and
    otherwise a lookup under a `LISTING` of the nearest ancestor it holds; a `Rescan` of a
    path the snapshot does not hold is a lookup whose match is then walked. Hints outside
    the roots or under a pruned path are dropped, and a region inside another region's
    `TREE` is subsumed by it.
    """


def survey(filesystem: Filesystem, regions: Survey, prune: Prune) -> Observation:
    """
    The I/O half: `lstat` and `scandir` over each region, never following a symlink, and
    each lookup resolved to the listed child whose inode matches the hinted path's.
    """


def apply(snapshot: Snapshot, observation: Observation) -> Applied:
    """
    Replace each surveyed region in the snapshot, and report what differs. A directory an
    `ENTRY` finds gone takes everything the snapshot held under it along.
    """


def unexplored(observation: Observation, applied: Applied) -> Survey:
    """
    A `TREE` for every directory the last pass added or replaced, and for every one a
    lookup left unwalked, so the next pass walks it.
    """


def merge(earlier: frozenset[Change], later: frozenset[Change]) -> frozenset[Change]:
    """
    One net `Change` per path across the passes of one burst: a path `ADDED` by an
    earlier pass stays `ADDED` when a later pass finds it modified, and one added and then
    removed within the burst is not reported.
    """


def directories(snapshot: Snapshot, roots: tuple[Path, ...]) -> frozenset[Path]:
    """Every directory the snapshot holds, and the parent of each root that is a file."""
    held = frozenset(path for path, entry in snapshot.items() if entry.is_dir)
    return held | {root.parent for root in roots if root in snapshot and root not in held}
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
    `Q_OVERFLOW` is a `Rescan` of every root, and `IN_MOVE_SELF` or `IN_DELETE_SELF` on a
    root's `wd` is a `Rescan` of that root; any other event with a name is `Touched` at
    its absolute path, a new directory included, since the survey walks one it finds.
    An event whose `wd` the table no longer holds (one queued before its `IGNORED`) is dropped.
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
    desired set: add first (`IN_ONLYDIR | IN_DONT_FOLLOW`), record the returned `wd`s,
    then remove. Each new watch, and each `wd` rebound to a new path, emits a `Rescan`
    of its directory.
    """
```

### The other backends

```python
async def fsevents(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
    """
    One recursive FSEvents stream; the callback hands batches over with
    `call_soon_threadsafe`, and each reported path is mapped back onto its root as given,
    from the root's resolved spelling found once with `F_GETPATH`. A `Rescan` of every
    root once the stream has started.
    """


async def read_directory_changes(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
    """
    One blocking `ReadDirectoryChangesW` per root through `stream_from_blocking`, cancelled
    with `CancelIoEx`, and a `Rescan` of every root once the first call is issued.
    """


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
    prune: Prune | None = None,  # None is any_of(CONVENTIONAL, gitignored(*roots))
    quiet: timedelta = timedelta(milliseconds=50),
    max_wait: timedelta = timedelta(milliseconds=1600),
    max_hints: int = 10_000,
    backend: Backend | None = None,
) -> AsyncIterator[frozenset[Change]]:
    """The tree under `roots` as one batch of additions, then each settled batch of changes, at absolute paths."""
    roots = tuple(root.absolute() for root in roots)
    if prune is None:
        prune = any_of(CONVENTIONAL, await asyncio.to_thread(gitignored, *roots))
    backend = backend or native()
    snapshot = survey(...).entries  # the initial walk of every root
    yield frozenset(Change(path, Kind.ADDED) for path in snapshot)  # the first batch, before any action on it
    desired = Latest(directories(snapshot, roots))  # a latest-wins value read as a stream, private to the watcher
    hints = backend(roots, desired.stream())  # opens with a `Rescan` of each root once its watch is in place
    async for burst in debounce(hints, quiet=quiet, max_wait=max_wait, max_items=max_hints, into=set, add=set.add):
        changes: frozenset[Change] = frozenset()
        pending = plan(snapshot, burst, roots, prune)
        while pending.regions:
            observation = await asyncio.to_thread(survey, OS, pending, prune)
            applied = apply(snapshot, observation)
            snapshot, changes = applied.snapshot, merge(changes, applied.changes)
            pending = unexplored(observation, applied)
        desired.set(directories(snapshot, roots))
        if changes:
            yield changes
```

`survey` runs off the loop with `asyncio.to_thread`,
one region set per hop, since `stat` and `scandir` block on a slow filesystem.

### Prunes

```python
def named(*names: str) -> Prune:
    wanted = frozenset(names)
    return lambda path, is_dir: path.name in wanted


def matching(*patterns: str) -> Prune:
    return lambda path, is_dir: any(fnmatch(path.name, pattern) for pattern in patterns)


def any_of(*prunes: Prune) -> Prune:
    return lambda path, is_dir: any(prune(path, is_dir) for prune in prunes)


CONVENTIONAL = any_of(
    named(".git", ".hg", ".svn", ".venv", ".tox", "node_modules", "__pycache__", ".idea"),
    named(".mypy_cache", ".pytest_cache", ".ruff_cache", ".hypothesis"),
    matching("*.py[cod]", ".*.sw?", "*~", ".#*", ".DS_Store", "flycheck_*", "*.___jb_???___"),
)


def gitignored(*roots: Path, global_ignore: Path | None = GIT_DEFAULT_GLOBAL_IGNORE) -> Prune:
    """
    True for a path some ignore file applying to its root ignores: a `.gitignore` in the
    root, below it, or in an ancestor up to the repository's top level, the repository's
    `info/exclude`, or `global_ignore`. Each file's patterns are scoped to its own
    directory and matched by `pathspec.GitIgnoreSpec`, a directory matched with a
    trailing `/` so that a directory-only pattern (`build/`) prunes the directory itself.

    The files are read here, once, so the returned predicate does no I/O and an edit
    takes effect on restart. A root git ignores is skipped rather than pruned whole.
    """
```

### A consumer that doesn't care what changed

Config reloaded from a mounted directory reparses the whole mount on any change,
so the batch is only a signal.
This is all `without-configmap` did,
so the package is deleted and the guide carries the recipe in its place:

```python
async def mounted_config[T](mount: Path, parse: Callable[[Path], T]) -> AsyncIterator[T]:
    async for _ in watch(mount):  # the first batch is the mount as it stands
        yield parse(mount)


async with sample(mounted_config(mount, Settings.from_mount)) as settings:
    ...  # settings.current() is the latest parse
```

`parse` is the caller's: the file format, the YAML library,
and the settings model were choices `without-configmap` made for them.
The kubelet swaps a ConfigMap by renaming a new `..data` symlink over the old one,
which changes the symlink's inode under `lstat`,
so the snapshot reports it as modified with no ConfigMap-specific code.
That is why the recipe watches the directory rather than the file,
the one fact the package knew that the caller might not,
and the guide states it beside the recipe.

`without-env` goes with it.
Its `EnvContext` holds a settings value parsed once and returns it from `current()`,
and since `Context` is a `Protocol`,
a caller who needs a constant one writes the same few lines,
or passes the settings value itself to code that never needed a `Context`.

### A consumer that does

Mirroring a tree acts on each change.
The paths are absolute, so the target path is one `relative_to` away,
and the order comes from the paths: every removal before any creation, removals
deepest first, creations shallowest first.
A `MODIFIED` path may have changed type (a file replaced by a directory, or the reverse),
which no `Change` says, so `replace` clears whatever the destination holds before copying.

```python
def order(change: Change) -> tuple[bool, int]:
    """Removals first and deepest first, then everything else shallowest first."""
    depth = len(change.path.parts)
    return (change.kind is not Kind.REMOVED, depth if change.kind is not Kind.REMOVED else -depth)


async def mirror(source: Path, target: Path, prune: Prune) -> None:
    async for batch in watch(source, prune=prune):
        for change in sorted(batch, key=order):
            destination = target / change.path.relative_to(source.absolute())
            match change.kind:
                case Kind.ADDED | Kind.MODIFIED:
                    await asyncio.to_thread(replace, change.path, destination)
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

### Restarting

`without-subprocess`:

```python
@dataclass(frozen=True, slots=True)
class Stop:
    """How to stop a process tree: what every process in it is sent, and how long to wait before killing them."""

    signal: int = DEFAULT_SIGNAL  # SIGINT on POSIX, CTRL_BREAK_EVENT on Windows
    grace: timedelta = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class Exited:
    returncode: int
    stopped: bool  # true when it was stopped for a trigger, false when it ended on its own


@asynccontextmanager
async def spawned(command: Sequence[str], *, stop: Stop = Stop()) -> AsyncIterator[asyncio.subprocess.Process]:
    """`command` in a process group of its own, the whole group stopped on exit, cancellation included."""


async def restarting(
    command: Sequence[str],
    triggers: AsyncIterable[object],
    *,
    stop: Stop = Stop(),
    interactive: bool = False,  # hand each run the terminal's foreground, on POSIX when stdin is a terminal
) -> AsyncIterator[Exited]:
    """Start `command` on each trigger, stopping the run in hand first, and report how each run ended."""
```

The benchmark harness's server fixture becomes a `spawned` with the signal Tachyon needs,
and its wait gains the grace it lacks:

```python
async with spawned(command, stop=Stop(signal=signal.SIGINT, grace=timedelta(seconds=30))) as server:
    await _await_ready(f"http://{host}:{port}{_READINESS_PATH}")
    yield server
```

### The command, and the script it stands for

The guide's build-your-own script, which is also the command's body without its flags:

```python
async def main() -> None:
    batches = watch(Path("packages"))
    python = (batch async for batch in batches if any(change.path.suffix == ".py" for change in batch))
    async for exited in restarting([sys.executable, "-m", "integration.blog"], python):
        if not exited.stopped:
            print(f"exited with {exited.returncode}; waiting for a change")


asyncio.run(main())
```

```text
$ without-watch --path packages/ --select '*.py' -- python -m integration.blog
$ without-watch --path /mnt/shared --poll 300ms -- just test
```

### Descending a layer

Each layer below `watch` is a supported interface, not an escape hatch.
A test drives the core with no backend and no kernel:

```python
def test_a_rename_is_a_removal_and_an_addition() -> None:
    root = Entry(inode=2, size=64, mtime_ns=5, is_dir=True)
    file = Entry(inode=7, size=3, mtime_ns=11, is_dir=False)
    before = frozendict({Path("/r"): root, Path("/r/a"): file})
    observation = Observation(
        survey=Survey(
            regions=frozendict({Path("/r"): Depth.LISTING}),
            lookups=frozendict({Path("/r"): frozenset({Path("/r/b")})}),
        ),
        entries=frozendict({Path("/r"): root, Path("/r/b"): file}),
        touched=frozenset({Path("/r/b")}),
        unwalked=frozenset(),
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

## Testing

The question to answer is whether the snapshot converges on the filesystem
for anything a backend may honestly report.
Its bugs live in interleavings
(a rename into a directory still being created,
a case-only rename in the same burst as a deletion)
that nobody writes as an example,
so the core is tested with properties over generated trees and edits.
Hypothesis is already a dev dependency of the workspace.

**The core, against a model filesystem, on every platform.**
`survey` takes its `Filesystem` as an argument,
so the tests pass an in-memory model:
a tree of names with inodes, sizes, and mtimes,
and a parameter for when two names are the same
(exactly equal, equal ignoring case, equal ignoring case and Unicode normalization,
and a short-name alias beside each long name).
A case-insensitive tree is then tested on the Linux leg as thoroughly as anywhere.
Each example generates a tree and a sequence of bursts of edits:
create, a write that moves the mtime and one that does not, delete,
rename a file or a directory, a rename that changes only case,
replace a file with a directory, `mkdir -p` then a write inside, remove a subtree,
move a subtree in from outside the roots or out of them, and edit a pruned path.
For each burst it generates the hints a backend may honestly report:
every changed path `Touched` in some spelling the model treats as the same,
or under a `Rescan` of an ancestor in any such spelling (an overflow),
or inside a directory the burst created, which the core walks unasked,
with duplicates, spurious hints, and a parent's hint beside its child's mixed in.
After `plan`, `survey`, `apply`, and `unexplored` run to quiescence on each burst:

- The snapshot equals a fresh walk of the model: no phantoms, and every spelling the walk's.
- `ADDED` and `REMOVED` are exactly the net difference between fresh walks before and after the burst.
- `MODIFIED` includes every modification in that net difference,
  and nothing beyond it except files a hint touched.
- `directories(snapshot, roots)` equals the walk's directories (with each file root's parent),
  the set the Linux backend reconciles its watches toward.

The first batch is `ADDED` for exactly a fresh walk of the initial tree.

That hint generator is the contract between the backends and the core, written as code:
a backend is correct when what it emits stays inside it,
and the core is correct when it converges for anything inside it.
Shrinking turns a failure into the smallest tree and burst that breaks it.
The properties have to be shown able to fail:
run against a `plan` that gives every `Touched` path an `ENTRY`,
the case-insensitive model has to produce the phantom described above.

**The Linux backend's pure half.**
`to_hints` and `reconcile` run against a model of the `wd` table
through generated renames, deletions, and new directories.
After reconciling, the table holds exactly the desired directories,
a renamed directory keeps its `wd`,
and every event becomes hints inside the contract.

**The whole watcher, against the real filesystem, on each CI leg.**
A Hypothesis state machine (`RuleBasedStateMachine`) performs the same edits
in a temporary directory that `watch` is watching,
through the native backend and again through `polling`.
Its invariant folds every `Change` seen so far, from the first batch on, into a set of paths,
so it needs no walk of its own to start from,
and waits, on the next batch and under a deadline rather than a sleep,
until that set equals a fresh walk.
Temporary directories on macOS and Windows are case-insensitive by default,
so there the case-only renames and other spellings run against the real platform,
and the macOS one sits under `/var`, which exercises the root's resolved spelling.
Each example costs real events and a settle,
so the machine runs few examples per CI run and the model carries the breadth.

**Mutation testing.**
The core is pure, so `just mutate without-watch` runs it against the model's properties,
and a mutant that survives there is a hole in the generator or the properties.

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

**Asking git what it ignores** (`git check-ignore --stdin`, or `git ls-files --ignored`)
would match git exactly, including a global ignore file moved by `core.excludesFile`,
but needs git installed, a repository around the root, and a process to talk to.

**Keying the snapshot by a case-folded name** would make two spellings one key,
but encodes one rule for every filesystem when each has its own
(normalization on APFS, a per-volume table on NTFS, short names, case-sensitive volumes),
and is wrong for a case-sensitive directory holding both `a` and `A`.

**Asking the platform for each hint's real spelling**
(`os.path.realpath` on Windows, `F_GETPATH` on macOS) costs an open per hint,
and has no answer for a removed path,
which is the one whose spelling the snapshot needs in order to drop it.

**kqueue on macOS** is in the stdlib and pollable,
but needs an fd per file, so it fails on any tree larger than the fd limit.

**Linux fanotify** with `FAN_MARK_FILESYSTEM` watches a whole filesystem with one mark,
but needs `CAP_SYS_ADMIN`.

**A flag to skip the first batch** (`initial=False`) costs one `if` around one `yield`,
and saves naming the iterator to `await anext` it before the loop.
But the consumer likeliest to reach for it acts on the tree first,
`build()` and then `async for _ in watch(root, initial=False): build()`,
which is the race the first batch exists to close, made a one-liner that looks correct.
The consumer that truly wants only later changes (a notifier logging each one)
is the one the flag would help, and it pays one line without it.
Leaving the flag out keeps the racy shape the awkward one.
If skipping proves common, the fix is a general stream operator in `without-streams`,
a `drop(1, watch(root))` that inlines in the loop and names the discarded state where it is dropped,
rather than a parameter on `watch`;
`without-streams` has few itertools-style operators yet,
and this one waits for a second consumer that needs it.

## What it costs, and what it does not do

- An initial walk of every root, and about 1.3 to 1.5 KB of memory per watched path
  as measured above.
- A first batch as large as the tree,
  which a consumer that wants only later changes reads and drops.
- Every burst re-stats what its hints name, where an event-translating watcher would not,
  and a path the snapshot does not hold (every created file) costs a listing of its directory.
- A rename is a removal and an addition; nothing pairs them.
- A pruned subtree is still reported by FSEvents and Windows, and filtered in `plan`.
  Only on Linux does pruning save watches.
- Linux watches count against `fs.inotify.max_user_watches`;
  exceeding it is an `OSError` from `add_watch` that `watch` raises, not a silent gap.
- No automatic switch to polling: `polling` is a backend the caller chooses,
  for a mount the kernel does not notify about (a Docker volume, NFS).
- The command does not tell the process what changed,
  and does not run Python functions by dotted path.
- On Windows, the open handle on a watched root is expected to stop its parent directories
  being renamed or deleted while the watch runs, as an open file inside them would.
  For a dev server watching its own project that is acceptable, and the Windows probe confirms it.
- A descendant that leaves its process group escapes a stop on POSIX,
  and without `interactive` a restarted process cannot read from the terminal.

## Decisions

- The watcher is `without-watch`, which is also its command's name,
  and its guide states the membership rule (watching filesystem paths)
  that keeps a watch of anything else out.
  The process-tree package is `without-subprocess`.
- A consumer sees `frozenset[Change]` per settled batch, at absolute paths
  spelled under the roots as given, describing net differences rather than history.
- The first batch is always the initial snapshot as `ADDED`, with no flag,
  so acting on the tree and then on each change is one loop with no race at its start.
- Backends report hints, which differ in depth (`Touched`, `Rescan`) and stay at the backend layer.
- The backend is an argument, defaulting to the one for `sys.platform`.
- `debounce` lives in `without-streams`, requires all three of its bounds,
  and yields a caller-chosen collection it hands over without copying.
  The watcher collects hints into a `set`, and holds at most `max_hints=10_000` of them per burst.
  A distinct hint measured about 1.1 KB (11 MB for 10,000, mostly its `Path`),
  and this repository tracks 497 files, so a branch switch touching every one fits twenty times over.
  A burst past the bound costs an extra batch, not a lost change.
- A `Touched` hint the snapshot holds is one stat (`ENTRY`),
  and one it does not hold is looked up in a `LISTING` of its nearest held ancestor,
  matched by inode, so every spelling in the snapshot is the filesystem's.
  Only `Rescan`, a directory found new or replaced, or one a lookup reached past
  walks a subtree (`TREE`).
- The core is tested with Hypothesis properties against a model filesystem
  whose name rules are a parameter,
  and the whole watcher with a state machine against the real filesystem on each CI leg.
- The `Latest` value on the feedback edge stays private to `without-watch`
  until a second user wants a latest-wins value with a stream view.
- The Linux watch set is fed back as the latest desired directory set and reconciled,
  adds before removes, with a `Rescan` for each watch added or rebound.
- Every backend opens with a `Rescan` of each root once its watch is in place.
- A `Prune` is told whether its path is a directory, so gitignore's directory-only patterns
  prune the directory itself.
- A stop always ends by killing the group, since a shell's background jobs ignore `SIGINT`
  and can outlive the leader.
- `watch` prunes `CONVENTIONAL` and `gitignored` paths by default,
  and a root the caller names is watched even when git ignores it.
  gitignore matching uses `pathspec`, an ordinary dependency.
  The global ignore file is an argument defaulting to git's default location,
  rather than read from `core.excludesFile` in git's configuration.
- Polling is a backend the caller chooses, per mount, with no automatic switch to it.
- Restarting lives in `without-subprocess`, a package of its own whose triggers are any async iterable,
  and which neither the watcher nor the streams depend on.
  It starts the command on each trigger, nothing before the first,
  and stops it as a process group, with a `Stop` value the caller can change.
  `interactive=True` (`--interactive` on the command) hands each run the terminal's foreground on POSIX,
  off by default.
- The command is one opinionated composition of `watch` and `restarting`,
  parsed with `without-cli` behind the watcher's `cli` extra,
  and its guide leads with writing your own from the same two functions.
- `without-configmap` and `without-env` are deleted, not migrated.
  Each is a thin wrapper over choices the caller should make
  (pydantic-settings, PyYAML, a file layout),
  and over `watch` the reloading one is a few lines,
  so the `without-watch` guide carries it as a recipe
  and the integration toys write their own config sources.
  They stop receiving lockstep releases, and their published versions stay installable.

## Open questions

- **Can the first batch come from the backend's opening `Rescan`?**
  If `watch` started from an empty snapshot,
  the `Rescan` of each root every backend opens with would produce the first batch,
  and the separate initial walk would go.
  On FSEvents, Windows, and polling that is one walk instead of two.
  On Linux the watch set comes from the snapshot,
  so startup would converge over several passes as watches are added,
  each new one with a `Rescan` of its own.
  The Linux slice measures startup walks both ways on this repository and decides.

## Slices

- [ ] `debounce` in `without-streams`: the pure `deadline`, the shell with its three bounds and its collection, and tests that run with no clock.
- [ ] Probe FSEvents (including the paths it reports, their case, and `F_GETPATH` on a root spelled in another case), `ReadDirectoryChangesW` (including whether its handle stops a parent's rename, and whether a record names a file in another case or by its short name), and a Job Object (including console reads and Ctrl+C in a new process group) through `ctypes` on the macOS and Windows CI legs, as throwaway scripts.
- [ ] The core (`plan`, `survey`, `apply`, `unexplored`), the model filesystem with its properties, the prunes, and the `polling` backend, tested on every platform.
- [ ] The Linux backend, its pure half table-tested and property-tested against a model `wd` table, the real-filesystem state machine, `watch` itself with its first batch, and the open question on where that batch comes from settled by measurement.
- [ ] Delete `without-configmap` and `without-env`: the mounted-config recipe and the directory-not-file note in the `without-watch` guide, the integration toys (`pool_reload`, both transform shells) on their own config sources, every reference to either package removed, and a CHANGELOG entry.
- [ ] The macOS and Windows backends under the same state machine, with per-platform coverage pragmas.
- [ ] `without-site`'s dev server on `watch`, building on every batch from the first so an edit during the first build is seen, and watchfiles dropped from its dependencies.
- [ ] `gitignored`, with `pathspec` as a dependency.
- [ ] `without-subprocess` (`Stop`, `spawned`, `restarting`), tested on every platform, with the benchmark harness's server fixture moved onto `spawned`.
- [ ] The command, `just watch` and `just blog` moved onto it, and watchfiles dropped from the workspace.
