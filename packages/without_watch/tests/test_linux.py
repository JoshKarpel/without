# The Linux backend's shell against the real kernel. The decisions it carries out are
# tested on every platform in `test_inotify.py`; these check the syscalls and the tasks.

import asyncio
import errno
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import suppress
from pathlib import Path

import pytest
from without_watch import Hint
from without_watch import Rescan
from without_watch import Touched
from without_watch.inotify import WATCHED
from without_watch.linux import Instance
from without_watch.linux import failing_into
from without_watch.linux import inotify
from without_watch.watcher import Latest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux's")


def inotify_fds() -> int:  # pragma: linux only
    """How many inotify instances this process holds open."""
    links = []
    for fd in Path("/proc/self/fd").iterdir():
        # The listing's own fd is listed, and closed by the time it is read.
        with suppress(FileNotFoundError):
            links.append(fd.readlink())
    return links.count(Path("anon_inode:inotify"))


async def until(hints: AsyncGenerator[Hint], wanted: Hint) -> set[Hint]:  # pragma: linux only
    """Every hint up to and including `wanted`, which has to arrive within a few seconds."""
    seen: set[Hint] = set()
    async with asyncio.timeout(5):
        async for hint in hints:
            seen.add(hint)
            if hint == wanted:
                break
    return seen


async def test_each_new_watch_opens_with_a_rescan_of_its_directory(tmp_path: Path) -> None:  # pragma: linux only
    (tmp_path / "inner").mkdir()
    desired = Latest(frozenset({tmp_path, tmp_path / "inner"}))
    hints = inotify((tmp_path,), desired.stream())

    assert {await anext(hints), await anext(hints)} == {Rescan(tmp_path), Rescan(tmp_path / "inner")}
    await hints.aclose()


async def test_a_file_written_in_a_watched_directory_is_touched(tmp_path: Path) -> None:  # pragma: linux only
    desired = Latest(frozenset({tmp_path}))
    hints = inotify((tmp_path,), desired.stream())
    await anext(hints)

    (tmp_path / "written.txt").write_text("after the watch")

    await until(hints, Touched(tmp_path / "written.txt"))
    await hints.aclose()


async def test_a_directory_dropped_from_the_desired_set_is_no_longer_watched(
    tmp_path: Path,
) -> None:  # pragma: linux only
    (tmp_path / "dropped").mkdir()
    desired = Latest(frozenset({tmp_path, tmp_path / "dropped"}))
    hints = inotify((tmp_path,), desired.stream())
    await until(hints, Rescan(tmp_path / "dropped"))
    desired.set(frozenset({tmp_path}))
    (tmp_path / "later").mkdir()
    desired.set(frozenset({tmp_path, tmp_path / "later"}))
    await until(hints, Rescan(tmp_path / "later"))

    (tmp_path / "dropped" / "unseen.txt").write_text("in a directory no longer watched")
    (tmp_path / "seen.txt").write_text("in one still watched, written after")

    assert Touched(tmp_path / "dropped" / "unseen.txt") not in await until(hints, Touched(tmp_path / "seen.txt"))
    await hints.aclose()


async def test_a_directory_that_cannot_be_watched_ends_the_stream_with_its_error(
    tmp_path: Path,
) -> None:  # pragma: linux only
    (tmp_path / "locked").mkdir(mode=0)
    desired = Latest(frozenset({tmp_path, tmp_path / "locked"}))
    hints = inotify((tmp_path,), desired.stream())

    try:
        with pytest.raises(PermissionError, match="locked"):
            await until(hints, Rescan(tmp_path / "never"))
    finally:
        (tmp_path / "locked").chmod(0o700)


async def test_a_task_blocked_on_the_queue_does_not_mask_the_other_tasks_failure() -> None:  # pragma: linux only
    queue: asyncio.Queue[tuple[Hint, ...]] = asyncio.Queue(maxsize=1)
    queue.put_nowait((Rescan(Path("/queued")),))
    full = OSError(errno.ENOSPC, "inotify_add_watch: No space left on device")

    async def blocked() -> None:
        await queue.put((Rescan(Path("/blocked")),))

    async def failing() -> None:
        await asyncio.sleep(0)
        raise full

    reading = asyncio.create_task(failing_into(queue, blocked()))
    reconciling = asyncio.create_task(failing_into(queue, failing()))
    await asyncio.wait({reading, reconciling})

    assert (reading.result(), reconciling.exception()) == (None, full)


async def test_closing_the_stream_closes_its_inotify_instance(tmp_path: Path) -> None:  # pragma: linux only
    before = inotify_fds()
    hints = inotify((tmp_path,), Latest(frozenset({tmp_path})).stream())
    await anext(hints)

    await hints.aclose()

    assert inotify_fds() == before


@pytest.mark.parametrize("vanished", ["gone", "file.txt"])
def test_a_watch_on_what_is_no_longer_a_directory_is_skipped(
    tmp_path: Path, vanished: str
) -> None:  # pragma: linux only
    (tmp_path / "file.txt").write_text("a file, not a directory")
    instance = Instance.open()
    try:
        assert instance.add_watch(tmp_path / vanished, WATCHED) is None
    finally:
        instance.close()


def test_removing_a_watch_the_kernel_already_dropped_is_not_an_error(tmp_path: Path) -> None:  # pragma: linux only
    (tmp_path / "deleted").mkdir()
    instance = Instance.open()
    try:
        wd = instance.add_watch(tmp_path / "deleted", WATCHED)
        assert wd is not None
        (tmp_path / "deleted").rmdir()

        instance.rm_watch(wd)
    finally:
        instance.close()


def test_a_call_on_a_closed_instance_raises(tmp_path: Path) -> None:  # pragma: linux only
    instance = Instance.open()
    instance.close()

    with pytest.raises(OSError, match="inotify_rm_watch") as raised:
        instance.rm_watch(1)

    assert raised.value.errno == errno.EBADF


# `resource` is POSIX's, so this test is defined only where it can be type-checked, and the
# gate measures the `inotify_init1` failure it reaches in `linux.py` rather than its body.
if sys.platform != "win32":  # pragma: no cover
    import resource

    def test_an_instance_that_cannot_be_opened_raises() -> None:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        lowest_free = os.dup(0)
        os.close(lowest_free)
        # A new fd takes the lowest free number, so a limit there leaves none to take.
        resource.setrlimit(resource.RLIMIT_NOFILE, (lowest_free, hard))
        try:
            with pytest.raises(OSError, match="inotify_init1") as raised:
                Instance.open()
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

        assert raised.value.errno == errno.EMFILE
