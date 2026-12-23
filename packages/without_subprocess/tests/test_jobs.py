# The Job Object's failures, which `spawned` never meets with a child it just started.

import sys

if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch
    import subprocess

    import pytest
    from without_subprocess.jobs import Job

    def test_assigning_a_process_that_does_not_exist_names_the_call() -> None:
        job = Job.create()
        try:
            with pytest.raises(OSError, match="OpenProcess"):
                job.assign(0)
        finally:
            job.close()

    def test_assigning_a_process_that_has_exited_names_the_call() -> None:
        # The `Popen` holds the exited process's handle, so its pid still opens.
        exited = subprocess.Popen([sys.executable, "-c", "pass"])
        exited.wait()
        job = Job.create()
        try:
            with pytest.raises(OSError, match="AssignProcessToJobObject"):
                job.assign(exited.pid)
        finally:
            job.close()
