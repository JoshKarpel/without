# The Windows backend's shell: a recursive `ReadDirectoryChangesW` on a handle per watched
# directory, through `ctypes` since the stdlib has no binding. What a record means is
# decided in `directory_changes.py`; this file only opens, reads, cancels, and closes.
#
# Each read is overlapped: the first is issued before the backend reports its watch in
# place, which is the moment changes start collecting in the handle's buffer, and a thread
# per directory then blocks on each read's completion, reissues it, and hands the records
# over. `CancelIoEx` ends a blocked wait, which completes with `ERROR_OPERATION_ABORTED`.
#
# Its body is defined only on Windows, which is how mypy type-checks it there (`WinDLL`
# and `wintypes` exist only there) and skips it elsewhere; the coverage gate measures it
# only there too (`win32 only`).

from __future__ import annotations

import sys

if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    import asyncio
    import ctypes
    import threading
    from collections.abc import AsyncGenerator
    from ctypes import wintypes
    from dataclasses import dataclass
    from pathlib import Path

    from without_async import settled
    from without_streams import Stream

    from without_watch.directory_changes import parse
    from without_watch.directory_changes import to_hints
    from without_watch.handoff import Coalescing
    from without_watch.hints import Hint
    from without_watch.hints import Rescan
    from without_watch.hints import covering
    from without_watch.hints import recursive_watches

    # One read's buffer. 64 KiB is the most a read of a directory on a network share can
    # return; a burst past it overflows into a zero-byte read, which is a rescan.
    BUFFER_SIZE = 64 * 1024

    FILE_LIST_DIRECTORY = 0x0001
    SHARE_ALL = 0x1 | 0x2 | 0x4  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
    OPEN_EXISTING = 3
    BACKUP_SEMANTICS = 0x02000000  # FILE_FLAG_BACKUP_SEMANTICS, which a directory handle needs
    OVERLAPPED_IO = 0x40000000  # FILE_FLAG_OVERLAPPED
    INVALID_HANDLE = ctypes.c_void_p(-1).value

    # Everything that can change an entry's stat or the names in a directory:
    # FILE_NOTIFY_CHANGE_FILE_NAME, DIR_NAME, ATTRIBUTES, SIZE, LAST_WRITE, CREATION, SECURITY.
    NOTIFY = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x40 | 0x100

    ERROR_OPERATION_ABORTED = 995

    class Overlapped(ctypes.Structure):
        """`OVERLAPPED`, its offset union flattened, since a directory read has no offset."""

        _fields_ = (
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.ReadDirectoryChangesW.restype = wintypes.BOOL
    kernel32.ReadDirectoryChangesW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(Overlapped),
        ctypes.c_void_p,
    ]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL
    kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(Overlapped),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(Overlapped)]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def failure(call: str, directory: Path) -> OSError:
        """The `OSError` for the error a kernel32 call just left, naming the directory."""
        code = ctypes.get_last_error()
        # Given `winerror`, `OSError` derives the errno and the subclass from it.
        return OSError(0, f"{call}: {ctypes.FormatError(code)}", str(directory), code)

    @dataclass(slots=True)
    class Watch:
        """
        One directory's handle, its read's buffer and `OVERLAPPED`, and whether it has
        been cancelled or closed yet.

        The thread that waits on the read owns the handle and closes it on its way out,
        once no read is pending, since the kernel writes into the buffer until the read
        completes. `cancel` comes from the loop, so the lock orders it against the
        thread's reissue (a cancel landing between one read's completion and the next
        read would otherwise cancel nothing and leave the thread blocked) and keeps it
        off a closed handle, whose value Windows may have handed to something else.
        """

        directory: Path
        handle: int
        overlapped: Overlapped
        buffer: ctypes.Array[ctypes.c_char]
        lock: threading.Lock
        cancelled: bool = False
        closed: bool = False

        @classmethod
        def open(cls, directory: Path) -> Watch:
            """A handle on `directory` with its first read issued, so changes from here on collect."""
            handle = kernel32.CreateFileW(
                str(directory),
                FILE_LIST_DIRECTORY,
                SHARE_ALL,
                None,
                OPEN_EXISTING,
                BACKUP_SEMANTICS | OVERLAPPED_IO,
                None,
            )
            if handle == INVALID_HANDLE:
                raise failure("CreateFileW", directory)
            overlapped = Overlapped()
            overlapped.hEvent = kernel32.CreateEventW(None, True, False, None)
            watch = cls(
                directory=directory,
                handle=handle,
                overlapped=overlapped,
                buffer=ctypes.create_string_buffer(BUFFER_SIZE),
                lock=threading.Lock(),
            )
            try:
                watch.issue()
            except OSError:
                watch.close()
                raise
            return watch

        def issue(self) -> bool:
            """
            Start the next read, which completes when changes arrive or it is cancelled,
            unless the watch is already cancelled, which is `False`.
            """
            with self.lock:
                if self.cancelled:
                    return False
                if not kernel32.ReadDirectoryChangesW(
                    self.handle,
                    self.buffer,
                    len(self.buffer),
                    True,
                    NOTIFY,
                    None,
                    ctypes.byref(self.overlapped),
                    None,
                ):
                    raise failure("ReadDirectoryChangesW", self.directory)
                return True

        def wait(self) -> bytes:
            """
            What the pending read returned, empty when the kernel's buffer overflowed.

            A cancelled read raises `OSError` with `winerror` `ERROR_OPERATION_ABORTED`.
            """
            returned = wintypes.DWORD()
            if not kernel32.GetOverlappedResult(
                self.handle, ctypes.byref(self.overlapped), ctypes.byref(returned), True
            ):
                raise failure("GetOverlappedResult", self.directory)
            return self.buffer.raw[: returned.value]

        def cancel(self) -> None:
            """End the pending read, which its waiting thread sees as `ERROR_OPERATION_ABORTED`."""
            with self.lock:
                self.cancelled = True
                if not self.closed:
                    kernel32.CancelIoEx(self.handle, None)

        def close(self) -> None:
            """Close the handle; called once, by whichever of `open` and `reading` holds it last."""
            with self.lock:
                self.closed = True
                kernel32.CloseHandle(self.handle)
                kernel32.CloseHandle(self.overlapped.hEvent)

    def reading(watch: Watch, roots: tuple[Path, ...], handoff: Coalescing) -> None:
        """
        Wait on each read of `watch`, reissue it, and offer the hints it stands for, until
        it is cancelled.

        A read or reissue that fails because the directory is gone (a root removed while
        watched) is the rescans covering it, after which nothing is left to watch there;
        any other failure ends the stream with it.
        """
        try:
            while True:
                try:
                    data = watch.wait()
                    if not watch.issue():
                        return
                except OSError as error:
                    if error.winerror == ERROR_OPERATION_ABORTED:
                        return
                    if watch.directory.is_dir():
                        raise
                    handoff.offer(covering(watch.directory, roots))
                    return
                handoff.offer(to_hints(watch.directory, parse(data) if data else None, roots))
        except Exception as error:  # noqa: BLE001 - carried across the thread to the stream's reader
            handoff.fail(error)
        finally:
            watch.close()

    async def read_directory_changes(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncGenerator[Hint]:
        """
        The Windows backend: a recursive `ReadDirectoryChangesW` on each root that is a
        directory and each file root's directory, and the hints its records stand for.

        It opens with a `Rescan` of every root once every directory's first read is
        issued. Only the first desired set is read, for which directories to watch: the
        reads recurse on their own. While it runs, each watched directory's handle keeps
        the directories above it from being renamed or removed.
        """
        watched = recursive_watches(await anext(aiter(desired)), roots)
        handoff = Coalescing.on_running_loop()
        watches: list[Watch] = []
        threads: list[threading.Thread] = []
        try:
            for directory in watched:
                # The open runs on in its thread through a cancellation,
                # so it is waited out and its handle closed, or nothing would close it.
                opening = asyncio.ensure_future(asyncio.to_thread(Watch.open, directory))
                try:
                    watch = await settled(opening)
                except (
                    asyncio.CancelledError
                ):  # pragma: no cover - a cancellation landing mid-open, which no test can time
                    if opening.exception() is None:
                        opening.result().close()
                    raise
                watches.append(watch)
                thread = threading.Thread(
                    target=reading, args=(watch, roots, handoff), name=f"without-watch {directory}", daemon=True
                )
                thread.start()
                threads.append(thread)
            for root in roots:
                yield Rescan(root)
            async for hint in handoff.stream():
                yield hint
        finally:
            for watch in watches:
                watch.cancel()
            # Each thread closes its handle on the way out, and a caller that removes the
            # tree next needs the handles gone first.
            await asyncio.to_thread(join, threads)

    def join(threads: list[threading.Thread]) -> None:
        for thread in threads:
            thread.join()
