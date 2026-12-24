# The platform-independent core: a snapshot of the watched tree, and the passes that
# turn a burst of hints into the next snapshot and the `Change`s between them. `plan`,
# `apply`, `unexplored`, and `merge` are pure; `observe` is the only I/O, through a
# `Filesystem` it is handed, so the whole core runs against a model in tests.
#
# Every spelling in the snapshot comes from the filesystem, never from a hint: a hint
# may name a path in another case or by a short name, and trusting it would leave a
# second key for one file. So a hinted path the snapshot does not hold is looked up in a
# listing of its nearest held ancestor and matched by inode.

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from itertools import takewhile
from pathlib import Path
from typing import Protocol
from typing import assert_never

from without_watch.changes import Change
from without_watch.changes import Kind
from without_watch.changes import Prune
from without_watch.hints import Hint
from without_watch.hints import Rescan
from without_watch.hints import Touched


@dataclass(frozen=True, slots=True)
class Entry:
    """
    What `lstat` says about one path.

    A directory's `size` and `mtime_ns` are zero: both move whenever an entry inside it is
    added or removed, which that entry's own `Change` reports, and keeping them would report
    the directory `MODIFIED` on one backend and not another for the same edit.
    """

    inode: int
    size: int
    mtime_ns: int
    is_dir: bool

    def settled(self) -> Entry:
        """The entry with a directory's size and modification time zeroed."""
        if not self.is_dir:
            return self
        return Entry(inode=self.inode, size=0, mtime_ns=0, is_dir=True)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """
    The watched tree: every path held, and each held directory's held children.

    The children index lets a pass find what lies under a path without scanning every
    entry, and `apply` patches it rather than rebuilding it, since rebuilding costs a
    `Path.parent` per held path on every pass.
    """

    entries: frozendict[Path, Entry]
    children: frozendict[Path, frozenset[Path]]

    @classmethod
    def of(cls, entries: Mapping[Path, Entry]) -> Snapshot:
        """The snapshot holding `entries`, with its children index built from them."""
        children: dict[Path, set[Path]] = {path: set() for path, entry in entries.items() if entry.is_dir}
        for path in entries:
            if (siblings := children.get(path.parent)) is not None and path.parent != path:
                siblings.add(path)
        return cls(
            entries=frozendict(entries),
            children=frozendict({path: frozenset(held) for path, held in children.items()}),
        )

    def descendants(self, path: Path) -> Iterator[Path]:
        """Everything held under `path`, not including `path` itself."""
        pending = list(self.children.get(path, ()))
        while pending:
            child = pending.pop()
            yield child
            pending.extend(self.children.get(child, ()))


EMPTY = Snapshot.of({})


class Depth(IntEnum):
    """How much of a region a survey reads, shallowest first."""

    ENTRY = 1  # stat the path
    LISTING = 2  # stat the path and its direct children
    TREE = 3  # stat everything under it


@dataclass(frozen=True, slots=True)
class Survey:
    """What a pass reads: regions of the filesystem, and how to resolve hints not held."""

    regions: frozendict[Path, Depth]
    touched: frozenset[Path]
    """Held paths a `Touched` hint named, which count as modified even if their stat did not move."""
    lookups: frozendict[Path, frozenset[Hint]]
    """Hints naming paths the snapshot does not hold, by the held ancestor whose listing spells them."""


class Filesystem(Protocol):
    """
    The calls a survey makes: the operating system's in production, and a model with its
    own rules for when two names are the same in tests.
    """

    def stat(self, path: Path) -> Entry | None:
        """The entry at `path`, following a symlink, or `None` if nothing is there."""
        ...

    def lstat(self, path: Path) -> Entry | None:
        """The entry at `path` itself, or `None` if nothing is there."""
        ...

    def scandir(self, path: Path) -> Iterable[tuple[str, Entry]] | None:
        """Each name in the directory at `path` with its `lstat` entry, or `None` if it is not a directory."""
        ...


@dataclass(frozen=True, slots=True)
class Observation:
    """What a survey found: everything inside each surveyed region, as it is now."""

    survey: Survey
    entries: frozendict[Path, Entry]
    touched: frozenset[Path]
    """Paths a `Touched` hint named, in the filesystem's spelling."""
    unwalked: frozenset[Path]
    """Directories a lookup reached past, which the next pass walks."""


@dataclass(frozen=True, slots=True)
class Applied:
    snapshot: Snapshot
    changes: frozenset[Change]


