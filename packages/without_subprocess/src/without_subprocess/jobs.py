"""
A Windows Job Object that ends every process in it when it is closed.

The Windows half of what a process group is on POSIX: `spawned` assigns its child to one,
so the child's own children, started after the assignment, are in it too,
and closing the job ends them all, where ending the child alone would orphan them.
"""

from __future__ import annotations

import sys

if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    import ctypes
    from ctypes import wintypes
    from dataclasses import dataclass

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001

    class BasicLimitInformation(ctypes.Structure):
        """`JOBOBJECT_BASIC_LIMIT_INFORMATION`, which carries the kill-on-close flag."""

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
        """`IO_COUNTERS`, present only to give the extended structure its layout."""

        _fields_ = tuple(
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        )

    class ExtendedLimitInformation(ctypes.Structure):
        """
        `JOBOBJECT_EXTENDED_LIMIT_INFORMATION`.

        Kill-on-close is a basic limit,
        but `SetInformationJobObject` accepts it only through the extended class.
        """

        _fields_ = (
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    def failure(call: str) -> OSError:
        """The `OSError` for the error a kernel32 call just left, naming the call."""
        code = ctypes.get_last_error()
        # Given `winerror`, `OSError` derives the errno and the subclass from it.
        return OSError(0, f"{call}: {ctypes.FormatError(code)}", None, code)

    @dataclass(frozen=True, slots=True)
    class Job:
        """A Job Object handle, set to end every process in it when it is closed."""

        handle: int

        @classmethod
        def create(cls) -> Job:
            """A new job with kill-on-close set."""
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:  # pragma: no cover - fails only when the system is out of handles
                raise failure("CreateJobObjectW")
            job = cls(handle)
            information = ExtendedLimitInformation()
            information.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                handle,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(information),
                ctypes.sizeof(information),
            ):  # pragma: no cover - fails only for a malformed structure
                error = failure("SetInformationJobObject")
                job.close()
                raise error
            return job

        def assign(self, pid: int) -> None:
            """Put the process `pid` in the job, and every process it starts from then on."""
            process = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
            if not process:
                raise failure("OpenProcess")
            try:
                if not kernel32.AssignProcessToJobObject(self.handle, process):
                    raise failure("AssignProcessToJobObject")
            finally:
                kernel32.CloseHandle(process)

        def close(self) -> None:
            """End every process in the job, then release the handle."""
            kernel32.TerminateJobObject(self.handle, 1)
            kernel32.CloseHandle(self.handle)
