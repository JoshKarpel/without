# Throwaway probes of how console control events reach a child in a process group of
# its own on Windows, run on that CI leg because nothing else here can reach it. Each
# reports what it saw as a `probe:` warning in the run's summary rather than asserting,
# since the runner's console is not a developer's terminal. The worker ignores Ctrl+C
# and Ctrl+Break while a probe runs, so an event that reaches it cannot end it. Delete
# this module once `without-subprocess` has tests of its own on Windows.

import sys

import pytest

if sys.platform == "win32":  # pragma: no cover
    import ctypes
    import os
    import signal
    import subprocess
    import warnings
    from collections.abc import Iterator
    from contextlib import contextmanager
    from pathlib import Path

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetConsoleWindow.restype = ctypes.c_void_p
    kernel32.GetConsoleProcessList.restype = ctypes.c_uint32
    kernel32.GetConsoleProcessList.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]

    def report(message: str) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.warn(f"probe: {message}", stacklevel=2)

    @contextmanager
    def shielded() -> Iterator[None]:
        interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        brk = signal.signal(signal.SIGBREAK, signal.SIG_IGN)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, interrupt)
            signal.signal(signal.SIGBREAK, brk)

    def console() -> str:
        processes = (ctypes.c_uint32 * 64)()
        count = kernel32.GetConsoleProcessList(processes, 64)
        return f"window {kernel32.GetConsoleWindow()}, {count} processes attached"

    BREAKABLE = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGBREAK, lambda *_: (print('break', flush=True), sys.exit(3)))\n"
        "print('ready', flush=True)\n"
        "time.sleep(4)\n"
        "print('slept', flush=True)\n"
    )

    @pytest.mark.timeout(60)
    def test_ctrl_break_reaches_a_new_process_group() -> None:
        with shielded():
            report(f"the worker's console: {console()}")
            with subprocess.Popen(
                [sys.executable, "-c", BREAKABLE],
                stdout=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            ) as child:
                assert child.stdout is not None
                assert child.stdout.readline().strip() == "ready"
                try:
                    os.kill(child.pid, signal.CTRL_BREAK_EVENT)
                    sent = "sent"
                except OSError as error:
                    sent = repr(error)
                code = child.wait(timeout=20)
                report(f"CTRL_BREAK_EVENT to a new process group ({sent}): exit {code}, {child.stdout.read()!r}")

    # Run inside a console of its own. It starts one child in its own process group and one
    # in the console's group, raises Ctrl+C on the console, and records how each child
    # ended and whether each could read the console. It ignores Ctrl+C itself only after
    # starting both, since a process's children inherit that setting.
    CONSOLE = (
        "import ctypes, subprocess, sys, time\n"
        "kernel32 = ctypes.WinDLL('kernel32')\n"
        "child = (\n"
        "    'import ctypes, sys, time\\n'\n"
        "    'kernel32 = ctypes.WinDLL(\"kernel32\")\\n'\n"
        "    'kernel32.CreateFileW.restype = ctypes.c_void_p\\n'\n"
        "    'handle = kernel32.CreateFileW(\"CONIN$\", 0xC0000000, 3, None, 3, 0, None)\\n'\n"
        "    'count = ctypes.c_ulong()\\n'\n"
        "    'readable = bool(kernel32.GetNumberOfConsoleInputEvents(ctypes.c_void_p(handle), ctypes.byref(count)))\\n'\n"
        "    'print(sys.argv[1], \"console readable\", readable, flush=True)\\n'\n"
        "    'try:\\n'\n"
        "    '    time.sleep(4)\\n'\n"
        "    '    print(sys.argv[1], \"slept\", flush=True)\\n'\n"
        "    'except KeyboardInterrupt:\\n'\n"
        "    '    print(sys.argv[1], \"interrupted\", flush=True)\\n'\n"
        ")\n"
        "out = open(sys.argv[1], 'w')\n"
        "print('runner window', kernel32.GetConsoleWindow(), file=out, flush=True)\n"
        "grouped = subprocess.Popen([sys.executable, '-c', child, 'grouped'], stdout=out, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)\n"
        "shared = subprocess.Popen([sys.executable, '-c', child, 'shared'], stdout=out)\n"
        "time.sleep(1.5)\n"
        "kernel32.SetConsoleCtrlHandler(None, True)\n"
        "print('generated', kernel32.GenerateConsoleCtrlEvent(0, 0), file=out, flush=True)\n"
        "print('grouped', grouped.wait(), 'shared', shared.wait(), file=out, flush=True)\n"
    )

    @pytest.mark.timeout(60)
    def test_ctrl_c_and_console_reads_in_a_new_process_group(tmp_path: Path) -> None:
        output = tmp_path / "console.txt"
        with shielded():
            runner = subprocess.Popen(
                [sys.executable, "-c", CONSOLE, str(output)], creationflags=subprocess.CREATE_NEW_CONSOLE
            )
            code = runner.wait(timeout=30)
        report(f"Ctrl+C in a console of its own (exit {code}): {output.read_text()!r}")