def plan(snapshot: Snapshot, hints: Iterable[Hint], roots: tuple[Path, ...]) -> Survey:
    """
    The least survey that answers every hint.

    A `Touched` path the snapshot holds is an `ENTRY`, and a `Rescan` of a root is a `TREE`.
    Any other hint is a lookup under a `LISTING` of the nearest ancestor the snapshot holds
    (for a `Rescan`, the nearest above the rescanned path), or of the root when it holds
    none, which the survey resolves to the
    listed child the hint means, and a `Rescan`'s match is walked by the next pass. So a walk
    always starts from a spelling a listing supplied: a held path stat'd in its own spelling
    succeeds on a case-insensitive filesystem even after a case-only rename, and walking it
    would keep the stale spelling. A root is surveyed in the caller's spelling. Hints
    outside the roots are dropped, and a region another region already reads (anything
    under a `TREE`, a child of a `LISTING`) is subsumed.

    Nothing here asks the prune: a hint may spell a path differently from the filesystem
    (`pruned` for a directory stored as `PRUNED`), so only a spelling a listing supplied is
    pruned, in `observe`. A hint under a pruned directory costs a listing of its nearest
    held ancestor, which finds nothing new.
    """
    regions: dict[Path, Depth] = {}
    touched: set[Path] = set()
    lookups: defaultdict[Path, set[Hint]] = defaultdict(set)

    def widen(path: Path, depth: Depth) -> None:
        regions[path] = max(depth, regions.get(path, depth))

    for hint in hints:
        root = containing_root(hint.path, roots)
        if root is None:
            continue
        match hint:
            case Rescan(path) if path == root:
                widen(root, Depth.TREE)
                continue
            case Rescan(path):
                held = anchor(snapshot, path.parent, root)
            case Touched(path):
                held = anchor(snapshot, path, root)
            case _ as unreachable:
                assert_never(unreachable)
        if isinstance(hint, Touched) and held == hint.path:
            widen(held, Depth.ENTRY)
            touched.add(held)
        else:
            widen(held, Depth.LISTING)
            lookups[held].add(hint)

    return Survey(
        # A root is never subsumed: another root's walk would `lstat` and prune it like any
        # other child, or not reach it at all under a pruned directory.
        regions=frozendict(
            {path: depth for path, depth in regions.items() if path in roots or not subsumed(path, depth, regions)}
        ),
        touched=frozenset(touched),
        lookups=frozendict({held: frozenset(named) for held, named in lookups.items()}),
    )


def containing_root(path: Path, roots: tuple[Path, ...]) -> Path | None:
    """The deepest root `path` is or lies under, if any."""
    containing = [root for root in roots if path == root or root in path.parents]
    return max(containing, key=lambda root: len(root.parts), default=None)


def anchor(snapshot: Snapshot, path: Path, root: Path) -> Path:
    """The nearest of `path` and its ancestors up to `root` that the snapshot holds, or `root` itself."""
    current = path
    while current != root and current not in snapshot.entries:
        current = current.parent
    return current


def subsumed(path: Path, depth: Depth, regions: Mapping[Path, Depth]) -> bool:
    """Whether another region already reads `path` to `depth`."""
    if depth is Depth.ENTRY and regions.get(path.parent, Depth.ENTRY) > Depth.ENTRY and path.parent != path:
        return True
    return any(regions.get(ancestor) is Depth.TREE for ancestor in path.parents)


