# An in-memory filesystem for the core's property tests, with a parameter for when two
# names are the same: exactly, ignoring case, ignoring case and Unicode normalization,
# or ignoring case with an 8.3-style short alias beside every name. A case-insensitive
# tree is then tested on every platform rather than only where the disk happens to be.

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from without_watch import Entry
from without_watch import Prune


@dataclass(frozen=True, slots=True)
class NameRule:
    """When two names in one directory mean the same entry."""

    name: str
    key: Callable[[str], str]
    short_names: bool

    def variants(self, stored: str, inode: int) -> list[str]:
        """Every spelling of `stored` this rule resolves to the same entry, `stored` first."""
        candidates = [
            stored.upper(),
            stored.lower(),
            stored.swapcase(),
            unicodedata.normalize("NFC", stored),
            unicodedata.normalize("NFD", stored),
        ]
        spellings = [stored, *(candidate for candidate in candidates if self.key(candidate) == self.key(stored))]
        if self.short_names:
            spellings.append(short_name(inode))
        return list(dict.fromkeys(spellings))


def short_name(inode: int) -> str:
    """The alias a short-name rule gives an entry: unique, and never a generated name."""
    return f"N~{inode}"


EXACT = NameRule(name="exact", key=lambda name: name, short_names=False)
CASELESS = NameRule(name="caseless", key=str.casefold, short_names=False)
NORMALIZING = NameRule(
    name="normalizing", key=lambda name: unicodedata.normalize("NFD", name).casefold(), short_names=False
)
SHORT_NAMES = NameRule(name="short-names", key=str.casefold, short_names=True)


@dataclass(slots=True)
class Node:
    inode: int
    is_dir: bool
    size: int = 0
    mtime_ns: int = 0
    children: dict[str, Node] = field(default_factory=dict)

    def entry(self) -> Entry:
        return Entry(inode=self.inode, size=self.size, mtime_ns=self.mtime_ns, is_dir=self.is_dir)


@dataclass(slots=True)
class Model:
    """A mutable tree under `/`, resolving names by `rule`. The core reads it as a `Filesystem`."""

    rule: NameRule
    root: Node = field(default_factory=lambda: Node(inode=1, is_dir=True))
    inodes: int = 1
    clock: int = 1000

    # The `Filesystem` the core reads.

    def stat(self, path: Path) -> Entry | None:
        return self.lstat(path)

    def lstat(self, path: Path) -> Entry | None:
        found = self.find(path)
        return None if found is None else found.entry()

    def scandir(self, path: Path) -> list[tuple[str, Entry]] | None:
        found = self.find(path)
        if found is None or not found.is_dir:
            return None
        return [(name, child.entry()) for name, child in found.children.items()]

    # Resolution.

    def named(self, directory: Node, name: str) -> tuple[str, Node] | None:
        """The stored name and node `name` means in `directory`, if any."""
        for stored, child in directory.children.items():
            if self.rule.key(stored) == self.rule.key(name) or (
                self.rule.short_names and name == short_name(child.inode)
            ):
                return stored, child
        return None

    def find(self, path: Path) -> Node | None:
        current = self.root
        for part in path.parts[1:]:
            if not current.is_dir or (found := self.named(current, part)) is None:
                return None
            current = found[1]
        return current

    def walk(self, roots: tuple[Path, ...], prune: Prune) -> dict[Path, Entry]:
        """A fresh walk under `roots` in stored spellings, written apart from the core it checks."""
        walked: dict[Path, Entry] = {}
        for root in roots:
            node = self.find(root)
            if node is None:
                continue
            pending = [(root, node)]
            while pending:
                path, current = pending.pop()
                walked[path] = current.entry().settled()
                for name, child in current.children.items():
                    if not prune(path / name, child.is_dir):
                        pending.append((path / name, child))
        return walked

    def paths(self, under: Path = Path("/")) -> Iterator[Path]:
        """Every stored path under `under`, not including it."""
        node = self.find(under)
        pending = [] if node is None else [(under, node)]
        while pending:
            path, current = pending.pop()
            for name, child in current.children.items():
                yield path / name
                pending.append((path / name, child))

    # Edits, each through whatever spelling the caller uses, as a real call would be.

    def tick(self) -> int:
        self.clock += 1
        return self.clock

    def new_node(self, *, is_dir: bool, size: int = 0) -> Node:
        self.inodes += 1
        return Node(inode=self.inodes, is_dir=is_dir, size=size, mtime_ns=self.tick())

    def parent_and_name(self, path: Path) -> tuple[Node, str] | None:
        parent = self.find(path.parent)
        if parent is None or not parent.is_dir:
            return None
        return parent, path.name

    def write(self, path: Path, *, size: int, moves_mtime: bool) -> int | None:
        """Create or overwrite a file, returning its inode; `None` if a directory is in the way."""
        located = self.parent_and_name(path)
        if located is None:
            return None
        parent, name = located
        found = self.named(parent, name)
        if found is None:
            node = self.new_node(is_dir=False, size=size)
            parent.children[name] = node
            return node.inode
        node = found[1]
        if node.is_dir:
            return None
        node.size = size
        if moves_mtime:
            node.mtime_ns = self.tick()
        return node.inode

    def mkdir(self, path: Path) -> bool:
        located = self.parent_and_name(path)
        if located is None or self.named(*located) is not None:
            return False
        located[0].children[located[1]] = self.new_node(is_dir=True)
        return True

    def remove(self, path: Path) -> bool:
        located = self.parent_and_name(path)
        if located is None or (found := self.named(*located)) is None:
            return False
        del located[0].children[found[0]]
        return True

    def rename(self, source: Path, target: Path) -> bool:
        """Move `source` to `target`, replacing a file there; refused onto a directory or into itself."""
        origin = self.parent_and_name(source)
        destination = self.parent_and_name(target)
        if origin is None or destination is None or (moving := self.named(*origin)) is None:
            return False
        stored, node = moving
        existing = self.named(*destination)
        if existing is not None and existing[1] is node:
            # The target names the source itself: with no hard links in the model, that is
            # a case-only rename in the same directory, which changes the stored name.
            del origin[0].children[stored]
            origin[0].children[destination[1]] = node
            return True
        if existing is not None and (existing[1].is_dir or node.is_dir):
            return False
        if node.is_dir and self.contains(node, destination[0]):
            return False
        del origin[0].children[stored]
        if existing is not None:
            del destination[0].children[existing[0]]
        destination[0].children[destination[1]] = node
        return True

    def contains(self, ancestor: Node, node: Node) -> bool:
        if ancestor is node:
            return True
        return any(self.contains(child, node) for child in ancestor.children.values() if child.is_dir)
