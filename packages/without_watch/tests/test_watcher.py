import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from without_async.testing import yield_once
from without_streams import Stream
from without_watch import Backend
from without_watch import Change
from without_watch import Hint
from without_watch import Kind
from without_watch import Touched
from without_watch import native
from without_watch import watch
from without_watch.linux import inotify
from without_watch.watcher import Latest


async def test_a_latest_value_streams_its_current_value_at_once() -> None:
    latest = Latest(7)

    assert await anext(latest.stream()) == 7


async def test_a_latest_value_skips_whatever_was_superseded_before_it_was_read() -> None:
    latest = Latest(7)
    values = latest.stream()
    await anext(values)

    latest.set(8)
    latest.set(9)

    assert await anext(values) == 9


@pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux's")
def test_the_native_backend_on_linux_is_inotify() -> None:  # pragma: linux only

    assert native() is inotify


if sys.platform == "darwin":  # pragma: darwin only  # pragma: no branch
    from without_watch.darwin import fsevents

    def test_the_native_backend_on_macos_is_fsevents() -> None:

        assert native() is fsevents


if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    from without_watch.windows import read_directory_changes

    def test_the_native_backend_on_windows_is_read_directory_changes() -> None:

        assert native() is read_directory_changes


def scripted(*hints: Hint, desired: list[frozenset[Path]], closed: list[bool]) -> Backend:
    """A backend that reads a desired set before each hint and once more before it ends."""

    async def backend(roots: tuple[Path, ...], wanted: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
        sets = aiter(wanted)
        try:
            for hint in hints:
                desired.append(await anext(sets))
                yield hint
            desired.append(await anext(sets))
        finally:
            closed.append(True)

    return backend


async def test_by_default_what_git_and_convention_ignore_is_pruned(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("*.log\n")
    (tmp_path / "kept.txt").write_text("tracked")
    (tmp_path / "build.log").write_text("ignored by the .gitignore")
    (tmp_path / "__pycache__").mkdir()

    batches = watch(tmp_path, backend=scripted(desired=[], closed=[]))

    assert await anext(batches) == {
        Change(tmp_path, Kind.ADDED),
        Change(tmp_path / ".gitignore", Kind.ADDED),
        Change(tmp_path / "kept.txt", Kind.ADDED),
    }
    await batches.aclose()


async def test_the_first_batch_is_the_tree_as_it_stands(tmp_path: Path) -> None:
    (tmp_path / "inner").mkdir()
    (tmp_path / "inner" / "file.txt").write_text("in the tree before the watch")

    batches = watch(tmp_path, backend=scripted(desired=[], closed=[]))

    assert await anext(batches) == {
        Change(tmp_path, Kind.ADDED),
        Change(tmp_path / "inner", Kind.ADDED),
        Change(tmp_path / "inner" / "file.txt", Kind.ADDED),
    }
    await batches.aclose()


async def test_a_root_is_reported_at_its_absolute_path_spelled_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "relative").mkdir()
    monkeypatch.chdir(tmp_path)

    batches = watch(Path("relative"), backend=scripted(desired=[], closed=[]))

    assert await anext(batches) == {Change(tmp_path / "relative", Kind.ADDED)}
    await batches.aclose()


async def test_a_root_that_does_not_exist_raises_before_the_first_batch(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="missing"):
        await anext(watch(tmp_path, tmp_path / "missing", backend=scripted(desired=[], closed=[])))


async def test_a_root_that_is_a_symlink_under_another_root_is_followed(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "file.txt").write_text("reached only through the link")
    (outer / "link").symlink_to(tmp_path / "target", target_is_directory=True)

    batches = watch(outer, outer / "link", backend=scripted(desired=[], closed=[]))

    assert await anext(batches) == {
        Change(outer, Kind.ADDED),
        Change(outer / "link", Kind.ADDED),
        Change(outer / "link" / "file.txt", Kind.ADDED),
    }
    await batches.aclose()


async def test_relisting_the_outer_root_leaves_a_symlinked_inner_root_followed(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "file.txt").write_text("reached only through the link")
    (outer / "link").symlink_to(tmp_path / "target", target_is_directory=True)
    sibling = outer / "sibling.txt"
    batches = watch(outer, outer / "link", max_hints=1, backend=scripted(Touched(sibling), desired=[], closed=[]))
    await anext(batches)
    sibling.write_text("made after the first batch")

    assert await anext(batches) == {Change(sibling, Kind.ADDED)}
    await batches.aclose()


async def test_a_burst_that_changes_nothing_yields_no_batch(tmp_path: Path) -> None:
    edited = tmp_path / "edited.txt"
    hints = (Touched(tmp_path.parent / "outside-the-root"), Touched(edited))
    batches = watch(tmp_path, max_hints=1, backend=scripted(*hints, desired=[], closed=[]))
    await anext(batches)
    edited.write_text("made after the first batch")

    assert await anext(batches) == {Change(edited, Kind.ADDED)}
    await batches.aclose()


async def test_the_backend_is_handed_the_directories_of_each_snapshot_until_it_ends(tmp_path: Path) -> None:
    desired: list[frozenset[Path]] = []
    made = tmp_path / "made"
    batches = watch(tmp_path, max_hints=1, backend=scripted(Touched(made), desired=desired, closed=[]))
    await anext(batches)
    made.mkdir()
    await anext(batches)

    with pytest.raises(StopAsyncIteration):
        await anext(batches)

    assert desired == [frozenset({tmp_path}), frozenset({tmp_path, made})]


async def test_closing_the_watch_closes_its_backend(tmp_path: Path) -> None:
    closed: list[bool] = []
    batches = watch(tmp_path, max_hints=1, backend=scripted(Touched(tmp_path / "made"), desired=[], closed=closed))
    await anext(batches)
    (tmp_path / "made").write_text("so that the backend is running when the watch closes")
    await anext(batches)

    await batches.aclose()

    assert closed == [True]


async def test_a_cancellation_while_the_watch_closes_still_closes_its_backend(tmp_path: Path) -> None:
    closed: list[bool] = []
    batches = watch(tmp_path, max_hints=1, backend=scripted(Touched(tmp_path / "made"), desired=[], closed=closed))
    await anext(batches)
    (tmp_path / "made").write_text("so that the backend is running when the watch closes")
    await anext(batches)

    closing = asyncio.ensure_future(batches.aclose())
    await yield_once()  # the close is waiting for the pull task to end
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert closed == [True]