def observe(filesystem: Filesystem, survey: Survey, roots: tuple[Path, ...], prune: Prune) -> Observation:
    """
    The I/O half of a pass: `lstat` and list each region (following a symlink only at a
    root), skipping whatever `prune` rejects, then resolve each lookup to the listed child
    whose inode matches the hinted path's.
    """
    entries: dict[Path, Entry] = {}
    listed: dict[Path, list[Path]] = {}

    def record(path: Path) -> Entry | None:
        found = filesystem.stat(path) if path in roots else filesystem.lstat(path)
        if found is None or (path not in roots and prune(path, found.is_dir)):
            return None
        entries[path] = found.settled()
        return entries[path]

    def list_children(path: Path) -> list[Path]:
        listing = filesystem.scandir(path)
        if listing is None:  # gone between its stat and its listing
            del entries[path]
            return []
        kept = []
        for name, listed_entry in listing:
            child = path / name
            # A root listed under another root keeps a root's rules: followed if it is a
            # symlink, and never pruned.
            found = filesystem.stat(child) if child in roots else listed_entry
            if found is None or (child not in roots and prune(child, found.is_dir)):
                continue
            entries[child] = found.settled()
            kept.append(child)
        listed[path] = kept
        return kept

    for path, depth in survey.regions.items():
        found = record(path)
        if found is None or not found.is_dir or depth is Depth.ENTRY:
            continue
        pending = [path]
        while pending:
            children = list_children(pending.pop())
            if depth is Depth.TREE:
                pending.extend(child for child in children if entries[child].is_dir)

    entries = listed_spellings(entries, listed, roots)
    # A listing made under a stale spelling went with it, and its lookups with it: the
    # directory's listed spelling is new to the snapshot, so the next pass walks it.
    listed = {path: children for path, children in listed.items() if path in entries}
    touched = set(survey.touched)
    unwalked: set[Path] = set()
    for held, hints in survey.lookups.items():
        if (listing := listed.get(held)) is None:
            continue
        for hint in hints:
            child = held / hint.path.relative_to(held).parts[0]
            # A hint naming the child itself touches it; one reaching past it (or rescanning
            # it) has the next pass walk it, and says nothing about a write if it is a file.
            names_child = isinstance(hint, Touched) and hint.path == child
            for match in matches(filesystem, child, listing, entries):
                if names_child:
                    touched.add(match)
                elif entries[match].is_dir:
                    unwalked.add(match)

    return Observation(
        survey=survey,
        entries=frozendict(entries),
        touched=frozenset(touched),
        unwalked=frozenset(unwalked),
    )


def listed_spellings(
    entries: dict[Path, Entry], listed: Mapping[Path, list[Path]], roots: tuple[Path, ...]
) -> dict[Path, Entry]:
    """
    `entries` without any path that a listing of its parent, or of an ancestor's parent, does
    not spell that way. A region stat'd in a stale spelling (a held name the filesystem now
    stores in another case) records under that spelling, and the listing is the authority.
    Roots keep the caller's spelling whatever a listing says, and so does everything under
    a root above it: a root nested under another root's pruned directory is missing from
    that directory's parent's listing, which says nothing about the root's own spelling.
    """
    spelled = {parent: set(children) for parent, children in listed.items()}

    def misspelled(path: Path) -> bool:
        return (siblings := spelled.get(path.parent)) is not None and path not in siblings

    def stale(path: Path) -> bool:
        return any(misspelled(step) for step in below_root(path, roots))

    # A listed child is spelled as its listing gives it, so only its directory is in question,
    # which is checked once: building the ancestors of every child costs more than listing them.
    children = {child for listing in spelled.values() for child in listing}
    dropped = {path for path in entries.keys() - children if stale(path)}
    dropped.update(child for parent in listed if stale(parent) for child in spelled[parent] if child not in roots)
    return {path: entry for path, entry in entries.items() if path not in dropped} if dropped else entries


def below_root(path: Path, roots: tuple[Path, ...]) -> Iterator[Path]:
    """`path` and its ancestors, stopping before the nearest root that is or holds it."""
    return takewhile(lambda step: step not in roots, (path, *path.parents))


def matches(filesystem: Filesystem, named: Path, children: list[Path], entries: Mapping[Path, Entry]) -> set[Path]:
    """
    The listed children `named` means: itself when listed in that spelling, else whichever
    share its inode (more than one only for hard links, which change together).
    """
    if named in entries:
        return {named}
    found = filesystem.lstat(named)
    if found is None:
        return set()
    return {child for child in children if entries[child].inode == found.inode}


def apply(snapshot: Snapshot, observation: Observation) -> Applied:
    """
    Replace each surveyed region in the snapshot with what was observed, and report what
    differs. A region's reach is the path for an `ENTRY`, the path and its held children
    for a `LISTING`, and everything held under it for a `TREE`; a held directory the pass
    found gone, or no longer a directory, takes everything held under it along.
    """
    scope: set[Path] = set()
    for path, depth in observation.survey.regions.items():
        scope.add(path)
        match depth:
            case Depth.ENTRY:
                pass
            case Depth.LISTING:
                scope.update(snapshot.children.get(path, ()))
            case Depth.TREE:
                scope.update(snapshot.descendants(path))
            case _ as unreachable:
                assert_never(unreachable)
    observed = observation.entries
    for path in list(scope):
        if path in snapshot.children and not is_directory(observed.get(path)):
            scope.update(snapshot.descendants(path))

    entries = {path: entry for path, entry in snapshot.entries.items() if path not in scope} | observed
    changes = frozenset(
        change
        for path in scope | observed.keys()
        if (change := compare(path, snapshot.entries.get(path), observed.get(path), observation.touched)) is not None
    )
    return Applied(snapshot=Snapshot(frozendict(entries), reindex(snapshot, scope, observed, entries)), changes=changes)


