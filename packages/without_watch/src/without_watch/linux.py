# The Linux backend's shell: the inotify fd, the table of watch descriptors, and the
# syscalls, through `ctypes` since the stdlib has no binding. Every decision (what a record
# means, which watches to add, rebind, or remove) is in `inotify.py`; this file only reads,
# adds, and removes.
#
# Its code runs only on Linux, so the coverage gate measures it only there (`linux only`).

from __future__ import annotations

import asyncio
import ctypes
import errno
import os
from collections.abc import AsyncGenerator
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from without_async import background_task
from without_streams import Stream
from without_streams import stream_from_queue

from without_watch.hints import Hint
from without_watch.inotify import Mask
from without_watch.inotify import ignored
from without_watch.inotify import parse
from without_watch.inotify import reconcile
from without_watch.inotify import to_hints

# One `read` of the fd: room for hundreds of records, each at most a 16-byte header and a
# 256-byte name. A burst larger than the kernel's queue (`fs.inotify.max_queued_events`)
# overflows there into a `Rescan`, not here.
READ_SIZE = 64 * 1024

# Errors that mean the directory went, or stopped being one, between the walk that found
# it and its `add_watch`. The parent's own event reports that, so the watch is skipped.
VANISHED = frozenset({errno.ENOENT, errno.ENOTDIR})


@dataclass(frozen=True, slots=True)
class Instance:  # pragma: linux only
    """An inotify instance: its fd, and the libc calls that act on it."""

    fd: int
    libc: ctypes.CDLL

    @classmethod
    def open(cls) -> Instance:
        """A non-blocking, close-on-exec instance, its fd ready for the event loop's reader."""
        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        fd = libc.inotify_init1(0)
        if fd < 0:
            raise failure("inotify_init1")
        # Set through `os` rather than as `IN_NONBLOCK | IN_CLOEXEC`, whose values are the
        # `O_*` flags `os` defines only on POSIX, so this module type-checks everywhere.
        os.set_inheritable(fd, False)
        os.set_blocking(fd, False)
        return cls(fd=fd, libc=libc)

    def add_watch(self, path: Path, mask: Mask) -> int | None:
        """The watch descriptor for `path`, or `None` if it vanished since the walk."""
        wd: int = self.libc.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if wd >= 0:
            return wd
        if ctypes.get_errno() in VANISHED:
            return None
        raise failure("inotify_add_watch", path)

    def rm_watch(self, wd: int) -> None:
        """
        Drop a watch, unless the kernel already dropped it: a directory deleted before its
        `IGNORED` was read is still in the table, and `EINVAL` here is that race.
        """
        if self.libc.inotify_rm_watch(self.fd, wd) < 0 and ctypes.get_errno() != errno.EINVAL:
            raise failure("inotify_rm_watch")

    def read(self) -> bytes:
        return os.read(self.fd, READ_SIZE)

    def close(self) -> None:
        """Close the fd, which drops every watch on it."""
        os.close(self.fd)


def failure(call: str, path: Path | None = None) -> OSError:  # pragma: linux only
    """The `OSError` for the errno a libc call just set."""
    code = ctypes.get_errno()
    return OSError(code, f"{call}: {os.strerror(code)}", *([] if path is None else [str(path)]))


@dataclass(slots=True)
class Watches:  # pragma: linux only
    """
    The table of watch descriptors, shared by the reader (which forgets the ones the
    kernel drops) and the reconciler (which replaces it); both run on the event loop and
    never across an `await`, so neither sees the other's half-finished change.
    """

    table: frozendict[int, Path]


async def inotify(
    roots: tuple[Path, ...], desired: Stream[frozenset[Path]]
) -> AsyncGenerator[Hint]:  # pragma: linux only
    """
    The Linux backend: a watch on each directory of the latest desired set, and a hint for
    each event read.

    Each new or rebound watch is a `Rescan` of its directory, so the first desired set,
    which holds every root that is a directory and the directory of every root that is a
    file, opens the stream with a `Rescan` of each root. Failing to add a watch for any
    reason but the directory having gone (`ENOSPC` past `fs.inotify.max_user_watches`,
    `EACCES`) ends the stream with that `OSError`.
    """
    instance = Instance.open()
    watches = Watches(frozendict())
    # One batch ahead: a consumer that stops pulling stops the reads, and the kernel's own
    # queue then overflows into a `Rescan` rather than this one growing without bound.
    queue: asyncio.Queue[tuple[Hint, ...]] = asyncio.Queue(maxsize=1)
    try:
        async with (
            background_task(failing_into(queue, reading(instance, watches, roots, queue))),
            background_task(failing_into(queue, reconciling(instance, watches, roots, desired, queue))),
        ):
            async for hints in stream_from_queue(queue):
                for hint in hints:
                    yield hint
    finally:
        instance.close()


async def failing_into(
    queue: asyncio.Queue[tuple[Hint, ...]], work: Coroutine[object, object, None]
) -> None:  # pragma: linux only
    """
    Run `work`, and if it fails, end the stream so the failure surfaces when it closes.

    `QueueShutDown` is the other task having failed first: a `put` blocked on the full
    queue raises it. It ends this task quietly, since raising it from the block's exit
    would replace the real failure (an `ENOSPC` from `add_watch`, say).
    """
    try:
        await work
    except asyncio.QueueShutDown:
        return
    except Exception:
        queue.shutdown()
        raise


async def reading(
    instance: Instance, watches: Watches, roots: tuple[Path, ...], queue: asyncio.Queue[tuple[Hint, ...]]
) -> None:  # pragma: linux only
    """Read the fd each time it is readable, and queue the hints its records stand for."""
    while True:
        await readable(instance.fd)
        events = parse(instance.read())
        hints = to_hints(watches.table, events, roots)
        if dropped := ignored(events):
            watches.table = frozendict({wd: path for wd, path in watches.table.items() if wd not in dropped})
        if hints:
            await queue.put(hints)


async def readable(fd: int) -> None:  # pragma: linux only
    """Wait until `fd` has something to read."""
    loop = asyncio.get_running_loop()
    ready: asyncio.Future[None] = loop.create_future()

    def wake() -> None:
        # The reader fires on every loop iteration while the fd stays readable, so it may
        # run again before this task resumes and removes it.
        with suppress(asyncio.InvalidStateError):
            ready.set_result(None)

    loop.add_reader(fd, wake)
    try:
        await ready
    finally:
        loop.remove_reader(fd)


async def reconciling(
    instance: Instance,
    watches: Watches,
    roots: tuple[Path, ...],
    desired: Stream[frozenset[Path]],
    queue: asyncio.Queue[tuple[Hint, ...]],
) -> None:  # pragma: linux only
    """Bring the watches up to each desired set, adds before removes, and queue the rescans that takes."""
    async for wanted in desired:
        reconciled = reconcile(watches.table, wanted, roots, instance.add_watch)
        watches.table = reconciled.table
        for wd in reconciled.remove:
            instance.rm_watch(wd)
        if reconciled.hints:
            await queue.put(reconciled.hints)
