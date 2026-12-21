# The macOS backend's shell: one recursive FSEvents stream over the watched directories,
# on a dispatch queue of its own, through `ctypes` since the stdlib has no binding. What a
# record means is decided in `fsevents.py`; this file only creates, starts, and tears
# down the stream and hands what the callback reports to the event loop.
#
# Its body is defined only on macOS, which is how mypy type-checks it there (`F_GETPATH`
# exists only in macOS's `fcntl`) and skips it elsewhere; the coverage gate measures it
# only there too (`darwin only`).

from __future__ import annotations

import sys

if sys.platform == "darwin":  # pragma: darwin only  # pragma: no branch
    import asyncio
    import ctypes
    import fcntl
    import os
    from collections.abc import AsyncGenerator
    from dataclasses import dataclass
    from pathlib import Path

    from without_streams import Stream

    from without_watch.fsevents import Flag
    from without_watch.fsevents import Record
    from without_watch.fsevents import Spelling
    from without_watch.fsevents import to_hints
    from without_watch.handoff import Coalescing
    from without_watch.hints import Hint
    from without_watch.hints import Rescan
    from without_watch.hints import recursive_watches

    # How long FSEvents gathers records before calling back. The watcher's own debounce
    # decides what a burst is, so this only bounds how late the first record of one
    # arrives; `NO_DEFER` delivers that first record at once and gathers after it.
    LATENCY_SECONDS = 0.05

    UTF8 = 0x08000100  # kCFStringEncodingUTF8
    NO_DEFER = 0x02  # kFSEventStreamCreateFlagNoDefer
    WATCH_ROOT = 0x04  # kFSEventStreamCreateFlagWatchRoot: report a watched directory moving
    FILE_EVENTS = 0x10  # kFSEventStreamCreateFlagFileEvents: a record per file, not per directory

    # The longest path `F_GETPATH` writes, `MAXPATHLEN` from `<sys/param.h>`.
    MAXPATHLEN = 1024

    # `FSEventStreamCallback`: the stream, its context's info, the record count, the paths
    # (a `char **`, since the stream is created without `UseCFTypes`), flags, and ids.
    Callback = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64),
    )

    @dataclass(frozen=True, slots=True)
    class Frameworks:
        """CoreFoundation, CoreServices, and libSystem, each call's signature declared."""

        core_foundation: ctypes.CDLL
        core_services: ctypes.CDLL
        system: ctypes.CDLL

        @classmethod
        def load(cls) -> Frameworks:
            core_foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            core_services = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
            system = ctypes.CDLL("/usr/lib/libSystem.dylib")
            core_foundation.CFStringCreateWithCString.restype = ctypes.c_void_p
            core_foundation.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            core_foundation.CFArrayCreate.restype = ctypes.c_void_p
            core_foundation.CFArrayCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
            core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
            core_services.FSEventsGetCurrentEventId.restype = ctypes.c_uint64
            core_services.FSEventsGetCurrentEventId.argtypes = []
            core_services.FSEventStreamCreate.restype = ctypes.c_void_p
            core_services.FSEventStreamCreate.argtypes = [
                ctypes.c_void_p,
                Callback,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint64,
                ctypes.c_double,
                ctypes.c_uint32,
            ]
            core_services.FSEventStreamSetDispatchQueue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            core_services.FSEventStreamStart.restype = ctypes.c_bool
            core_services.FSEventStreamStart.argtypes = [ctypes.c_void_p]
            for name in ("FSEventStreamStop", "FSEventStreamInvalidate", "FSEventStreamRelease"):
                getattr(core_services, name).argtypes = [ctypes.c_void_p]
            system.dispatch_queue_create.restype = ctypes.c_void_p
            system.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
            system.dispatch_release.argtypes = [ctypes.c_void_p]
            return cls(core_foundation=core_foundation, core_services=core_services, system=system)

        def paths(self, directories: tuple[Path, ...]) -> tuple[int, tuple[int, ...]]:
            """A `CFArray` of `directories` as `CFString`s, and the strings, each to `CFRelease`."""
            strings = tuple(
                self.core_foundation.CFStringCreateWithCString(None, os.fsencode(directory), UTF8)
                for directory in directories
            )
            array = self.core_foundation.CFArrayCreate(
                None,
                (ctypes.c_void_p * len(strings))(*strings),
                len(strings),
                ctypes.byref(ctypes.c_void_p.in_dll(self.core_foundation, "kCFTypeArrayCallBacks")),
            )
            return array, strings

    def resolved(directory: Path) -> Path:
        """
        `directory` as FSEvents will report it: symlinks resolved, in the stored case.

        `F_GETPATH` answers both for a path opened in any spelling, where `resolve()`
        keeps the case it was given.
        """
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            spelled = fcntl.fcntl(descriptor, fcntl.F_GETPATH, b"\0" * MAXPATHLEN)
        finally:
            os.close(descriptor)
        return Path(os.fsdecode(spelled.rstrip(b"\0")))

    def spellings(directories: tuple[Path, ...]) -> tuple[Spelling, ...]:
        return tuple(Spelling(resolved=resolved(directory), given=directory) for directory in directories)

    async def fsevents(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncGenerator[Hint]:
        """
        The macOS backend: one recursive FSEvents stream over each root that is a
        directory and each file root's directory, and the hints its records stand for.

        The stream starts from the event id current when it is created, so a change made
        while it is being set up is replayed rather than lost, and it opens with a
        `Rescan` of every root once it has started. Only the first desired set is read,
        for which directories to watch: FSEvents recurses on its own.
        """
        watched = recursive_watches(await anext(aiter(desired)), roots)
        spelled = await asyncio.to_thread(spellings, watched)
        handoff = Coalescing.on_running_loop()

        def on_events(
            stream: int,
            info: int,
            count: int,
            paths: int,
            flags: ctypes._Pointer[ctypes.c_uint32],
            ids: ctypes._Pointer[ctypes.c_uint64],
        ) -> None:
            # This runs on the stream's dispatch queue, where an exception would only be
            # printed by ctypes, so one ends the stream on the loop instead.
            try:
                names = ctypes.cast(paths, ctypes.POINTER(ctypes.c_char_p))
                records = tuple(
                    Record(path=Path(os.fsdecode(names[index] or b"")), flags=Flag(flags[index]))
                    for index in range(count)
                )
                handoff.offer(to_hints(records, spelled, roots))
            except Exception as error:  # noqa: BLE001  # pragma: no cover - a defect in the records' decoding; carried to the stream's reader
                handoff.fail(error)

        # Held for as long as the stream exists: ctypes frees the trampoline with it.
        callback = Callback(on_events)
        frameworks = Frameworks.load()
        array, strings = frameworks.paths(watched)
        services = frameworks.core_services
        since = services.FSEventsGetCurrentEventId()
        stream = services.FSEventStreamCreate(
            None, callback, None, array, since, LATENCY_SECONDS, NO_DEFER | WATCH_ROOT | FILE_EVENTS
        )
        frameworks.core_foundation.CFRelease(array)
        for string in strings:
            frameworks.core_foundation.CFRelease(string)
        if not stream:  # pragma: no cover - CoreServices refused the stream, which no test can arrange
            raise OSError(f"FSEventStreamCreate failed for {', '.join(map(str, watched))}")
        queue = frameworks.system.dispatch_queue_create(b"without-watch", None)
        try:
            services.FSEventStreamSetDispatchQueue(stream, queue)
            if not services.FSEventStreamStart(stream):  # pragma: no cover - as above, for starting it
                raise OSError(f"FSEventStreamStart failed for {', '.join(map(str, watched))}")
            try:
                for root in roots:
                    yield Rescan(root)
                async for hint in handoff.stream():
                    yield hint
            finally:
                services.FSEventStreamStop(stream)
        finally:
            # Invalidating unschedules the stream from the queue, so no callback runs
            # after it, and only then is either released.
            services.FSEventStreamInvalidate(stream)
            services.FSEventStreamRelease(stream)
            frameworks.system.dispatch_release(queue)
