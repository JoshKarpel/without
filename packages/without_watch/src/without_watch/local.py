# The operating system's filesystem as the core's `Filesystem`: the only module that
# stats or lists for real. Everything here blocks, so the watcher calls it off the event
# loop.

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from without_watch.core import Entry


def entry_of(result: os.stat_result) -> Entry:
    return Entry(
        inode=result.st_ino,
        size=result.st_size,
        mtime_ns=result.st_mtime_ns,
        is_dir=stat.S_ISDIR(result.st_mode),
    )


@dataclass(frozen=True, slots=True)
class LocalFilesystem:
    """
    `os.stat`, `os.lstat`, and `os.scandir`, with a path that is gone (or, for a listing,
    not a directory) as `None`.

    Any other error raises, a `PermissionError` included: a directory the watcher cannot
    read would otherwise be held as empty and its contents never reported, so it fails
    the watch instead, and the caller prunes it.
    """

    def stat(self, path: Path) -> Entry | None:
        try:
            return entry_of(path.stat())
        except FileNotFoundError, NotADirectoryError:
            return None

    def lstat(self, path: Path) -> Entry | None:
        try:
            return entry_of(path.lstat())
        except FileNotFoundError, NotADirectoryError:
            return None

    def scandir(self, path: Path) -> Iterable[tuple[str, Entry]] | None:
        try:
            listing = os.scandir(path)
        except FileNotFoundError, NotADirectoryError:
            return None
        with listing:
            return [(found.name, entry) for found in listing if (entry := listed(found)) is not None]


def listed(found: os.DirEntry[str]) -> Entry | None:
    """
    A listed child's entry, or `None` if it was removed between the listing and its own
    stat: only that child is gone, not the directory listed, and the edit that removed it
    is reported in its own right.
    """
    try:
        return entry_of(lstat_of(found))
    except FileNotFoundError:
        return None


# On Windows a listing's own stat leaves `st_ino` zero, and the core matches a hinted path
# to a listed child by inode, so each child takes a stat of its own there. Both arms are
# excluded from the coverage gate because no single platform exercises both.
if sys.platform == "win32":  # pragma: no cover

    def lstat_of(found: os.DirEntry[str]) -> os.stat_result:
        return Path(found.path).lstat()

else:  # pragma: no cover

    def lstat_of(found: os.DirEntry[str]) -> os.stat_result:
        return found.stat(follow_symlinks=False)


LOCAL = LocalFilesystem()
