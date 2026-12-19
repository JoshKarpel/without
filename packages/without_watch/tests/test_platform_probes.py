# Throwaway probes of the macOS and Windows interfaces the watcher and the process-tree
# package are planned on, run on those CI legs because nothing else here can reach them.
# An assertion is a claim the plan already rests on; a `probe:` warning is an open
# question, reported in the warnings summary of a passing run. Delete this module once
# the backends it informs have tests of their own.

import sys
from collections.abc import Callable

import pytest

if sys.platform == "darwin":  # pragma: no cover
    import ctypes
    import fcntl
    import os
    import threading
    import time
    import warnings
    from pathlib import Path

    core_foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core_services = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    system = ctypes.CDLL("/usr/lib/libSystem.dylib")

    UTF8 = 0x08000100
    SINCE_NOW = 0xFFFFFFFFFFFFFFFF
    NO_DEFER = 0x02
    WATCH_ROOT = 0x04
    FILE_EVENTS = 0x10

    Callback = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64),
    )

    core_foundation.CFStringCreateWithCString.restype = ctypes.c_void_p
    core_foundation.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    core_foundation.CFArrayCreate.restype = ctypes.c_void_p
    core_foundation.CFArrayCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
    core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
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

    def fsevents(root: str, act: Callable[[], object], *, settle: float = 2.0) -> list[tuple[str, int]]:
        """Watch `root` with file events, run `act`, and return every `(path, flags)` reported."""
        records: list[tuple[str, int]] = []
        lock = threading.Lock()

        def on_events(
            stream: int,
            info: int,
            count: int,
            paths: int,
            flags: ctypes._Pointer[ctypes.c_uint32],
            ids: ctypes._Pointer[ctypes.c_uint64],
        ) -> None:
            names = ctypes.cast(paths, ctypes.POINTER(ctypes.c_char_p))
            with lock:
                records.extend((os.fsdecode(names[index]), flags[index]) for index in range(count))

        callback = Callback(on_events)
        spelled = core_foundation.CFStringCreateWithCString(None, os.fsencode(root), UTF8)
        array = core_foundation.CFArrayCreate(
            None,
            (ctypes.c_void_p * 1)(spelled),
            1,
            ctypes.byref(ctypes.c_void_p.in_dll(core_foundation, "kCFTypeArrayCallBacks")),
        )
        stream = core_services.FSEventStreamCreate(
            None, callback, None, array, SINCE_NOW, 0.05, NO_DEFER | WATCH_ROOT | FILE_EVENTS
        )
        queue = system.dispatch_queue_create(b"probe", None)
        core_services.FSEventStreamSetDispatchQueue(stream, queue)
        assert core_services.FSEventStreamStart(stream)
        try:
            time.sleep(0.5)
            act()
            time.sleep(settle)
        finally:
            core_services.FSEventStreamStop(stream)
            core_services.FSEventStreamInvalidate(stream)
            core_services.FSEventStreamRelease(stream)
            core_foundation.CFRelease(array)
            core_foundation.CFRelease(spelled)
        with lock:
            return list(records)

    def get_path(path: Path) -> str:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            return os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, b"\0" * 1024).rstrip(b"\0"))
        finally:
            os.close(descriptor)

    def test_fsevents_reports_resolved_paths_in_the_stored_case(tmp_path: Path) -> None:
        root = tmp_path / "Root"
        root.mkdir()
        resolved = root.resolve()

        def act() -> None:
            (root / "Mixed.txt").write_bytes(b"one")
            with (root / "mixed.txt").open("ab") as handle:
                handle.write(b"two")

        records = fsevents(str(root), act)

        named = {path for path, _ in records if path.lower().endswith("mixed.txt")}
        assert named == {f"{resolved}/Mixed.txt"}, f"root {root}, resolved {resolved}, records {records}"

    def test_fsevents_on_a_root_spelled_in_another_case(tmp_path: Path) -> None:
        root = tmp_path / "Root"
        root.mkdir()
        other = tmp_path / "root"

        records = fsevents(str(other), lambda: (root / "inside.txt").write_bytes(b"x"))

        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.warn(f"probe: FSEvents on {other} (stored as {root}) reported {records}", stacklevel=1)
        assert records, f"no events for a root spelled {other}"

    def test_f_getpath_gives_the_stored_case_resolved(tmp_path: Path) -> None:
        root = tmp_path / "Root"
        root.mkdir()

        assert get_path(tmp_path / "root") == str(root.resolve())

    def test_fsevents_flags_across_a_create_modify_remove(tmp_path: Path) -> None:
        def act() -> None:
            (tmp_path / "brief.txt").write_bytes(b"x")
            (tmp_path / "brief.txt").write_bytes(b"xy")
            (tmp_path / "brief.txt").unlink()

        records = fsevents(str(tmp_path), act)

        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.warn(
                f"probe: FSEvents create-modify-remove reported {[(p, hex(f)) for p, f in records]}", stacklevel=1
            )
        assert any(path.endswith("brief.txt") for path, _ in records)


