# A model of the kernel's side of inotify for the Linux backend's pure half: directories
# identified by inode, one watch per inode however many paths reach it, and a watch the
# kernel drops on its own when its directory is deleted.

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from itertools import count
from pathlib import Path

from without_watch.inotify import Mask


@dataclass(slots=True)
class Kernel:
    dirs: dict[Path, int] = field(default_factory=dict)
    """The inode of each directory, by path."""
    watches: dict[int, int] = field(default_factory=dict)
    """Each watched inode's watch descriptor."""
    inodes: count[int] = field(default_factory=lambda: count(100))
    wds: count[int] = field(default_factory=lambda: count(1))

    @classmethod
    def of(cls, *paths: Path) -> Kernel:
        kernel = cls()
        for path in paths:
            kernel.mkdir(path)
        return kernel

    def mkdir(self, path: Path) -> None:
        self.dirs[path] = next(self.inodes)

    def under(self, path: Path) -> list[Path]:
        """`path` and every directory below it."""
        return [held for held in self.dirs if held == path or path in held.parents]

    def rename(self, source: Path, target: Path) -> None:
        """Move a subtree, keeping every inode and so every watch."""
        moved = {held: self.dirs.pop(held) for held in self.under(source)}
        for held, inode in moved.items():
            self.dirs[target / held.relative_to(source)] = inode

    def delete(self, path: Path) -> frozenset[int]:
        """Remove a subtree, returning the watches the kernel dropped with it (its `IGNORED` events)."""
        dropped = set()
        for held in self.under(path):
            inode = self.dirs.pop(held)
            if (wd := self.watches.pop(inode, None)) is not None:
                dropped.add(wd)
        return frozenset(dropped)

    def add_watch(self, path: Path, mask: Mask) -> int | None:
        if (inode := self.dirs.get(path)) is None:
            return None
        if inode not in self.watches:
            self.watches[inode] = next(self.wds)
        return self.watches[inode]

    def rm_watch(self, wd: int) -> None:
        """Drop a watch; one the kernel already dropped is `EINVAL`, which the shell ignores."""
        self.watches = {inode: held for inode, held in self.watches.items() if held != wd}

    def wd(self, path: Path) -> int:
        return self.watches[self.dirs[path]]
