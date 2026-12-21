# The Windows backend's pure half: parsing the `FILE_NOTIFY_INFORMATION` records a
# `ReadDirectoryChangesW` call fills its buffer with, and the hints they stand for. The
# shell in `windows.py` owns the directory handles and the threads that wait on them and
# makes nothing but kernel32 calls, so every decision here runs on every platform.
#
# A handle opened with `bWatchSubtree` recurses on its own, and each record names a path
# relative to the watched directory, with nothing to say whether it is a file or a
# directory, and possibly by its 8.3 short name: so a record is only ever a place to look.

from __future__ import annotations

import struct
from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

from without_watch.hints import Hint
from without_watch.hints import Touched
from without_watch.hints import covering


class Action(IntEnum):
    """A record's `Action`, the `FILE_ACTION_*` values from `<winnt.h>`."""

    ADDED = 1
    REMOVED = 2
    MODIFIED = 3
    RENAMED_OLD_NAME = 4
    RENAMED_NEW_NAME = 5


# `FILE_NOTIFY_INFORMATION` without its name: `DWORD NextEntryOffset, Action, FileNameLength;`.
HEADER = struct.Struct("<III")


@dataclass(frozen=True, slots=True)
class Record:
    """One `FILE_NOTIFY_INFORMATION` record: its action, and its name relative to the watched directory."""

    action: Action
    name: str


def parse(data: bytes) -> tuple[Record, ...]:
    """
    The records one completed read returned, in order.

    Each record's `NextEntryOffset` leads to the next, zero on the last; its name is
    UTF-16 with backslashes between components and no terminator. A read that completes
    with no bytes means the kernel's buffer overflowed, which the shell tells `to_hints`
    with `None` rather than parsing. Data that ends before the last record does raises
    (`ValueError` inside a name, `struct.error` inside a header).
    """
    records = []
    offset = 0
    while True:
        following, action, length = HEADER.unpack_from(data, offset)
        start = offset + HEADER.size
        if start + length > len(data):
            raise ValueError(f"a FILE_NOTIFY_INFORMATION name runs past the end of the read, at byte {start}")
        records.append(Record(action=Action(action), name=data[start : start + length].decode("utf-16-le")))
        if following == 0:
            return tuple(records)
        offset += following


def to_hints(directory: Path, records: Iterable[Record] | None, roots: tuple[Path, ...]) -> tuple[Hint, ...]:
    """
    The hints one read of `directory` stands for: an overflow (`None`, for a read that
    completed with no bytes) is the rescans covering the directory, and each record is
    `Touched` at its name under it, whatever its action, a rename's old and new names
    alike. A record naming a path outside every root (a file root's sibling in the
    directory watched for it) is the core's to drop.
    """
    if records is None:
        return covering(directory, roots)
    return tuple(Touched(directory.joinpath(*record.name.split("\\"))) for record in records)
