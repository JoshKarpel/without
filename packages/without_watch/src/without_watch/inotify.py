# The Linux backend's pure half: parsing what a `read` of an inotify fd returns, turning
# those records into hints, and deciding the watches. The shell in `linux.py` owns the fd
# and the table of watch descriptors and makes nothing but syscalls, so every decision
# here runs on every platform, against a model of the kernel in tests.
#
# inotify does not recurse: each directory needs a watch of its own, and which directories
# to watch is the snapshot's to say (`directories`), fed back as the latest desired set.
# The table maps each watch descriptor (`wd`) to the directory it was filed under, and is
# the only state the backend keeps.

from __future__ import annotations

import os
import struct
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntFlag
from pathlib import Path

from without_watch.hints import Hint
from without_watch.hints import Rescan
from without_watch.hints import Touched


class Mask(IntFlag):
    """The `IN_*` bits of an event's mask and of `inotify_add_watch`'s, from `<sys/inotify.h>`."""

    ACCESS = 0x00000001
    MODIFY = 0x00000002
    ATTRIB = 0x00000004
    CLOSE_WRITE = 0x00000008
    CLOSE_NOWRITE = 0x00000010
    OPEN = 0x00000020
    MOVED_FROM = 0x00000040
    MOVED_TO = 0x00000080
    CREATE = 0x00000100
    DELETE = 0x00000200
    DELETE_SELF = 0x00000400
    MOVE_SELF = 0x00000800
    UNMOUNT = 0x00002000
    Q_OVERFLOW = 0x00004000
    IGNORED = 0x00008000
    ONLYDIR = 0x01000000
    DONT_FOLLOW = 0x02000000
    EXCL_UNLINK = 0x04000000
    MASK_ADD = 0x20000000
    ISDIR = 0x40000000
    ONESHOT = 0x80000000


# What every watch asks for: anything that can change an entry's stat or the set of names
# in the directory, and the directory itself moving or going. `MODIFY` as well as
# `CLOSE_WRITE`, since a file a process keeps open and appends to never closes.
# `EXCL_UNLINK` keeps a file unlinked while still open from reporting writes under a name
# it no longer has.
WATCHED = (
    Mask.MODIFY
    | Mask.ATTRIB
    | Mask.CLOSE_WRITE
    | Mask.MOVED_FROM
    | Mask.MOVED_TO
    | Mask.CREATE
    | Mask.DELETE
    | Mask.DELETE_SELF
    | Mask.MOVE_SELF
    | Mask.ONLYDIR
    | Mask.EXCL_UNLINK
)

# The events that say the watched directory itself has gone from where the table filed it.
SELF = Mask.DELETE_SELF | Mask.MOVE_SELF | Mask.UNMOUNT

# `struct inotify_event` without its name: `int wd; uint32_t mask, cookie, len;`.
HEADER = struct.Struct("iIII")


@dataclass(frozen=True, slots=True)
class RawEvent:
    """One `inotify_event` record, its name decoded and `None` for an event about the directory itself."""

    wd: int
    mask: Mask
    cookie: int
    name: str | None


def parse(data: bytes) -> tuple[RawEvent, ...]:
    """
    The records one `read` returned, in order.

    Each name is NUL-padded to its record's `len`. The kernel returns whole records only,
    so a buffer that ends inside one raises (`ValueError`, or `struct.error` inside a
    header) rather than yielding a truncated name.
    """
    events = []
    offset = 0
    while offset < len(data):
        wd, mask, cookie, length = HEADER.unpack_from(data, offset)
        offset += HEADER.size
        if offset + length > len(data):
            raise ValueError(f"an inotify record's name runs past the end of the read, at byte {offset}")
        name = data[offset : offset + length].rstrip(b"\0")
        offset += length
        events.append(RawEvent(wd=wd, mask=Mask(mask), cookie=cookie, name=os.fsdecode(name) if name else None))
    return tuple(events)


