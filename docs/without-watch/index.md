# without-watch

`without-watch` watches files and directories,
and yields each settled burst of changes as one batch.
It runs on Linux, macOS, and Windows.
It calls the operating systems' own interfaces through `ctypes`,
so it needs no compiled extension and no async framework.

This page starts with what most readers want:
the `watch` loop, and the `without-watch` command,
which reruns a command on each change.
It then covers what a change is, which paths are left out,
and how each platform's backend works, down to writing your own.
The [`without_watch` API reference](reference.md)
lists every name the package exports, and
[`plans/file-watching.md`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/plans/file-watching.md)
records the design and the packages it was chosen over.

## Watching a tree

To act on a tree and then on every change to it,
loop over `watch(*roots)`, an async generator of `frozenset[Change]` batches:

```python
from pathlib import Path

from without_watch import watch

async for batch in watch(Path("docs"), Path("style.css")):
    build()
```

The first batch is the tree as it stands, with every path `ADDED`.
Each later batch is what changed in one settled burst.
`watch` takes the first batch before `build` first runs,
so an edit made while `build` is running is in the next batch,
whether or not `build` had already read that file.
If you want only later changes, skip one batch with `await anext(batches)`.

A root may be a directory or a file.
`watch` makes it absolute with `Path.absolute()`,
so a root reached through a symlink keeps that spelling in every `Change`.
A root that doesn't exist raises `FileNotFoundError` before the first batch.

A burst ends at whichever of these comes first:

- Nothing has been reported for `quiet` (100 ms).
- `max_wait` (2 s) has passed since the burst's first report.
- The burst holds `max_hints` (10,000) distinct reports.

A burst that turns out to have changed nothing yields no batch.

