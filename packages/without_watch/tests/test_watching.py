# The whole watcher against the real filesystem: a state machine makes edits in a
# temporary directory that `watch` is watching, through each backend this platform has,
# and after each edit waits for the changes seen so far to add up to a fresh walk.
#
# The model-filesystem properties in `test_core_properties.py` carry the breadth; this
# checks that real events, real settling, and the real name rules (case-insensitive on
# macOS and Windows) reach the same place, so it runs few examples.

import asyncio
import os
import queue
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import assume
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine
from hypothesis.stateful import initialize
from hypothesis.stateful import invariant
from hypothesis.stateful import precondition
from hypothesis.stateful import rule
from without_watch import CONVENTIONAL
from without_watch import Backend
from without_watch import Change
from without_watch import Kind
from without_watch import native
from without_watch import polling
from without_watch import watch

# Names that collide under a case-insensitive filesystem, and one the default prune keeps out.
names = st.sampled_from(["a", "A", "b", "node_modules"])

# How long one edit may take to be reported. Generous, since a loaded CI runner is slow to
# deliver events; a healthy run settles in well under a second.
SETTLE = timedelta(seconds=15)


def swapped(path: Path) -> Path:
    return path.with_name(path.name.swapcase())


def walk(root: Path) -> set[Path]:
    """Every path under `root` the watcher should hold, spelled as the filesystem lists it."""
    found = {root}
    pending = [root]
    while pending:
        for entry in os.scandir(pending.pop()):
            path = Path(entry.path)
            is_dir = entry.is_dir(follow_symlinks=False)
            if not CONVENTIONAL(path, is_dir):
                found.add(path)
                if is_dir:
                    pending.append(path)
    return found


