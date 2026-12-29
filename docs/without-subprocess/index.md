# without-subprocess

`without-subprocess` starts a command
and controls every process that the command starts, not only the first.
`spawned` runs a command for the duration of a block.
`restarting` runs it again each time a trigger arrives.
The [`without_subprocess` API reference](reference.md)
lists every name the package exports.

The package covers child processes only.
It leaves the current process's own concerns
(its signal handlers, a pidfile, daemonizing) to you.
It runs on the stdlib event loop only (see [uvloop](#uvloop)).

## A command is a tree

`just test` and `uv run python -m integration.blog`
each start child processes of their own.
A signal sent to the first process's pid alone leaves those children running.
If one of them is a server, it keeps its port,
and the next start fails with `EADDRINUSE`.

`spawned(command)` starts the command in a process group of its own,
and stops the whole group when the block ends, however it ends:

```python
from datetime import timedelta
from signal import SIGINT

from without_subprocess import Stop, spawned

async with spawned(
    ["uv", "run", "python", "-m", "server"], stop=Stop(signal=SIGINT, grace=timedelta(seconds=30))
) as server:
    await ready()
    ...
```

### How the stop works

1. Every process in the group is sent `stop.signal`.
   On POSIX, `SIGCONT` follows it,
   because a stopped process can't act on a signal until it continues.
   A child stops when it reads a terminal that it doesn't hold, for example.
2. The command's first process gets up to `stop.grace` to exit
   (5 seconds by default).
3. Whatever is left of the group is killed.
   This happens even when the first process exited in time,
   because its exit says nothing about the rest of the group.

If the first process has already exited when the block ends,
the stop goes straight to the kill.

A non-interactive shell starts its background jobs with `SIGINT` ignored.
So `sh -c 'server & wait'` exits on `SIGINT` and leaves `server` running,
and the kill then ends `server` without letting it clean up.
If the first process instead waits for such a job before it exits,
every stop takes the whole grace.
Pass `Stop(signal=SIGTERM)` for a command that starts one.

If the block is cancelled, the stop finishes
before the cancellation propagates.
A second cancellation during the stop, such as a second Ctrl+C,
skips the rest of the grace and kills the group.

The child inherits this process's standard streams,
working directory, and environment.

### A command that can't start

If the command can't be started, `spawned` raises `NotStarted`,
and the block doesn't run.
It is an `OSError` whose `filename` is the program
and whose `errno` and `strerror` give the reason.
An `errno` of `ENOENT` means that there is no such program:

```python
import errno

from without_subprocess import NotStarted, spawned

try:
    async with spawned(["serve", "--port", "8000"]) as server:
        await server.wait()
except NotStarted as error:
    if error.errno == errno.ENOENT:
        print(f"{error.filename} is not installed")
    else:
        raise
```

### Per platform

On POSIX the group is a process group (`process_group=0`),
and the default signal is `SIGINT`.
A Python child then runs its `finally` blocks,
and a profiler writes its profile.

Windows can't send a signal to a group.
It has console control events, and Ctrl+Break is the only one that reaches
a process group other than the sender's.
So the child starts in a console process group of its own
(`CREATE_NEW_PROCESS_GROUP`), and the default signal is `CTRL_BREAK_EVENT`,
which a Python child receives as `SIGBREAK`.
Any other signal calls `TerminateProcess` on the first process alone.
The child is also assigned to a
[Job Object](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
that kills its processes when it is closed.
Closing it is how the kill works on Windows.

### What the stop can miss

- **On POSIX, a signal that ends this process outright skips the stop.**
  The block's exit never runs, and the command is in a group of its own,
  so it doesn't get the signal either and keeps running.
  Python handles only `SIGINT` by default.
  To cover `SIGTERM` and `SIGHUP`, [cancel your task on them](#stopping-on-sigterm).
  Nothing can handle `SIGKILL`.
  On Windows, the kernel closes the job when this process ends, which kills the command.
- **On POSIX, a process that leaves the group escapes.**
  A server that daemonizes does this, as does anything that calls `setsid`.
- **On POSIX, a reused pid can name the wrong group.**
  The kill names the group by its first process's pid.
  The kernel may reuse that number
  once every process in the group has exited.
  If a block outlives its whole group and the pids wrap around,
  the kill hits whichever group has the number by then.
  Pids wrap at 99,999 on macOS, and at `kernel.pid_max` on Linux
  (32,768 by default, and commonly raised to 4,194,304).
- **On Windows, a process started very early is outside the job.**
  That covers anything the child starts before it is assigned to the job.
  Closing the gap means creating the child suspended,
  which `asyncio.create_subprocess_exec` doesn't support.

### Stopping on `SIGTERM`

A service manager or a container runtime stops a process with `SIGTERM`.
On POSIX, cancel the task that holds the block when it arrives:

```python
import asyncio
import signal
import sys

from without_subprocess import spawned


async def main() -> None:
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    async with spawned(["uv", "run", "python", "-m", "server"]) as server:
        await server.wait()


try:
    asyncio.run(main())
except asyncio.CancelledError:
    sys.exit(128 + signal.SIGTERM)
```

The cancellation stops the group before `asyncio.run` returns.
A closing terminal sends `SIGHUP`, which you can handle the same way.
The package installs no handler itself,
because a process has one handler per signal and the choice belongs to the application.
The service manager has a time limit of its own before it sends `SIGKILL`,
so keep `stop.grace` below it.

## Restarting on a trigger

`restarting(command, triggers)` starts the command on each trigger,
stopping the current run first.
It yields an `Exited(returncode, stopped)` each time a run ends,
and you decide what an exit means and whether to report it:

```python
from pathlib import Path

from without_subprocess import restarting
from without_watch import watch

async for exited in restarting(["just", "test"], watch(Path("packages"))):
    if not exited.stopped:
        print(f"exited with {exited.returncode}; waiting for a change")
```

The triggers can be any `AsyncIterable`:
a watch, a config change, a deploy signal, or a timer.

- Nothing runs before the first trigger.
  A watch's first batch arrives at the start, so it starts the first run.
  If your triggers don't fire at the start,
  wrap them in an async generator that yields once before yielding from them.
- Triggers that arrive while a run is stopping or starting
  cause one restart between them.
- After a run ends on its own, the command waits for the next trigger.
- When the triggers end, the current run is stopped and the stream ends.
  If the triggers fail, the run is stopped and the failure propagates.
- If the command [can't be started](#a-command-that-cant-start),
  the stream ends with `NotStarted`.
  Triggers that fail with an `OSError` of their own, as a watch can,
  raise a different type, so you can tell the two apart.
- The next run starts when you ask for the next `Exited`,
  so whatever you do with one finishes before the next run begins.

### Handing a run the terminal

On POSIX, only a terminal's foreground process group can read from it.
A child in a group of its own isn't in the foreground,
so it stops with `SIGTTIN` as soon as it reads the terminal.
That breaks a `breakpoint()` in a restarted server.

`restarting(..., interactive=True)` moves the foreground,
the way a shell's job control does.
It applies when standard input is a terminal
and this process is in its foreground group.
Each run gets the foreground once it starts.
The supervisor (the process calling `restarting`) takes it back
before each stop and as soon as a run ends,
so a Ctrl+C between runs reaches the supervisor.
Until it ends, `restarting` also sets the process's
[signal wakeup descriptor](https://docs.python.org/3/library/signal.html#signal.set_wakeup_fd)
if nothing else has,
because without one `asyncio.run` can sleep through a Ctrl+C.

While a run holds the terminal,
Ctrl+C reaches the run rather than the supervisor.
What happens next depends on how the run ends:

- **The interrupt ends the run.**
  `restarting` ends too,
  because that is what the person pressing Ctrl+C meant.
  `Exited.interrupted` is true for a run killed by `SIGINT`
  or one that exits with 130, a shell's code for the same thing.
- **The run catches the interrupt and exits cleanly.**
  It looks like any run that ended on its own,
  so `restarting` waits for the next trigger.
  The supervisor holds the terminal again,
  so a second Ctrl+C reaches it and ends it.

`interactive` is off by default, because it makes a run's behavior depend on
whether standard input is a terminal.
On Windows it does nothing:
a child in its own console process group can already read the console.

## uvloop

On POSIX, `spawned` passes `process_group=0`
to `asyncio.create_subprocess_exec`.
uvloop rejects that argument
(`ValueError: unexpected kwargs: process_group`),
so the package runs on the stdlib event loop only.
