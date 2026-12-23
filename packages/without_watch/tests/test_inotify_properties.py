from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine
from hypothesis.stateful import invariant
from hypothesis.stateful import precondition
from hypothesis.stateful import rule
from without_watch import Rescan
from without_watch.inotify import Mask
from without_watch.inotify import RawEvent
from without_watch.inotify import ignored
from without_watch.inotify import reconcile
from without_watch.inotify import to_hints

from .kernel import Kernel

ROOT = Path("/root")
ROOTS = (ROOT,)
names = st.sampled_from(["a", "b", "c"])


class Watches(RuleBasedStateMachine):
    """
    Edits a model kernel's directories, and reconciles the watch table against each tree
    the way the backend does: the core's desired set is every directory, and each watch the
    kernel drops reaches the table as an `IGNORED` event, read before the reconcile or after
    it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.kernel = Kernel.of(ROOT)
        self.table = reconcile({}, frozenset(self.kernel.dirs), ROOTS, self.kernel.add_watch).table
        self.unread: set[int] = set()
        self.dirty = False

    def directory(self, data: st.DataObject) -> Path:
        return data.draw(st.sampled_from(sorted(self.kernel.dirs)), label="directory")

    def vacant(self, data: st.DataObject) -> Path:
        """A path where a directory could be made or moved to: nothing there, its parent a directory."""
        parent = self.directory(data)
        return parent / data.draw(names.filter(lambda name: parent / name not in self.kernel.dirs), label="name")

    @rule(data=st.data())
    def mkdir(self, data: st.DataObject) -> None:
        self.kernel.mkdir(self.vacant(data))
        self.dirty = True

    @precondition(lambda self: len(self.kernel.dirs) > 1)
    @rule(data=st.data())
    def delete(self, data: st.DataObject) -> None:
        doomed = data.draw(st.sampled_from(sorted(self.kernel.dirs.keys() - {ROOT})), label="doomed")
        self.unread |= self.kernel.delete(doomed)
        self.dirty = True

    @precondition(lambda self: len(self.kernel.dirs) > 1)
    @rule(data=st.data())
    def rename(self, data: st.DataObject) -> None:
        source = data.draw(st.sampled_from(sorted(self.kernel.dirs.keys() - {ROOT})), label="source")
        target = self.vacant(data)
        if source in (target, *target.parents):  # a directory cannot move inside itself
            return
        self.kernel.rename(source, target)
        self.dirty = True

    @rule(read_first=st.booleans())
    def settle(self, read_first: bool) -> None:
        """
        One burst's reconcile, with the kernel's `IGNORED` events read before it or after it.
        Read after, each is a `Rescan` that brings on another burst and so another reconcile.
        """
        before = dict(self.table)
        held = dict(self.kernel.watches)
        if read_first:
            self.read_ignored()
        reconciled = reconcile(self.table, frozenset(self.kernel.dirs), ROOTS, self.kernel.add_watch)
        for wd in reconciled.remove:
            self.kernel.rm_watch(wd)
        self.table = reconciled.table
        changed = {path for wd, path in self.table.items() if before.get(wd) != path}
        assert {Rescan(path) for path in changed} <= set(reconciled.hints)
        # Read late, an `IGNORED` leaves a deleted directory's watch in the table, and a
        # directory renamed onto its path loses its watch to it until the rescan the
        # `IGNORED` brings re-adds one: correct, just not the same `wd`.
        if read_first:
            alive = set(self.kernel.dirs.values())
            assert {inode: wd for inode, wd in held.items() if inode in alive} == {
                inode: wd for inode, wd in self.kernel.watches.items() if inode in held
            }, "a directory that survived, renamed or not, kept its watch"
        if not read_first and self.read_ignored():
            self.settle(read_first=True)
        self.dirty = False

    def read_ignored(self) -> bool:
        """Read the queued `IGNORED` events as the reader does, saying whether any asked for a rescan."""
        events = [RawEvent(wd, Mask.IGNORED, 0, None) for wd in sorted(self.unread)]
        hints = to_hints(self.table, events, ROOTS)
        self.table = frozendict({wd: path for wd, path in self.table.items() if wd not in ignored(events)})
        self.unread.clear()
        return bool(hints)

    @invariant()
    def a_settled_table_watches_exactly_the_desired_directories(self) -> None:
        if self.dirty:
            return  # edits since the last settle, which the next one catches up with
        assert dict(self.table) == {self.kernel.wd(path): path for path in self.kernel.dirs}
        assert set(self.kernel.watches.values()) == set(self.table)


# Exempt from the per-test timeout like the core's state machine (see `test_core_properties.py`).
@pytest.mark.timeout(0)
def test_the_watches_follow_the_desired_directories_through_renames_and_deletions() -> None:
    test_case = Watches.TestCase
    test_case.settings = settings(max_examples=300, stateful_step_count=25, deadline=timedelta(seconds=2))
    test_case().runTest()