if sys.platform == "win32":  # pragma: no cover
    import ctypes
    import os
    import signal
    import subprocess
    import threading
    import time
    import warnings
    from ctypes import wintypes
    from pathlib import Path

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    FILE_LIST_DIRECTORY = 0x0001
    SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    BACKUP_SEMANTICS = 0x02000000
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    NOTIFY_ALL = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x40 | 0x100
    OPERATION_ABORTED = 995
    ACTIONS = {1: "ADDED", 2: "REMOVED", 3: "MODIFIED", 4: "RENAMED_OLD_NAME", 5: "RENAMED_NEW_NAME"}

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
    kernel32.ReadDirectoryChangesW.restype = wintypes.BOOL
    kernel32.ReadDirectoryChangesW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetShortPathNameW.restype = wintypes.DWORD
    kernel32.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]

    def parse(buffer: bytes) -> list[tuple[str, str]]:
        records = []
        offset = 0
        while True:
            following, action, length = (
                int.from_bytes(buffer[offset + at : offset + at + 4], "little") for at in (0, 4, 8)
            )
            name = buffer[offset + 12 : offset + 12 + length].decode("utf-16-le")
            records.append((ACTIONS.get(action, str(action)), name))
            if following == 0:
                return records
            offset += following

    def open_directory(path: Path) -> int:
        handle = kernel32.CreateFileW(
            str(path), FILE_LIST_DIRECTORY, SHARE_ALL, None, OPEN_EXISTING, BACKUP_SEMANTICS, None
        )
        assert handle != INVALID_HANDLE, ctypes.get_last_error()
        return handle

    def watching(
        path: Path, act: Callable[[], object], *, settle: float = 1.0
    ) -> tuple[list[tuple[str, str]], int | None]:
        """Read changes under `path` on a thread while `act` runs, then cancel the read."""
        handle = open_directory(path)
        records: list[tuple[str, str]] = []
        ended: list[int] = []
        started = threading.Event()

        def read() -> None:
            buffer = ctypes.create_string_buffer(64 * 1024)
            returned = wintypes.DWORD()
            while True:
                started.set()
                if not kernel32.ReadDirectoryChangesW(
                    handle, buffer, len(buffer), True, NOTIFY_ALL, ctypes.byref(returned), None, None
                ):
                    ended.append(ctypes.get_last_error())
                    return
                if returned.value == 0:
                    records.append(("OVERFLOW", ""))
                    continue
                records.extend(parse(buffer.raw[: returned.value]))

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        started.wait()
        time.sleep(0.3)
        try:
            act()
            time.sleep(settle)
        finally:
            kernel32.CancelIoEx(handle, None)
            reader.join(timeout=5)
            kernel32.CloseHandle(handle)
        return records, (ended[0] if ended else None)

    def report(message: str) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.warn(f"probe: {message}", stacklevel=2)

    def test_read_directory_changes_reports_and_cancels(tmp_path: Path) -> None:
        def act() -> None:
            (tmp_path / "Mixed.txt").write_bytes(b"one")
            with (tmp_path / "mixed.txt").open("ab") as handle:
                handle.write(b"two")
            (tmp_path / "sub").mkdir()
            (tmp_path / "sub" / "deep.txt").write_bytes(b"x")
            (tmp_path / "Mixed.txt").rename(tmp_path / "renamed.txt")

        records, ended = watching(tmp_path, act)

        report(f"ReadDirectoryChangesW reported {records}")
        assert ended == OPERATION_ABORTED, f"the read ended with {ended}"
        assert ("ADDED", "sub\\deep.txt") in records, records

    def test_read_directory_changes_with_a_short_name(tmp_path: Path) -> None:
        long = tmp_path / "a long file name.text"
        long.write_bytes(b"x")
        buffer = ctypes.create_unicode_buffer(1024)
        kernel32.GetShortPathNameW(str(long), buffer, len(buffer))
        short = Path(buffer.value)
        report(f"short name of {long.name} is {short.name}")

        def act() -> None:
            with short.open("ab") as handle:
                handle.write(b"y")

        records, _ = watching(tmp_path, act)

        report(f"a write through {short.name} reported {records}")

    def test_a_watched_root_holds_its_parent(tmp_path: Path) -> None:
        parent = tmp_path / "parent"
        root = parent / "watched"
        root.mkdir(parents=True)
        handle = open_directory(root)
        try:
            with pytest.raises(PermissionError):
                parent.rename(tmp_path / "moved")
        finally:
            kernel32.CloseHandle(handle)

    class BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class IoCounters(ctypes.Structure):
        _fields_ = tuple((name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob"))

    class ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    KILL_ON_JOB_CLOSE = 0x2000
    EXTENDED_LIMITS = 9
    SET_QUOTA_TERMINATE_QUERY = 0x0100 | 0x0001 | 0x1000
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0

    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]

    def kill_on_close_job() -> int:
        job = kernel32.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        assert kernel32.SetInformationJobObject(job, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)), (
            ctypes.get_last_error()
        )
        return job

    def exited_within(pid: int, milliseconds: int) -> bool:
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return True  # already gone and reaped
        try:
            return kernel32.WaitForSingleObject(handle, milliseconds) == WAIT_OBJECT_0
        finally:
            kernel32.CloseHandle(handle)

    PARENT = (
        "import subprocess, sys, time\n"
        "if sys.argv[1] == 'wait': sys.stdin.readline()\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )

    @pytest.mark.parametrize("when", ["wait", "now"])
    def test_closing_a_kill_on_close_job_ends_the_tree(when: str) -> None:
        job = kill_on_close_job()
        parent = subprocess.Popen(
            [sys.executable, "-c", PARENT, when],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        handle = kernel32.OpenProcess(SET_QUOTA_TERMINATE_QUERY, False, parent.pid)
        assert kernel32.AssignProcessToJobObject(job, handle), ctypes.get_last_error()
        assert parent.stdin is not None
        assert parent.stdout is not None
        parent.stdin.write("go\n")
        parent.stdin.flush()
        child = int(parent.stdout.readline())
        child_handle = kernel32.OpenProcess(SET_QUOTA_TERMINATE_QUERY, False, child)
        in_job = wintypes.BOOL()
        kernel32.IsProcessInJob(child_handle, job, ctypes.byref(in_job))
        report(f"a grandchild started {when} is in the job: {bool(in_job.value)}")

        kernel32.CloseHandle(job)

        assert exited_within(parent.pid, 5000)
        if when == "wait":
            assert exited_within(child, 5000)
        else:
            kernel32.TerminateProcess(child_handle, 1)
        kernel32.CloseHandle(child_handle)
        kernel32.CloseHandle(handle)
        parent.wait(timeout=5)

    BREAKABLE = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGBREAK, lambda *_: (print('break', flush=True), sys.exit(3)))\n"
        "print('ready', flush=True)\n"
        "time.sleep(30)\n"
    )

    def test_ctrl_break_reaches_a_new_process_group() -> None:
        child = subprocess.Popen(
            [sys.executable, "-c", BREAKABLE],
            stdout=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "ready"
        os.kill(child.pid, signal.CTRL_BREAK_EVENT)
        try:
            code = child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            code = None
        report(f"CTRL_BREAK_EVENT to a new process group: exit {code}, output {child.stdout.read()!r}")

    # Run inside a console of its own, so a Ctrl+C reaches only what shares it. It starts
    # one child in its own process group and one in the console's group, raises Ctrl+C
    # on the console, and prints how each child ended and whether each could read the
    # console. It ignores Ctrl+C itself only after starting both, since a process's
    # children inherit that setting.
    CONSOLE = (
        "import ctypes, subprocess, sys, time\n"
        "kernel32 = ctypes.WinDLL('kernel32')\n"
        "child = (\n"
        "    'import ctypes, sys, time\\n'\n"
        "    'kernel32 = ctypes.WinDLL(\"kernel32\")\\n'\n"
        "    'handle = kernel32.CreateFileW(\"CONIN$\", 0xC0000000, 3, None, 3, 0, None)\\n'\n"
        "    'count = ctypes.c_ulong()\\n'\n"
        "    'readable = bool(kernel32.GetNumberOfConsoleInputEvents(ctypes.c_void_p(handle), ctypes.byref(count)))\\n'\n"
        "    'print(sys.argv[1], \"console readable\", readable, flush=True)\\n'\n"
        "    'try:\\n'\n"
        "    '    time.sleep(10)\\n'\n"
        "    '    print(sys.argv[1], \"slept\", flush=True)\\n'\n"
        "    'except KeyboardInterrupt:\\n'\n"
        "    '    print(sys.argv[1], \"interrupted\", flush=True)\\n'\n"
        ")\n"
        "out = open(sys.argv[1], 'w')\n"
        "grouped = subprocess.Popen([sys.executable, '-c', child, 'grouped'], stdout=out, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)\n"
        "shared = subprocess.Popen([sys.executable, '-c', child, 'shared'], stdout=out)\n"
        "time.sleep(2)\n"
        "kernel32.SetConsoleCtrlHandler(None, True)\n"
        "kernel32.GenerateConsoleCtrlEvent(0, 0)\n"
        "print('grouped', grouped.wait(), 'shared', shared.wait(), file=out, flush=True)\n"
    )

    def test_ctrl_c_and_console_reads_in_a_new_process_group(tmp_path: Path) -> None:
        output = tmp_path / "console.txt"
        runner = subprocess.Popen(
            [sys.executable, "-c", CONSOLE, str(output)], creationflags=subprocess.CREATE_NEW_CONSOLE
        )
        runner.wait(timeout=30)
        report(f"Ctrl+C in a console of its own (exit {runner.returncode}): {output.read_text()!r}")
