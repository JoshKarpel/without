# The Windows backend's shell against the real `ReadDirectoryChangesW`. What its records
# mean is tested on every platform in `test_directory_changes.py`; these check the
# handles, the overlapped reads, the threads, and how each ends.

import sys

if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    import asyncio
    import ctypes
    import threading
    from collections.abc import AsyncGenerator
    from ctypes import wintypes
    from pathlib import Path

    import pytest
    from without_watch import Hint
    from without_watch import Rescan
    from without_watch import Touched
    from without_watch.handoff import Coalescing
    from without_watch.watcher import Latest
    from without_watch.windows import Overlapped
    from without_watch.windows import Watch
    from without_watch.windows import read_directory_changes
    from without_watch.windows import reading

    STATUS_ACCESS_DENIED = 0xC0000022
    WAIT_OBJECT_0 = 0

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    async def until(hints: AsyncGenerator[Hint], wanted: Hint) -> set[Hint]:
        """Every hint up to and including `wanted`, which has to arrive within a few seconds."""
        seen: set[Hint] = set()
        async with asyncio.timeout(5):
            async for hint in hints:
                seen.add(hint)
                if hint == wanted:
                    break
        return seen

    async def test_the_stream_opens_with_a_rescan_of_every_root(tmp_path: Path) -> None:
        (tmp_path / "first").mkdir()
        (tmp_path / "second").mkdir()
        roots = (tmp_path / "first", tmp_path / "second")
        hints = read_directory_changes(roots, Latest(frozenset(roots)).stream())

        assert {await anext(hints), await anext(hints)} == {Rescan(root) for root in roots}
        await hints.aclose()

    async def test_a_file_written_in_a_subdirectory_is_touched(tmp_path: Path) -> None:
        (tmp_path / "sub").mkdir()
        hints = read_directory_changes((tmp_path,), Latest(frozenset({tmp_path, tmp_path / "sub"})).stream())
        await anext(hints)

        (tmp_path / "sub" / "written.txt").write_text("after the watch")

        await until(hints, Touched(tmp_path / "sub" / "written.txt"))
        await hints.aclose()

    async def test_a_file_root_is_touched_through_its_directory(tmp_path: Path) -> None:
        style = tmp_path / "style.css"
        style.write_text("before the watch")
        hints = read_directory_changes((style,), Latest(frozenset({tmp_path})).stream())
        assert await anext(hints) == Rescan(style)

        style.write_text("after the watch")

        await until(hints, Touched(style))
        await hints.aclose()

    async def test_closing_the_stream_releases_the_handle_on_the_parent(tmp_path: Path) -> None:
        root = tmp_path / "parent" / "watched"
        root.mkdir(parents=True)
        hints = read_directory_changes((root,), Latest(frozenset({root})).stream())
        await anext(hints)

        await hints.aclose()

        (tmp_path / "parent").rename(tmp_path / "moved")

    async def test_a_root_removed_while_watched_is_rescanned(tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        hints = read_directory_changes((root,), Latest(frozenset({root})).stream())
        await anext(hints)

        root.rmdir()

        await until(hints, Rescan(root))
        await hints.aclose()

    async def test_a_root_that_does_not_exist_raises(tmp_path: Path) -> None:
        missing = tmp_path / "missing"
        hints = read_directory_changes((missing,), Latest(frozenset({missing})).stream())

        with pytest.raises(FileNotFoundError, match="CreateFileW"):
            await anext(hints)

    def test_a_file_cannot_be_watched_as_a_directory(tmp_path: Path) -> None:
        (tmp_path / "file.txt").write_text("not a directory")

        with pytest.raises(OSError, match="ReadDirectoryChangesW"):
            Watch.open(tmp_path / "file.txt")

    async def test_a_watch_cancelled_as_its_read_completes_is_not_reissued(tmp_path: Path) -> None:
        watch = Watch.open(tmp_path)
        (tmp_path / "completing.txt").write_text("completes the pending read")
        # The read's event is set when it completes, and stays set: it resets on the next read.
        signalled = await asyncio.to_thread(kernel32.WaitForSingleObject, watch.overlapped.hEvent, 5000)
        assert signalled == WAIT_OBJECT_0
        watch.cancel()

        await asyncio.to_thread(reading, watch, (tmp_path,), Coalescing.on_running_loop())

        assert watch.closed

    async def test_a_read_that_fails_while_the_directory_remains_ends_the_stream(tmp_path: Path) -> None:
        # A read that already completed with an error: `GetOverlappedResult` reports the
        # status in `Internal` without touching the (absent) handle.
        failed = Watch(
            directory=tmp_path,
            handle=0,
            overlapped=Overlapped(Internal=STATUS_ACCESS_DENIED),
            buffer=ctypes.create_string_buffer(16),
            lock=threading.Lock(),
        )
        handoff = Coalescing.on_running_loop()

        await asyncio.to_thread(reading, failed, (tmp_path,), handoff)

        with pytest.raises(PermissionError, match="GetOverlappedResult"):
            await anext(handoff.stream())
