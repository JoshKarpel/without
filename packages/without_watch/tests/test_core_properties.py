import sys
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine
from hypothesis.stateful import initialize
from hypothesis.stateful import invariant
from hypothesis.stateful import rule
from without_watch import EMPTY
from without_watch import Change
from without_watch import Entry
from without_watch import Hint
from without_watch import Kind
from without_watch import Rescan
from without_watch import Snapshot
from without_watch import Touched
from without_watch import converge
from without_watch import directories
from without_watch import named

from .model import CASELESS
from .model import EXACT
from .model import NORMALIZING
from .model import SHORT_NAMES
from .model import Model
from .model import NameRule

TREE = Path("/r")
LONE = Path("/lone")
OUTSIDE = Path("/outside")
ROOTS = (TREE, LONE)
PRUNED = TREE / "pruned"
prune = named("pruned")

# Names from a small alphabet, so that two names often mean the same entry under a rule
# that ignores case or normalization: `é` is here composed and decomposed.
names = st.lists(st.sampled_from(["a", "A", "b", "\u00e9", "e\u0301"]), min_size=1, max_size=3).map("".join)


def net(before: dict[Path, Entry], after: dict[Path, Entry]) -> set[Path]:
    """Every path whose entry differs between two walks, either side missing included."""
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