`prune` keeps paths out of the watch.
By default it leaves out `CONVENTIONAL` and whatever git ignores
under the roots (see [Prunes](#prunes)).

The backend is `native()` by default:
inotify on Linux, FSEvents on macOS, and `ReadDirectoryChangesW` on Windows.
On a filesystem that sends no notifications,
pass `backend=polling(every)` (see [Polling](#polling)).

To stop the backend and release its watches,
close the generator with `await batches.aclose()`.

### Waking on a change, or after a time limit

To act on each change, and at least every 30 seconds regardless,
keep the watch in a task of its own and put the timeout around an `asyncio.Event`:

```python
import asyncio
from contextlib import suppress
from pathlib import Path

from without_async import background_task
from without_watch import watch


async def set_on_change(changed: asyncio.Event, root: Path) -> None:
    async for _ in watch(root):
        changed.set()


async def refresh_forever(root: Path) -> None:
    changed = asyncio.Event()
    async with background_task(set_on_change(changed, root)) as watching:
        while not watching.done():
            with suppress(TimeoutError):
                async with asyncio.timeout(30):
                    await changed.wait()
            changed.clear()
            refresh()
```

`changed` stays set until you clear it,
so a change made while `refresh` is running wakes the next wait at once.
If the watch fails, the loop ends within 30 seconds,
and `background_task` raises the watch's error.

A timeout around `anext(batches)` ends the watch instead.
The timeout cancels the `anext`, and cancelling an async generator finishes it,
so the next `anext(batches)` raises `StopAsyncIteration`
even if something has changed.

### Following one file

To follow one file, watch the directory it is in:

```python
from pathlib import Path

from without_watch import subdirectories, watch

path = Path.home() / ".settings.toml"
async for batch in watch(path.parent, prune=subdirectories):
    if any(change.path == path.absolute() for change in batch):
        reload(path)
```

Watching the directory also reports the file being created,
where a root that doesn't exist raises.
`subdirectories` prunes every directory below the root,
so `watch` doesn't walk the rest of the home directory.
It replaces the default prune, so a file that git ignores is followed too,
as settings and secrets often are.

On macOS and Windows the platform still reports changes in the pruned directories.
A burst of those reports costs one listing of the root, and yields no batch.

The example doesn't cover two cases:

- The directory has to exist when the watch starts,
  and on Linux it isn't watched again if it is removed and comes back.
- If the file is a symlink, a write to its target isn't reported.
  Watch the target's directory as a second root.

### Choosing `quiet` and `max_wait`

One action on disk, such as an editor's save or a `git checkout`,
arrives as a burst of reports.
If the burst is split, you handle a half-written tree and then handle it again.
For the command, that means a restart in the middle of a checkout.
So `quiet` has to be longer than the longest gap inside one action,
and `max_wait` longer than the longest action worth keeping whole.
In the other direction, every batch waits out `quiet`,
and a stream of writes that never pauses waits out `max_wait`.

The defaults come from timing the raw reports of real bursts on each backend,
on the GitHub-hosted CI runners
(whose disks are slower than a developer's machine) and on a Linux VM:

| Burst | Largest gap inside it | Longest burst |
|---|---|---|
| A write-and-rename save | under 1 ms (12 ms once on macOS) | 12 ms |
| `git checkout` of 16 files | 16 ms (macOS), 9 ms (Windows and Linux) | 42 ms |
| `git checkout` of 400 files | 48 ms (macOS), 33 ms (Windows), 8 ms (Linux) | 0.7 s (macOS) |

- `quiet` is 100 ms, twice the largest gap seen.
  That is too short a delay to notice before a rebuild or a restart.
- `max_wait` is 2 s, about three times the longest burst.
  At the macOS runner's speed,
  that keeps a checkout of roughly a thousand files whole.

On macOS, FSEvents delivers a burst's first report at once
and gathers the rest for 10 ms.
That puts a 10 ms gap inside every burst,
so a `quiet` near 10 ms would split most bursts in two.

### Reloading config from a mounted directory

If you reparse everything on any change, a batch is only a signal.
Config mounted as a directory, such as a Kubernetes ConfigMap or Secret,
is the usual case.
`without_streams.sample` keeps the latest parse as a `Context`:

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
If a parse raises, the stream ends,
so a reload that fails validation is never served.

Watch the mount directory, not a file in it.
The kubelet writes each version of the files into a timestamped directory
and points a `..data` symlink at it.
Each key is a symlink through `..data` (`config.yaml -> ..data/config.yaml`).
An update renames a fresh `..data` over the old one.
The key's own symlink never changes, so a watch on it would report nothing.
A watch on the directory reports `..data` as `MODIFIED`,
because its inode and modification time are new.

## Rerunning a command: `without-watch`

To use the `without-watch` command, install `without-watch[cli]`.
Without the `cli` extra, the command exits with 1 and names the extra to install.

The command runs another command once at the start.
On each later batch it stops that command's whole process tree
and runs it again:

```console
$ without-watch --path packages/ --select '*.py' -- python -m integration.blog
$ without-watch --path /mnt/shared --poll 300ms -- just test
```

These flags decide what is watched and which changes cause a restart:

- `--path` names a root.
  Repeat it for several; without it, the root is the working directory.
- `--prune` leaves out paths whose final component matches an `fnmatch` glob,
  in addition to the default prune.
- `--no-gitignore` watches what git ignores too.
- `--select` restarts only for a change whose final component matches a glob.
  The first run starts whatever the first batch holds.
- `--poll` uses the polling backend at this interval.
  It refuses an interval at or below `quiet`,
  which would make every batch wait out `max_wait` (see [Polling](#polling)).

These flags decide how each run is handled:

- `--grace` is how long a stopped run gets before it is killed.
- `--interactive` hands each run
  [the terminal](../without-subprocess/index.md#handing-a-run-the-terminal).

### How the command ends

Each of these stops the current run first,
and then exits with the code a shell would report:

- Ctrl+C exits with 130.
- `SIGTERM` exits with 143.
- `SIGHUP`, which a closing terminal sends, exits with 129.
  Under `nohup`, the command ignores it.

A second signal during the stop skips the rest of `--grace`.

If the command to run doesn't exist, `without-watch` says so and exits with 127.
If it exists and can't be executed, the exit code is 126.

### Writing your own script instead

The command composes `watch` with `restarting`,
from [`without-subprocess`](../without-subprocess/index.md).
A flag is added when most projects need it.
If you need something else, such as a condition a glob can't express,
write a script from the same two functions.
Without its flags and its [signal handling](#how-the-command-ends),
the command is this:

```python
import asyncio
import sys
from pathlib import Path

from without_subprocess import restarting
from without_watch import watch


async def main() -> None:
    batches = watch(Path("packages"))
    first = await anext(batches)

    async def triggers():
        yield first
        async for batch in batches:
            if any(change.path.suffix == ".py" for change in batch):
                yield batch

    async for exited in restarting([sys.executable, "-m", "integration.blog"], triggers()):
        if not exited.stopped:
            print(f"exited with {exited.returncode}; waiting for a change")


asyncio.run(main())
```

The command doesn't tell the program what changed.
watchfiles does, by setting `WATCHFILES_CHANGES` to a JSON list.
An environment variable has a size limit (128 KiB on Linux, `MAX_ARG_STRLEN`),
so a large batch would make the `exec` fail.
A program that needs the changes can call `watch` itself.

## Changes are differences, not events

A `Change(path, kind)` is a difference between the tree before a burst
and the tree after it.
Its path is absolute, and spelled under the root as you gave it.

- `ADDED` and `REMOVED` are for a path that appeared or disappeared.
  A rename is one of each, and nothing pairs them.
- `MODIFIED` is for a path whose inode, size, or modification time changed.
  The inode changes when an editor saves by renaming over a file,
  or when a directory replaces one.
  A file the platform reported is also `MODIFIED` when all three are the same,
  because two writes of the same size within one tick of the file's timestamp
  look identical.
- A path added and removed within one burst is not reported.

A directory is never `MODIFIED` because something inside it changed.
The entry inside it has its own `Change`.

## How the core finds them

The platforms report changes differently,
and a report can be lost, repeated, or merged with another.
So the core treats a report only as a hint of where to look,
and reads the filesystem to find out what is true there.

It holds a `Snapshot` of the watched tree,
which maps each path to an `Entry` of what `lstat` said about it.
A backend turns each platform report into one of two hints:

- `Touched(path)` says that `path` may have changed,
  and says nothing about what is under it.
- `Rescan(path)` says that anything under `path` may have changed.
  Backends send one after an overflow, for a watch they just placed,
  and on each tick of polling.

`converge(filesystem, snapshot, hints, roots, prune)` reads each hinted path.
It returns the next snapshot, and the net changes since the last one:

```python
from pathlib import Path

from without_watch import EMPTY, LOCAL, Rescan, Touched, converge, nothing

roots = (Path("/srv/site").absolute(),)
initial = converge(LOCAL, EMPTY, [Rescan(root) for root in roots], roots, nothing)
later = converge(LOCAL, initial.snapshot, [Touched(roots[0] / "index.md")], roots, nothing)
```

`initial.changes` is each root and every path under it as `ADDED`.
`later.changes` is whatever is different at `index.md` now.
`converge` blocks on `stat` and `scandir`,
so call it from async code with `asyncio.to_thread`.

Inside `converge`, `plan`, `apply`, `unexplored`, and `merge` are pure.
`observe` does the I/O, through the `Filesystem` it is given.
The tests pass an in-memory one,
so they exercise case-insensitive names, normalization-insensitive names,
and Windows short names on every platform.

### Where a path's spelling comes from

Every spelling in the snapshot comes from the filesystem, never from a hint.
On a case-insensitive filesystem, `lstat("foo.txt")` succeeds
when the file is `Foo.txt`,
so trusting the hint would give one file two entries.
When the snapshot doesn't hold a hinted path,
the core lists the nearest ancestor it does hold
and finds the entry with the same inode.
If the hint reaches into a directory,
the core walks that directory from the spelling the listing gave.

## Prunes

A `Prune` is a function that takes an absolute path
and whether it is a directory.
Returning true keeps that path, and everything under it,
out of the snapshot and out of every batch.
The second argument lets a pattern that applies only to directories
prune the directory itself.
The core calls it only with spellings the filesystem supplied.

Pruning decides what is never looked at.
To choose which changes you act on, such as only `*.py`, filter the batches.

The package ships these prunes:

- `named(*names)` matches a path's final component exactly.
- `matching(*patterns)` matches the final component against `fnmatch` patterns,
  case-sensitively on every platform.
- `any_of(*prunes)` combines several.
- `nothing` prunes nothing.
- `subdirectories` prunes every directory,
  so the watch covers only what is directly in each root.
- `CONVENTIONAL` prunes version-control and virtual-environment directories,
  tool caches, and editor temporary files.
- `gitignored(*roots)` prunes what git ignores.

By default `watch` uses `CONVENTIONAL` and `gitignored` over its roots.
Passing `prune` replaces both, so `prune=CONVENTIONAL` drops the second.

### What `gitignored` reads

`gitignored` applies every ignore file that git would apply to each root:

- the `.gitignore` in the root, and in each directory below it that git reads
- the `.gitignore` files in the root's ancestors,
  up to the repository's top level,
  so watching `packages/` still follows the repository's own `.gitignore`
- the repository's `info/exclude`,
  which for a worktree is in the common git directory
- your global ignore file

[`pathspec`](https://pypi.org/project/pathspec/)'s `GitIgnoreSpec`
matches the patterns, case-sensitively on every platform.

`global_ignore` is the path of the global file.
By default it is git's own default location:
`$XDG_CONFIG_HOME/git/ignore`, or else `~/.config/git/ignore`.
Pass `None` to use no global file.
If you moved yours with `core.excludesFile`, pass its path,
because finding it means reading git's configuration and everything it includes.
A root outside any repository, such as a ConfigMap mount,
uses only the global file.

`gitignored` reads the files once, when you call it,
so an edit to a `.gitignore` takes effect when the watch restarts.
If git ignores a root that you named, the whole root is watched anyway,
because naming a build's output directory is a deliberate choice.

## Polling

Some filesystems never send notifications:
a Docker bind mount from a macOS or Windows host, NFS and SMB shares,
and WSL's view of Windows drives.
For those, pass `backend=polling(every)`.
It rescans every root when it starts, and again on every tick.

`every` has to be well above the time one walk of the tree takes,
and above `watch`'s `quiet`.
Ticks closer together than `quiet` never leave a quiet gap,
so every batch waits out `max_wait`.

`watch` never switches to polling on its own.
A filesystem where nothing is changing
looks the same as one that sends no notifications,
so you choose polling for each mount that needs it.

## The Linux backend

inotify doesn't recurse, so each directory needs its own watch.
After every burst, `watch` sends the backend the latest set of directories,
taken from the snapshot, and the backend adds and removes watches to match.
The set includes the parent directory of each root that is a file.

Something might be created in a directory before its watch exists.
The backend sends a `Rescan` for each watch it adds, and the rescan finds it.
A directory renamed within the tree keeps its watch,
which the backend points at the new path.

Each watch counts against the kernel's `fs.inotify.max_user_watches` limit.
Pruning uses fewer watches, which is one reason `watch` prunes by default.
If a watch can't be added, because of that limit
or because the process can't read the directory,
the stream ends with the `OSError` rather than leaving the directory unwatched.
A directory that no longer exists is skipped.

## The macOS and Windows backends

FSEvents and `ReadDirectoryChangesW` both recurse.
Each backend watches every root that is a directory,
and the parent directory of every root that is a file.
It leaves out any directory that lies under another it already watches.
It reads only the first set of directories `watch` sends.

Both platforms report from threads of their own,
and the backends pass hints to the event loop through a set.
If you stop reading, the set holds one hint per distinct path changed,
not one per event.

### FSEvents

FSEvents reports resolved paths, in the case the filesystem stores:
`/private/var/...` for a root under `/var`.
The backend finds each watched directory's resolved spelling once,
with `fcntl`'s `F_GETPATH`,
and uses it to map each report back to the spelling you gave.

The stream starts from the event id that is current when it is created,
so FSEvents replays a change made during the setup.

A record's flags accumulate while FSEvents gathers reports,
so one record can say created, modified, and removed at once.
The backend therefore ignores those flags
and sends a `Touched` for the record's path.
It does act on the flags that say events were lost or merged,
that a watched directory moved, or that a volume was mounted or unmounted:
those become a `Rescan`.

### `ReadDirectoryChangesW`

Windows starts collecting changes in a handle's buffer at its first read.
So the backend issues that read, as overlapped I/O,
before it sends its opening `Rescan`.
One thread per directory then waits for each read to complete
and issues the next.
A read that overflows the buffer completes with no records,
and the backend sends a `Rescan`.
When the backend closes, it cancels each pending read with `CancelIoEx`
and waits for the threads to close their handles.

## Writing a backend

A `Backend` is a function that takes the absolute roots
and a stream of the directories `watch` wants watched.
A backend whose platform recurses can ignore every set after the first.
It returns a stream of hints, and MUST follow two rules:

- It MUST open with a `Rescan` of each root once its watch is in place.
  `watch` takes its first snapshot before the backend runs,
  so a change between the two would otherwise be missed.
- It MUST send at least one `Touched` for a path that came into existence,
  in the spelling the filesystem stores.
  That includes the new name of a rename.

Any other hint MAY use any spelling the filesystem treats as the same.
The second rule matters after a rename that changes only case,
such as `a` to `A`.
A hint spelled `a` names a path the snapshot already holds,
and `lstat` still succeeds on it,
so only a hint spelled `A` reveals the new name.

Extra hints are harmless.
A duplicate, a parent beside its child, or a path that didn't change
costs a `stat` and reports nothing.

## Limits

- **A change of case is invisible on Windows.**
  `WindowsPath` compares and hashes case-insensitively.
  The snapshot can't hold `a` beside `A`,
  and a rename that changes only case reports no `Change`.
- **An unreadable directory raises `PermissionError`.**
  Treating it as empty would hide everything in it.
  Prune it if you don't need it.
- **On Linux, a removed root is not watched again.**
  Its removal is reported, but nothing above it is watched,
  so the watch doesn't see it come back.
- **On Windows, a watch holds the directories above it in place.**
  The open handle on each watched directory
  keeps its ancestors from being renamed or removed while the watch runs.
