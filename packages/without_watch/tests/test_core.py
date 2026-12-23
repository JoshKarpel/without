from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from without_watch import EMPTY
from without_watch import Change
from without_watch import Entry
from without_watch import Kind
from without_watch import Rescan
from without_watch import Touched
from without_watch import converge
from without_watch import merge
from without_watch import named
from without_watch import nothing

from .model import EXACT
from .model import Model

TREE = Path("/r")
ROOTS = (TREE,)
CHANGED = TREE / "changed"
UNTOUCHED = TREE / "untouched"


@pytest.mark.parametrize(
    ("earlier", "later", "net"),
    [
        (Kind.ADDED, Kind.MODIFIED, Kind.ADDED),
        (Kind.ADDED, Kind.REMOVED, None),
        (Kind.REMOVED, Kind.ADDED, Kind.MODIFIED),
        (Kind.MODIFIED, Kind.REMOVED, Kind.REMOVED),
        (Kind.MODIFIED, Kind.MODIFIED, Kind.MODIFIED),
        (None, Kind.REMOVED, Kind.REMOVED),
        (Kind.ADDED, None, Kind.ADDED),
    ],
)
def test_merge_nets_one_paths_changes_across_passes(earlier: Kind | None, later: Kind | None, net: Kind | None) -> None:
    def changes(kind: Kind | None) -> frozenset[Change]:
        return frozenset() if kind is None else frozenset({Change(CHANGED, kind)})

    merged = merge(changes(earlier) | {Change(UNTOUCHED, Kind.MODIFIED)}, changes(later))

    assert merged == changes(net) | {Change(UNTOUCHED, Kind.MODIFIED)}


@dataclass(frozen=True, slots=True)
class Racing:
    """The model, with an edit landing just before each listing of one directory."""

    model: Model
    listed: Path
    edit: Callable[[], object]

    def stat(self, path: Path) -> Entry | None:
        return self.model.stat(path)

    def lstat(self, path: Path) -> Entry | None:
        return self.model.lstat(path)

    def scandir(self, path: Path) -> list[tuple[str, Entry]] | None:
        if path == self.listed:
            self.edit()
        return self.model.scandir(path)


def test_a_directory_gone_before_its_walk_lists_it_nets_to_no_change() -> None:
    model = Model(rule=EXACT)
    model.mkdir(TREE)
    start = converge(model, EMPTY, [Rescan(TREE)], ROOTS, nothing)
    model.mkdir(TREE / "brief")
    model.write(TREE / "brief" / "file", size=3, moves_mtime=True)
    racing = Racing(model=model, listed=TREE / "brief", edit=lambda: model.remove(TREE / "brief"))

    applied = converge(racing, start.snapshot, [Touched(TREE / "brief")], ROOTS, nothing)

    assert (applied.changes, applied.snapshot) == (frozenset(), start.snapshot)


def test_a_root_the_snapshot_lost_is_walked_whole_when_a_hint_reaches_under_it() -> None:
    model = Model(rule=EXACT)
    lost = converge(model, EMPTY, [Rescan(TREE)], ROOTS, nothing)
    model.mkdir(TREE)
    model.mkdir(TREE / "back")
    model.write(TREE / "back" / "file", size=5, moves_mtime=True)

    applied = converge(model, lost.snapshot, [Touched(TREE / "back" / "file")], ROOTS, nothing)

    assert applied.changes == {
        Change(TREE, Kind.ADDED),
        Change(TREE / "back", Kind.ADDED),
        Change(TREE / "back" / "file", Kind.ADDED),
    }


def test_a_root_under_another_roots_pruned_directory_is_walked_as_a_root() -> None:
    inner = TREE / "vendored" / "inner"
    roots = (TREE, inner)
    model = Model(rule=EXACT)
    model.mkdir(TREE)
    model.mkdir(TREE / "vendored")
    model.mkdir(inner)
    model.write(inner / "file", size=3, moves_mtime=True)

    start = converge(model, EMPTY, [Rescan(root) for root in roots], roots, named("vendored"))

    assert start.changes == {
        Change(TREE, Kind.ADDED),
        Change(inner, Kind.ADDED),
        Change(inner / "file", Kind.ADDED),
    }


def test_a_root_under_another_roots_pruned_directory_survives_a_rescan_of_both() -> None:
    inner = TREE / "vendored" / "inner"
    roots = (TREE, inner)
    model = Model(rule=EXACT)
    model.mkdir(TREE)
    model.mkdir(TREE / "vendored")
    model.mkdir(inner)
    model.write(inner / "file", size=3, moves_mtime=True)
    start = converge(model, EMPTY, [Rescan(root) for root in roots], roots, named("vendored"))
    model.write(inner / "file", size=5, moves_mtime=True)

    applied = converge(model, start.snapshot, [Rescan(root) for root in roots], roots, named("vendored"))

    assert applied.changes == {Change(inner / "file", Kind.MODIFIED)}
