# What a backend reports: where to look, never what happened. The core asks the
# filesystem what is true at each hinted path, so a backend needs no state machine for
# its platform's quirks, and nothing here reaches a consumer of `watch`.

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from without_streams import Stream


@dataclass(frozen=True, slots=True)
class Touched:
    """
    A path, and nothing under it, that may have changed.

    Any path a platform names becomes one, file or directory. A path that came into
    existence (created, or the new name of a rename) MUST be reported at least once in the
    spelling the filesystem stores; any other path MAY be reported in any spelling the
    filesystem treats as the same, which on a case-insensitive filesystem includes another
    case and on Windows a file's 8.3 short name.
    """

    path: Path


@dataclass(frozen=True, slots=True)
class Rescan:
    """
    Something under this path changed, and the backend has lost track of what: an overflow,
    the root itself moving, a watch just placed, or a polling tick.
    """

    path: Path


type Hint = Touched | Rescan

# Absolute roots and a stream of the directories to watch in, hints under those roots out.
#
# The directories are the latest set the watcher wants watches on, which only a backend
# that does not recurse on its own (inotify) reads. Every backend MUST open with a `Rescan`
# of each root once its watch is in place, since the watcher's initial snapshot is taken
# before the backend starts and a change between the two would otherwise go unreported.
type Backend = Callable[[tuple[Path, ...], Stream[frozenset[Path]]], Stream[Hint]]
