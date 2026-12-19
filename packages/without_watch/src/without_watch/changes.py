# What a consumer of `watch` sees: a `Change` per path that differs between the tree
# before a burst and after it, and the `Prune` predicate that keeps paths out of the
# watch altogether. Nothing about how a platform reported the burst belongs here.

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class Kind(Enum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


@dataclass(frozen=True, slots=True)
class Change:
    """
    A difference between the tree before a burst and after it, at an absolute path spelled
    under the root as the caller gave it.

    A rename is `REMOVED` for the old path and `ADDED` for the new one, and a path whose
    inode changed (an editor saving by renaming over it, a file replaced by a directory) is
    `MODIFIED`. A path added and removed within one burst is not reported at all.
    """

    path: Path
    kind: Kind


# True for an absolute path that, with everything under it, is neither watched, listed,
# nor reported, given whether `lstat` found a directory there. It is only ever asked of a
# spelling the filesystem supplied, never of a hint's.
type Prune = Callable[[Path, bool], bool]