class Watching(RuleBasedStateMachine):
    """
    Edits a real tree while `watch` runs on a thread of its own, folding every batch into
    the set of paths it says exist, and checks that set against a fresh walk after each edit.
    """

    make_backend: Callable[[], Backend]

    def __init__(self) -> None:
        super().__init__()
        self.scratch = Path(tempfile.mkdtemp())
        self.root = self.scratch / "root"
        self.outside = self.scratch / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        self.received: queue.Queue[frozenset[Change] | BaseException] = queue.Queue()
        self.started = threading.Event()
        self.thread = threading.Thread(target=asyncio.run, args=(self.consume(),))
        self.thread.start()
        self.started.wait()
        self.seen: set[Path] = set()
        self.expected: set[Path] = set()
        self.writes = 0

    async def consume(self) -> None:
        self.loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        assert task is not None
        self.task = task
        self.started.set()
        # The prune the walk applies, rather than the default, which also reads the global
        # ignore file of whoever runs the suite.
        batches = watch(self.root, prune=CONVENTIONAL, backend=self.make_backend())
        try:
            async for batch in batches:
                self.received.put(batch)
        except asyncio.CancelledError:
            return  # the teardown's stop
        except Exception as error:  # noqa: BLE001  # pragma: no cover - only a watch that fails reaches it; the invariant raises it
            self.received.put(error)
        finally:
            await batches.aclose()

    def teardown(self) -> None:
        self.loop.call_soon_threadsafe(self.task.cancel)
        self.thread.join(timeout=SETTLE.total_seconds())
        shutil.rmtree(self.scratch)
        assert not self.thread.is_alive(), "the watch did not stop when cancelled"

    def entries(self, under: Path) -> list[Path]:
        return sorted(path for path in walk(under) if path != under)

    def existing(self, data: st.DataObject) -> Path:
        return data.draw(st.sampled_from(self.entries(self.root)), label="existing")

    def vacant(self, data: st.DataObject, under: Path, *, avoiding: Path | None = None) -> Path:
        """
        A path nothing is at (in any spelling the filesystem treats as the same), its parent
        a directory, and outside `avoiding`, so a directory is never moved inside itself.
        """
        directories = [
            path
            for path in [under, *self.entries(under)]
            if path.is_dir() and not (avoiding is not None and (path == avoiding or avoiding in path.parents))
        ]
        parent = data.draw(st.sampled_from(directories), label="parent")
        name = data.draw(names.filter(lambda name: not (parent / name).exists()), label="name")
        return parent / name

    def write(self, path: Path) -> None:
        """A write that always changes the size, so polling sees it too."""
        self.writes += 1
        path.write_text("x" * self.writes)
        self.expected.add(path)

    @initialize(data=st.data())
    def one_of_each_edit(self, data: st.DataObject) -> None:
        """
        Every kind of edit once, in one burst, before the rules run. Each kind then runs in
        every example whichever rules the search goes on to pick, so the coverage gate sees
        each on every platform, and the watch starts with a burst of many edits at once.
        """
        # Two files under names no edit draws, so each edit finds what it needs whichever
        # paths the others drew: a file to write or replace even when the first one made
        # lands under a pruned name, and something left to delete after a rename has carried
        # one of them under a pruned name and a move has taken another out.
        self.write(self.root / "seed")
        self.write(self.root / "spare")
        for edit in (
            self.create_file,
            self.write_file,
            self.replace_a_file_with_a_directory,
            self.make_directories_and_a_file_inside,
            self.rename,
            self.rename_changing_only_case,
            self.move_a_tree_in,
            self.move_a_tree_out,
            self.delete,
        ):
            edit(data)

    @rule(data=st.data())
    def create_file(self, data: st.DataObject) -> None:
        self.write(self.vacant(data, self.root))

    @precondition(lambda self: any(path.is_file() for path in self.entries(self.root)))
    @rule(data=st.data())
    def write_file(self, data: st.DataObject) -> None:
        self.write(data.draw(st.sampled_from([path for path in self.entries(self.root) if path.is_file()])))

    @rule(data=st.data())
    def make_directories_and_a_file_inside(self, data: st.DataObject) -> None:
        directory = self.vacant(data, self.root)
        (directory / "inner").mkdir(parents=True)
        self.write(directory / "inner" / "deep")

    @precondition(lambda self: self.entries(self.root))
    @rule(data=st.data())
    def delete(self, data: st.DataObject) -> None:
        doomed = self.existing(data)
        shutil.rmtree(doomed) if doomed.is_dir() else doomed.unlink()

    @precondition(lambda self: self.entries(self.root))
    @rule(data=st.data())
    def rename(self, data: st.DataObject) -> None:
        source = self.existing(data)
        source.rename(self.vacant(data, self.root, avoiding=source))

    @precondition(lambda self: self.entries(self.root))
    @rule(data=st.data())
    def rename_changing_only_case(self, data: st.DataObject) -> None:
        # On a case-insensitive filesystem the other case is the same entry, renamed in place;
        # on a case-sensitive one it is a rename to a new name, unless that name is taken.
        candidates = [
            path
            for path in self.entries(self.root)
            if not os.path.lexists(swapped(path)) or swapped(path).samefile(path)
        ]
        assume(candidates)
        source = data.draw(st.sampled_from(candidates), label="source")
        source.rename(swapped(source))

    @precondition(lambda self: any(path.is_file() for path in self.entries(self.root)))
    @rule(data=st.data())
    def replace_a_file_with_a_directory(self, data: st.DataObject) -> None:
        replaced = data.draw(st.sampled_from([path for path in self.entries(self.root) if path.is_file()]))
        replaced.unlink()
        replaced.mkdir()

    @rule(data=st.data())
    def move_a_tree_in(self, data: st.DataObject) -> None:
        arriving = self.outside / "arriving"
        (arriving / "inner").mkdir(parents=True)
        (arriving / "inner" / "file").write_text("made outside the root")
        arriving.rename(self.vacant(data, self.root))

    @precondition(lambda self: self.entries(self.root))
    @rule(data=st.data())
    def move_a_tree_out(self, data: st.DataObject) -> None:
        self.existing(data).rename(self.outside / f"left-{self.writes}-{len(list(self.outside.iterdir()))}")

    @invariant()
    def the_changes_seen_add_up_to_the_tree(self) -> None:
        deadline = time.monotonic() + SETTLE.total_seconds()
        reported: set[Path] = set()
        expected = walk(self.root)
        # A write under a pruned name is rightly never reported.
        while self.seen != expected or not self.expected & expected <= reported:
            try:
                batch = self.received.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:  # pragma: no cover - only a watch that misses a change reaches it
                missing = sorted(map(str, expected - self.seen))
                phantom = sorted(map(str, self.seen - expected))
                unreported = sorted(map(str, self.expected & expected - reported))
                raise AssertionError(
                    f"not settled: missing {missing}, phantom {phantom}, unreported {unreported}"
                ) from None
            if isinstance(batch, BaseException):  # pragma: no cover - only a watch that fails reaches it
                raise batch
            for change in batch:
                if change.kind is Kind.REMOVED:
                    self.seen.discard(change.path)
                else:
                    self.seen.add(change.path)
                    reported.add(change.path)
            expected = walk(self.root)
        self.expected.clear()


def machine(name: str, make_backend: Callable[[], Backend]) -> type[Watching]:
    return type(f"Watching{name.title()}", (Watching,), {"make_backend": staticmethod(make_backend)})


backends = [
    pytest.param(lambda: polling(timedelta(milliseconds=150)), id="polling"),
    pytest.param(native, id="native"),
]


# Exempt from the per-test timeout like the core's state machine (see
# `test_core_properties.py`); each wait for a batch is bounded by `SETTLE` instead.
@pytest.mark.timeout(0)
@pytest.mark.parametrize("make_backend", backends)
def test_the_changes_seen_add_up_to_the_tree(make_backend: Callable[[], Backend]) -> None:
    test_case = machine("backend", make_backend).TestCase
    # Derandomized, so the same edits run every time and the coverage gate sees the same
    # branches of this file; the model's properties are where the search is.
    test_case.settings = settings(max_examples=6, stateful_step_count=10, deadline=None, derandomize=True)
    test_case().runTest()
