from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# `restarting(..., interactive=True)` moves a terminal's foreground, which takes a terminal
# this process controls, so these run a supervisor (`interactive.py`) in a session of its own
# on a pseudo-terminal, and type into it.
SUPERVISOR = Path(__file__).with_name("interactive.py")

# A run that reports once it holds the terminal, so a Ctrl+C typed after that reaches it.
# A run that reads a line from the terminal: `sys.stdin` rather than `input()`,
# which on macOS goes through libedit and its own terminal modes.
READS_A_LINE = "import sys; print('echo', sys.stdin.readline().strip())"

HOLDS_THE_TERMINAL = """
import os, time
while os.tcgetpgrp(0) != os.getpgrp():
    time.sleep(0.01)
print("holding", flush=True)
time.sleep(60)
"""

# Interactive does nothing on Windows.
if sys.platform != "win32":  # pragma: posix only  # pragma: no branch

    @dataclass(slots=True)
    class Typist:
        """The far side of a supervisor's terminal: what it printed so far, and a keyboard."""

        leader: int
        supervisor: subprocess.Popen[bytes]
        seen: bytes = b""

        @classmethod
        def start(cls, command: list[str]) -> Typist:
            """Start the supervisor on `command`, on a new pseudo-terminal."""
            leader, follower = os.openpty()
            supervisor = subprocess.Popen(
                [sys.executable, str(SUPERVISOR), *command],
                stdin=follower,
                stdout=follower,
                stderr=follower,
                start_new_session=True,
            )
            os.close(follower)
            return cls(leader, supervisor)

        def type(self, keys: bytes) -> None:
            """Type `keys` at the terminal."""
            os.write(self.leader, keys)

        def read_until(self, text: bytes) -> None:
            """Read what the terminal shows until `text` is among it."""
            deadline = time.monotonic() + 5
            while text not in self.seen:
                ready, _, _ = select.select([self.leader], [], [], deadline - time.monotonic())
                assert ready, f"waited for {text!r}, saw {self.seen!r}"
                self.seen += os.read(self.leader, 1024)

        def close(self) -> int:
            """Wait for the supervisor to exit, release the terminal, and return the supervisor's return code."""
            returncode = self.supervisor.wait(timeout=5)
            os.close(self.leader)
            return returncode

    def test_a_run_holding_the_terminal_reads_it_and_gives_it_back_when_it_ends() -> None:
        typist = Typist.start([sys.executable, "-c", READS_A_LINE])
        typist.type(b"hello\n")
        typist.read_until(b"echo hello")
        typist.read_until(b"exited 0 False")
        # Waiting for the next trigger, the supervisor holds the terminal again, so Ctrl+C reaches it.
        typist.type(b"\x03")
        typist.read_until(b"KeyboardInterrupt")
        assert typist.close() == -signal.SIGINT
        assert b"ended" not in typist.seen

    def test_ctrl_c_reaches_a_run_holding_the_terminal_and_ends_restarting() -> None:
        typist = Typist.start([sys.executable, "-c", HOLDS_THE_TERMINAL])
        typist.read_until(b"holding")
        typist.type(b"\x03")
        typist.read_until(b"ended")
        assert f"exited {-signal.SIGINT} False".encode() in typist.seen
        assert typist.close() == 0
