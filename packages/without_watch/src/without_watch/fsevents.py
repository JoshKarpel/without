# The macOS backend's pure half: what an FSEvents record says, and the hints it stands
# for. The shell in `darwin.py` owns the stream and its dispatch queue and makes nothing
# but CoreServices calls, so every decision here runs on every platform.
#
# FSEvents recurses on its own and reports absolute paths, resolved (`/private/var/...`
# for a root under `/var`) and in the case the filesystem stores, with flags accumulated
# across its latency window in no stated order. So a record is only ever a place to look:
# a `Touched` of its path mapped back onto the root as the caller spelled it, whatever its
# flags say happened there.

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntFlag
from pathlib import Path

from without_watch.hints import Hint
from without_watch.hints import Rescan
from without_watch.hints import Touched
from without_watch.hints import covering


class Flag(IntFlag):
    """The `kFSEventStreamEventFlag*` bits of a record, from `<CoreServices/FSEvents.h>`."""

    MUST_SCAN_SUB_DIRS = 0x00000001
    USER_DROPPED = 0x00000002
    KERNEL_DROPPED = 0x00000004
    EVENT_IDS_WRAPPED = 0x00000008
    HISTORY_DONE = 0x00000010
    ROOT_CHANGED = 0x00000020
    MOUNT = 0x00000040
    UNMOUNT = 0x00000080
    ITEM_CREATED = 0x00000100
    ITEM_REMOVED = 0x00000200
    ITEM_INODE_META_MOD = 0x00000400
    ITEM_RENAMED = 0x00000800
    ITEM_MODIFIED = 0x00001000
    ITEM_FINDER_INFO_MOD = 0x00002000
    ITEM_CHANGE_OWNER = 0x00004000
    ITEM_XATTR_MOD = 0x00008000
    ITEM_IS_FILE = 0x00010000
    ITEM_IS_DIR = 0x00020000
    ITEM_IS_SYMLINK = 0x00040000
    OWN_EVENT = 0x00080000
    ITEM_IS_HARDLINK = 0x00100000
    ITEM_IS_LAST_HARDLINK = 0x00200000
    ITEM_CLONED = 0x00400000


# Records that carry no path to look at: the end of the history a stream started from
# an earlier event id replays, and the event id counter wrapping.
BOOKKEEPING = Flag.HISTORY_DONE | Flag.EVENT_IDS_WRAPPED

# Records that say events were lost, or that a watched directory itself moved or went,
# where the only honest answer is to rescan every root.
LOST = Flag.USER_DROPPED | Flag.KERNEL_DROPPED | Flag.ROOT_CHANGED

# Records that say what lies under a path is unknown: coalesced events (`MustScanSubDirs`)
# and a volume mounted or unmounted there.
UNKNOWN_BELOW = Flag.MUST_SCAN_SUB_DIRS | Flag.MOUNT | Flag.UNMOUNT


@dataclass(frozen=True, slots=True)
class Record:
    """One record of a callback: an absolute path as FSEvents reported it, and its flags."""

    path: Path
    flags: Flag


@dataclass(frozen=True, slots=True)
class Spelling:
    """
    A watched directory as FSEvents spells it (`resolved`, from `F_GETPATH`) and as the
    caller did (`given`), so a reported path maps back under the caller's spelling.
    """

    resolved: Path
    given: Path


def onto(path: Path, spellings: Iterable[Spelling]) -> Path | None:
    """
    `path` under the caller's spelling of the deepest watched directory it lies in, or
    `None` when it lies in none.

    A reported path is in the filesystem's stored case and so is a resolved spelling, so
    the comparison is exact: no case folding of our own.
    """
    deepest: Spelling | None = None
    containing = [spelling for spelling in spellings if path == spelling.resolved or spelling.resolved in path.parents]
    if not containing:
        return None
    deepest = max(containing, key=lambda spelling: len(spelling.resolved.parts))
    return deepest.given / path.relative_to(deepest.resolved)


def to_hints(records: Iterable[Record], spellings: tuple[Spelling, ...], roots: tuple[Path, ...]) -> tuple[Hint, ...]:
    """
    The hints a callback's records stand for.

    A record of lost events, or of a watched directory moving (`RootChanged`), is a
    `Rescan` of every root. One that leaves what is under its path unknown is the rescans
    covering that path. Any other is `Touched` at its path, whatever its flags say: they
    accumulate across the latency window, so created, modified, and removed can all be
    set on one record, and only the filesystem says which is true now. A path outside
    every watched directory is dropped.
    """
    hints: list[Hint] = []
    for record in records:
        if record.flags & BOOKKEEPING:
            continue
        if record.flags & LOST:
            hints.extend(Rescan(root) for root in roots)
            continue
        if (mapped := onto(record.path, spellings)) is None:
            continue
        if record.flags & UNKNOWN_BELOW:
            hints.extend(covering(mapped, roots))
        else:
            hints.append(Touched(mapped))
    return tuple(hints)
