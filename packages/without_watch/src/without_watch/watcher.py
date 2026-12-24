# The loop a consumer runs: the serial owner of the snapshot, and the one place the
# feedback edge between the core and a backend is closed. Everything that decides is in
# the core or a backend's pure half; this file only sequences them.

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncGenerator
from collections.abc import AsyncIterator
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta
from pathlib import Path

from without_streams import close_stream
from without_streams import debounce

from without_watch.changes import Change
from without_watch.changes import Prune
from without_watch.core import EMPTY
from without_watch.core import converge
from without_watch.core import directories
from without_watch.gitignore import gitignored
from without_watch.hints import Backend
from without_watch.hints import Hint
from without_watch.hints import Rescan
from without_watch.linux import inotify
from without_watch.local import LOCAL
from without_watch.prunes import CONVENTIONAL
from without_watch.prunes import any_of

# Each defined only on its own platform, so imported only there.
if sys.platform == "darwin":  # pragma: darwin only  # pragma: no branch
    from without_watch.darwin import fsevents
if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    from without_watch.windows import read_directory_changes

# The default `quiet`, which the command's `--poll` interval has to stay above.
QUIET = timedelta(milliseconds=100)


@dataclass(slots=True)
class Latest[T]:
    """
    A value read as a stream of its latest state: the current value at once, then the
    value after each `set`, skipping any superseded before the reader got to it.

    One reader at a time, since reading is what marks a value seen.
    """

    value: T
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def set(self, value: T) -> None:
        self.value = value
        self.changed.set()

    async def stream(self) -> AsyncIterator[T]:
        while True:
            self.changed.clear()
            yield self.value
            await self.changed.wait()


def native() -> Backend:
    """
    The backend for `sys.platform`: inotify on Linux, FSEvents on macOS, and
    `ReadDirectoryChangesW` on Windows.

    It is chosen per platform and never switched to another on failure: a filesystem
    the kernel does not notify about wants `polling`, chosen by the caller for that mount.
    Any other platform raises `NotImplementedError`.
    """
    # One chain rather than an `if` per platform: mypy reads the platform checks only as
    # branches of one statement, and calls a separate `if` after a `return` unreachable.
    if sys.platform == "linux":  # pragma: linux only
        return inotify
    elif sys.platform == "darwin":  # noqa: RET505  # pragma: darwin only
        return fsevents
    elif sys.platform == "win32":  # pragma: win32 only
        return read_directory_changes
    raise NotImplementedError(f"no native backend for {sys.platform}; pass backend=polling(...)")


async def watch(
    *roots: Path,
    prune: Prune | None = None,
    quiet: timedelta = QUIET,
    max_wait: timedelta = timedelta(seconds=2),
    max_hints: int = 10_000,
    backend: Backend | None = None,
) -> AsyncGenerator[frozenset[Change]]:
    """
    The tree under `roots` as one batch of additions, then each settled batch of changes.

    Every `Change` is at an absolute path spelled under its root as given (made absolute
    with `Path.absolute()`, so a root reached through a symlink keeps its spelling). A root
    may be a file. The first batch is the tree as it stands, every path `ADDED`, taken on
    the first `__anext__`, so acting on the tree and then on each change is one loop:

    ```python
    async for _ in watch(Path("docs")):
        build()
    ```

    An edit made while `build` runs is in the next batch, whether or not `build` had read
    the file yet. A consumer that wants only later changes skips the first batch
    (`await anext(batches)`).

    After that, hints from `backend` (the platform's own, by default) are collected
    until none has arrived for `quiet`, `max_wait` has passed since the first, or
    `max_hints` distinct hints are held, and each such burst is one batch, yielded only
    when something changed. The guide gives the bursts the default `quiet` and
    `max_wait` were measured against. `prune` keeps a path and everything under it out of the
    watch; a root is watched even when `prune` would reject it. By default it is
    `CONVENTIONAL` and whatever git ignores under the roots (`gitignored`), whose ignore
    files are read once, here, so an edit to one takes effect when the watch restarts.

    A root that does not exist raises `FileNotFoundError` before the first batch. One
    removed while watched yields its removal and is not watched again if it comes back.
    """
    absolute = tuple(root.absolute() for root in roots)
    chosen = native() if backend is None else backend
    if prune is None:
        prune = any_of(CONVENTIONAL, await asyncio.to_thread(gitignored, *absolute))
    initial = await asyncio.to_thread(converge, LOCAL, EMPTY, [Rescan(root) for root in absolute], absolute, prune)
    if absent := [root for root in absolute if root not in initial.snapshot.entries]:
        raise FileNotFoundError(f"cannot watch a root that does not exist: {', '.join(map(str, absent))}")
    snapshot = initial.snapshot
    yield initial.changes
    desired = Latest(directories(snapshot, absolute))
    hints = chosen(absolute, desired.stream())
    bursts = debounce(hints, quiet=quiet, max_wait=max_wait, max_items=max_hints, into=set[Hint], add=set.add)
    try:
        async for burst in bursts:
            applied = await asyncio.to_thread(converge, LOCAL, snapshot, burst, absolute, prune)
            snapshot = applied.snapshot
            desired.set(directories(snapshot, absolute))
            if applied.changes:
                yield applied.changes
    finally:
        # A consumer that stops reading closes this generator; the backend's watches and
        # tasks go with it now rather than whenever the loop finalizes the generators.
        # A cancellation that arrives during the first close still has to reach the second.
        try:
            await bursts.aclose()
        finally:
            await close_stream(hints)