def to_hints(table: Mapping[int, Path], events: Iterable[RawEvent], roots: tuple[Path, ...]) -> tuple[Hint, ...]:
    """
    The hints a read's events stand for.

    `Q_OVERFLOW` is a `Rescan` of every root. An event with a name is `Touched` at that
    name under the directory the table files its `wd` under, a new directory included,
    since the survey walks a directory it finds new. An event about a watched directory
    itself is a `Rescan` of whichever roots are that directory or lie in it (a root's own
    move, or a file root's directory going), since nothing else reports those; for any
    other directory its parent's event already names it. `IGNORED`, the kernel dropping a
    watch because its directory went, is a `Rescan` of that directory, so the burst it
    lands in re-reconciles and a directory made again under the same name is watched again.
    An event whose `wd` the table no longer holds (one queued before a watch was removed)
    is dropped.
    """
    hints: list[Hint] = []
    for event in events:
        if event.mask & Mask.Q_OVERFLOW:
            hints.extend(Rescan(root) for root in roots)
            continue
        if (directory := table.get(event.wd)) is None:
            continue
        if event.name is not None:
            hints.append(Touched(directory / event.name))
        elif event.mask & Mask.IGNORED:
            hints.append(Rescan(directory))
        elif event.mask & SELF:
            hints.extend(Rescan(root) for root in roots if directory in (root, root.parent))
    return tuple(hints)


def ignored(events: Iterable[RawEvent]) -> frozenset[int]:
    """The watches the kernel dropped on its own, which the table has to forget."""
    return frozenset(event.wd for event in events if event.mask & Mask.IGNORED)


def missing(table: Mapping[int, Path], desired: frozenset[Path]) -> frozenset[Path]:
    """The desired directories no watch is filed under, which need an `add_watch`."""
    return desired - frozenset(table.values())


def flags(path: Path, roots: tuple[Path, ...]) -> Mask:
    """
    The mask to watch `path` with: `DONT_FOLLOW` for everything but a root and a file
    root's directory, which the caller named and may reach through a symlink, so a
    directory replaced by a symlink after the walk fails to watch rather than watching
    whatever the symlink points at.
    """
    if any(path in (root, root.parent) for root in roots):
        return WATCHED
    return WATCHED | Mask.DONT_FOLLOW


# Watch `path` with `mask` and return its watch descriptor, or `None` when nothing that
# can be watched is there any more (gone, or no longer a directory) since the walk that
# found it. Any other failure, `ENOSPC` past `fs.inotify.max_user_watches` above all, raises.
type AddWatch = Callable[[Path, Mask], int | None]


@dataclass(frozen=True, slots=True)
class Reconciliation:
    """The table once the watches have caught up with a desired set, and what that takes."""

    table: frozendict[int, Path]
    remove: frozenset[int]
    """Watches to `rm_watch`, which no desired path claimed."""
    hints: tuple[Hint, ...]
    """A `Rescan` of every directory newly watched or rebound to a new path."""


def reconcile(
    table: Mapping[int, Path], desired: frozenset[Path], roots: tuple[Path, ...], add_watch: AddWatch
) -> Reconciliation:
    """
    Add a watch for each desired directory without one, then say which to remove.

    Adds come first and removes last. A directory renamed within the tree keeps its watch,
    and `add_watch` on its new path returns that same `wd`, which is rebound to the new
    path rather than removed with the old one. A rebind can leave a desired path without a
    watch (a directory renamed away and another made under its old name), so the adds go
    in rounds until every desired path has a watch or has been tried once. Only a `wd` no
    desired path claims at the end is removed.

    Each new or rebound watch is a `Rescan` of its directory: anything created there
    before the watch existed, or reported under the path the table filed it under before
    the rebind, is found by the listing instead. A file root's directory rescans that root
    too, since a `Rescan` of the directory itself lies outside every root.
    """
    kept = {wd: path for wd, path in table.items() if path in desired}
    fresh: list[Path] = []
    tried: set[Path] = set()
    while wanted := missing(kept, desired) - tried:
        tried |= wanted
        for path in sorted(wanted):
            # A path tried here was filed under no watch, so the `wd` it gets is new or
            # rebound, and either way the directory needs a rescan.
            if (wd := add_watch(path, flags(path, roots))) is not None:
                fresh.append(path)
                kept[wd] = path
    return Reconciliation(
        table=frozendict(kept),
        remove=frozenset(table.keys() - kept.keys()),
        hints=tuple(rescans(fresh, roots)),
    )


def rescans(watched: Iterable[Path], roots: tuple[Path, ...]) -> Iterable[Hint]:
    """A `Rescan` of each directory, and of each file root lying directly in one."""
    for directory in watched:
        yield Rescan(directory)
        yield from (Rescan(root) for root in roots if root.parent == directory)