class Core(RuleBasedStateMachine):
    """
    Edits a model tree in bursts, and after each burst runs the core on hints a backend may
    honestly report, checking that the snapshot converges on a fresh walk.
    """

    rule_for_names: NameRule

    @initialize(data=st.data())
    def start(self, data: st.DataObject) -> None:
        self.model = Model(rule=self.rule_for_names)
        for directory in (TREE, PRUNED, OUTSIDE):
            self.model.mkdir(directory)
        self.model.write(LONE, size=1, moves_mtime=True)
        for _ in range(data.draw(st.integers(0, 6), label="initial edits")):
            self.create(data)
        self.before = self.model.walk(ROOTS, prune)
        self.same_tick: set[int] = set()

        applied = converge(self.model, EMPTY, [Rescan(root) for root in ROOTS], ROOTS, prune)

        assert applied.snapshot.entries == self.before
        assert applied.changes == {Change(path, Kind.ADDED) for path in self.before}
        self.snapshot = applied.snapshot

    def existing(self, data: st.DataObject, *, under: Path = Path("/")) -> Path | None:
        paths = sorted(self.model.paths(under))
        return data.draw(st.sampled_from(paths), label="existing") if paths else None

    def directory(self, data: st.DataObject) -> Path:
        candidates = [TREE, PRUNED, OUTSIDE] + [
            path for path in self.model.paths() if (node := self.model.find(path)) is not None and node.is_dir
        ]
        return data.draw(st.sampled_from(sorted(candidates)), label="directory")

    @rule(data=st.data())
    def create(self, data: st.DataObject) -> None:
        if data.draw(st.booleans(), label="a directory"):
            self.model.mkdir(self.directory(data) / data.draw(names, label="name"))
        else:
            self.model.write(
                self.directory(data) / data.draw(names, label="name"),
                size=data.draw(st.integers(0, 3)),
                moves_mtime=True,
            )

    @rule(data=st.data(), moves_mtime=st.booleans())
    def write(self, data: st.DataObject, moves_mtime: bool) -> None:
        path = self.existing(data)
        node = None if path is None else self.model.find(path)
        if path is None or node is None or node.is_dir:
            return
        size = node.size + 1 if moves_mtime else node.size
        if (inode := self.model.write(path, size=size, moves_mtime=moves_mtime)) is not None and not moves_mtime:
            self.same_tick.add(inode)

    @rule(data=st.data())
    def remove(self, data: st.DataObject) -> None:
        path = self.existing(data)
        if path is not None and path not in (TREE, OUTSIDE):
            self.model.remove(path)

    @rule(data=st.data())
    def rename(self, data: st.DataObject) -> None:
        source = self.existing(data)
        if source is None or source in (TREE, OUTSIDE):
            return
        if data.draw(st.booleans(), label="only the case"):
            self.model.rename(
                source,
                source.with_name(
                    data.draw(st.sampled_from([source.name.upper(), source.name.lower(), source.name.swapcase()]))
                ),
            )
        else:
            self.model.rename(source, self.directory(data) / data.draw(names, label="name"))

    @rule(data=st.data())
    def replace_a_file_with_a_directory(self, data: st.DataObject) -> None:
        path = self.existing(data)
        node = None if path is None else self.model.find(path)
        if path is not None and node is not None and not node.is_dir:
            self.model.remove(path)
            self.model.mkdir(path)

    @rule(data=st.data(), depth=st.integers(1, 3))
    def make_directories_then_write_inside(self, data: st.DataObject, depth: int) -> None:
        path = self.directory(data)
        for _ in range(depth):
            path /= data.draw(names, label="name")
            self.model.mkdir(path)
        self.model.write(path / "f", size=2, moves_mtime=True)

    @rule()
    def remove_and_recreate_a_root(self) -> None:
        self.model.remove(TREE)
        self.model.mkdir(TREE)
        self.model.remove(LONE)
        self.model.write(LONE, size=4, moves_mtime=True)

    @rule(data=st.data())
    def settle(self, data: st.DataObject) -> None:
        after = self.model.walk(ROOTS, prune)
        hints = data.draw(self.honest_hints(after), label="hints")

        applied = converge(self.model, self.snapshot, hints, ROOTS, prune)

        assert applied.snapshot.entries == after
        assert applied.snapshot == Snapshot.of(after)
        kinds = {change.path: change.kind for change in applied.changes}
        assert {path for path, kind in kinds.items() if kind is Kind.ADDED} == after.keys() - self.before.keys()
        assert {path for path, kind in kinds.items() if kind is Kind.REMOVED} == self.before.keys() - after.keys()
        modified = {path for path, kind in kinds.items() if kind is Kind.MODIFIED}
        changed = {path for path in self.before.keys() & after.keys() if self.before[path] != after[path]}
        assert changed <= modified
        touched = {
            entry.inode
            for hint in hints
            if isinstance(hint, Touched) and (entry := self.model.lstat(hint.path)) is not None
        }
        assert all(after[path].inode in touched and not after[path].is_dir for path in modified - changed)

        self.before, self.snapshot, self.same_tick = after, applied.snapshot, set()

    @invariant()
    def watches_every_directory_held(self) -> None:
        held = {path for path, entry in self.snapshot.entries.items() if entry.is_dir}
        files = {
            root.parent for root in ROOTS if root in self.snapshot.entries and not self.snapshot.entries[root].is_dir
        }
        assert directories(self.snapshot, ROOTS) == held | files

    def honest_hints(self, after: dict[Path, Entry]) -> st.SearchStrategy[list[Hint]]:
        """
        The hints a backend may report for the burst: every path in the net difference, and
        every file written within one mtime tick, is named by a `Touched` in some spelling
        the rule treats as the same (the stored one, at least once, for a path that came into
        existence), or covered by a `Rescan` of an ancestor in any spelling, or left out when
        it lies under a directory the burst created, replaced, or removed, which the core
        reaches on its own. Duplicates and spurious hints are mixed in.
        """
        before = self.before
        written = {path for path, entry in after.items() if entry.inode in self.same_tick and not entry.is_dir}
        targets = net(before, after) | written
        arrived = {path for path in after if path not in before or before[path].inode != after[path].inode}
        reached = {
            path
            for path in targets
            if (path in arrived and after[path].is_dir)
            or (path in before and before[path].is_dir and path not in arrived)
        }

        def spell(path: Path) -> st.SearchStrategy[Path]:
            root = next(root for root in ROOTS if path == root or root in path.parents)
            parts = path.relative_to(root).parts
            spelled: list[st.SearchStrategy[str]] = []
            for depth, part in enumerate(parts):
                prefix = root.joinpath(*parts[: depth + 1])
                entry = after.get(prefix) or before.get(prefix)
                inode = entry.inode if entry is not None else 0
                spelled.append(st.sampled_from(self.rule_for_names.variants(part, inode)))
            return st.tuples(*spelled).map(lambda chosen: root.joinpath(*chosen))

        def hint_for(path: Path) -> st.SearchStrategy[list[Hint]]:
            covered = any(ancestor in reached for ancestor in path.parents)
            ancestors = [
                ancestor for ancestor in (path, *path.parents) if ancestor in (path, TREE) or TREE in ancestor.parents
            ]
            touch: st.SearchStrategy[Hint] = st.just(Touched(path)) if path in arrived else spell(path).map(Touched)
            rescan: st.SearchStrategy[Hint] = st.sampled_from(ancestors).flatmap(spell).map(Rescan)
            options: list[st.SearchStrategy[list[Hint]]] = [
                touch.map(lambda hint: [hint]),
                rescan.map(lambda hint: [hint]),
            ]
            if covered:
                options.append(st.just([]))
            return st.one_of(options)

        known = sorted(before.keys() | after.keys() | set(self.model.paths(OUTSIDE)) | set(self.model.paths(PRUNED)))
        spurious = st.lists(
            st.one_of(
                st.sampled_from(known).map(Touched),
                st.sampled_from(known).map(Rescan),
                names.map(lambda name: Touched(TREE / name / name)),
            ),
            max_size=3,
        )
        return st.tuples(st.tuples(*(hint_for(path) for path in sorted(targets))), spurious, st.booleans()).map(
            lambda drawn: [hint for hints in drawn[0] for hint in hints] * (2 if drawn[2] else 1) + drawn[1]
        )


def machine(rule_for_names: NameRule) -> type[Core]:
    return type(f"Core{rule_for_names.name.title()}", (Core,), {"rule_for_names": rule_for_names})


# `WindowsPath` compares paths ignoring case, so on Windows the snapshot cannot hold two names
# differing only in case, and a case-sensitive directory there is outside what the watcher sees.
rules = [CASELESS, NORMALIZING, SHORT_NAMES] + ([] if sys.platform == "win32" else [EXACT])


# Exempt from the suite's per-test timeout for the reason `packages/conftest.py` exempts every
# `@given` test: the duration is the example count times the body. The conftest recognizes
# `@given`, which a state machine's test case is not, so the exemption is spelled out here,
# and Hypothesis's per-step `deadline` stands in for what the timeout would have caught.
@pytest.mark.timeout(0)
@pytest.mark.parametrize("rule_for_names", rules, ids=lambda rule: rule.name)
def test_the_snapshot_converges_on_the_filesystem(rule_for_names: NameRule) -> None:
    test_case = machine(rule_for_names).TestCase
    test_case.settings = settings(max_examples=150, stateful_step_count=30, deadline=timedelta(seconds=2))
    test_case().runTest()