def is_directory(entry: Entry | None) -> bool:
    return entry is not None and entry.is_dir


def compare(path: Path, before: Entry | None, after: Entry | None, touched: frozenset[Path]) -> Change | None:
    """The change at `path` between two entries, a touched file counting as modified."""
    if before is None:
        return None if after is None else Change(path, Kind.ADDED)
    if after is None:
        return Change(path, Kind.REMOVED)
    if before != after or (path in touched and not after.is_dir):
        return Change(path, Kind.MODIFIED)
    return None


def reindex(
    snapshot: Snapshot, scope: set[Path], observed: Mapping[Path, Entry], entries: Mapping[Path, Entry]
) -> frozendict[Path, frozenset[Path]]:
    """The children index after replacing `scope` with `observed`, patching only the buckets they touch."""
    children = {
        path: held for path, held in snapshot.children.items() if path not in scope or is_directory(observed.get(path))
    }
    children |= {path: frozenset() for path, entry in observed.items() if entry.is_dir and path not in children}
    leaving: defaultdict[Path, set[Path]] = defaultdict(set)
    arriving: defaultdict[Path, set[Path]] = defaultdict(set)
    for path in scope:
        leaving[path.parent].add(path)
    for path in observed:
        arriving[path.parent].add(path)
    for parent in leaving.keys() | arriving.keys():
        if parent in children and parent != parent.parent:
            children[parent] = (children[parent] - leaving[parent]) | arriving[parent]
    return frozendict(children)


def unexplored(observation: Observation, applied: Applied) -> Survey:
    """
    A `TREE` for every directory the last pass added or replaced, and every one a lookup
    reached past, that the pass did not already walk and that lies under no other such
    directory, so the next pass reads each whole and none twice.
    """
    regions = observation.survey.regions
    fresh = {change.path for change in applied.changes if change.kind is not Kind.REMOVED} | observation.unwalked
    walking = {
        path
        for path in fresh
        if is_directory(applied.snapshot.entries.get(path))
        and not any(regions.get(walked) is Depth.TREE for walked in (path, *path.parents))
    }
    return Survey(
        # A directory under another being walked is walked with it, not again on its own.
        regions=frozendict(
            {path: Depth.TREE for path in walking if not any(parent in walking for parent in path.parents)}
        ),
        touched=frozenset(),
        lookups=frozendict(),
    )


def merge(earlier: frozenset[Change], later: frozenset[Change]) -> frozenset[Change]:
    """
    One net `Change` per path across the passes of one burst, measured against the snapshot
    the burst began with: added then modified is added, added then removed is nothing,
    removed then added is modified, and modified then removed is removed.
    """
    kinds = {change.path: change.kind for change in earlier}
    for change in later:
        match kinds.get(change.path), change.kind:
            case None, kind:
                kinds[change.path] = kind
            case Kind.ADDED, Kind.REMOVED:
                del kinds[change.path]
            case Kind.REMOVED, Kind.ADDED:
                kinds[change.path] = Kind.MODIFIED
            case Kind.MODIFIED, Kind.REMOVED:
                kinds[change.path] = Kind.REMOVED
            case _:
                # The earlier kind stands: added then modified is still added, and a later
                # pass cannot find a removed path removed again or an added one added again.
                pass
    return frozenset(Change(path, kind) for path, kind in kinds.items())


def converge(
    filesystem: Filesystem, snapshot: Snapshot, hints: Iterable[Hint], roots: tuple[Path, ...], prune: Prune
) -> Applied:
    """
    Every pass one burst of hints needs: survey what they name, then walk whatever that
    found new, until a pass finds nothing left unwalked.
    """
    changes: frozenset[Change] = frozenset()
    survey = plan(snapshot, hints, roots)
    while survey.regions:
        observation = observe(filesystem, survey, roots, prune)
        applied = apply(snapshot, observation)
        snapshot, changes = applied.snapshot, merge(changes, applied.changes)
        survey = unexplored(observation, applied)
    return Applied(snapshot=snapshot, changes=changes)


def directories(snapshot: Snapshot, roots: tuple[Path, ...]) -> frozenset[Path]:
    """Every directory the snapshot holds, and the parent of each root that is a file."""
    files = {root.parent for root in roots if root in snapshot.entries and root not in snapshot.children}
    return frozenset(snapshot.children) | files
