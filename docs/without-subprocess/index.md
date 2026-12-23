# without-subprocess

The lifetime of a child process this one starts, tree and all:
start a command in a process group of its own, stop every process it started
rather than only the first, and restart it each time a trigger arrives.
See the [`without_subprocess` API reference](reference.md) for the full surface.
It covers child processes only, not the current process's own concerns
(its signal handlers, a pidfile, daemonizing),
and it runs on the stdlib event loop only (see [uvloop](#uvloop) below).

## A command is a tree

`just test` and `uv run python -m integration.blog` each start children
of their own, and a signal sent
to the first process's pid alone leaves those children running.
A dev server orphaned that way keeps its port,
so the next start fails with `EADDRINUSE`.

`spawned(command)` holds the command in a group of its own for the duration
of a block, and on the way out, by any path, cancellation included,
it stops the whole group:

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

The stop sends every process in the group `stop.signal`,
waits up to `stop.grace` for the command's first process to exit,
then kills whatever is left of the group and reaps the first process.
The kill happens even when the first process exited within the grace,
because its exit says nothing about the rest of its group:
a non-interactive shell starts its background jobs with `SIGINT` ignored,
so `sh -c 'server & wait'` exits on `SIGINT` and leaves `server` running.
A command that starts such a job waits out the whole grace on every stop,
and a caller with one passes `Stop(signal=SIGTERM)`.

A stopped process cannot act on a signal until it continues,
so the stop sends `SIGCONT` after the signal,
which matters for a child that stopped reading a terminal it no longer holds.

The stop is shielded, so cancelling the block waits for it
before the cancellation propagates, and a second cancellation during the stop
(a second Ctrl+C) skips the rest of the grace and kills the group at once.

The child inherits this process's standard streams,
working directory, and environment.

### Per platform

On POSIX the group is a process group (`process_group=0`),
and the default signal is `SIGINT`,
so a Python child runs its `finally` blocks and a profiler writes its profile.

Windows has no signals to send to a group, only a console's control events,
and of those only Ctrl+Break reaches a process group other than the sender's,
so the child starts in a console process group of its own
(`CREATE_NEW_PROCESS_GROUP`) and the default signal is `CTRL_BREAK_EVENT`,
which Python sees as `SIGBREAK`.
Any other signal is `TerminateProcess` on the first process alone.
The child is also assigned to a Job Object with kill-on-close,
which is what the kill closes, ending every process in the job.

What neither holds: a descendant that leaves the group (`setsid`,
a server that daemonizes) escapes the stop on POSIX;
the POSIX kill names the group by its first process's pid, which the kernel
is free to hand out again once every process in the group has exited,
so a block that outlives its whole group while pids wrap (at 99,999 on macOS,
and at `kernel.pid_max` on Linux,
32,768 by default and commonly raised to 4,194,304)
kills whatever group has taken that number since;
and on Windows a process the child starts
before it is assigned to the job is outside it,
since closing that gap means creating the child suspended,
which `asyncio.create_subprocess_exec` does not expose.

## Restarting on a trigger

`restarting(command, triggers)` starts the command on each trigger,
stopping the run in hand first,
and yields an `Exited(returncode, stopped)` each time a run ends,
so the caller decides what an exit means and whether to report it:

```python
from pathlib import Path

from without_subprocess import restarting
from without_watch import watch

async for exited in restarting(["just", "test"], watch(Path("packages"))):
    if not exited.stopped:
        print(f"exited with {exited.returncode}; waiting for a change")
```

The triggers are any `AsyncIterable`, so a watch is one source of them
and a config change, a deploy signal, or a timer is another,
and the package needs no stream vocabulary to accept them.

- Nothing runs before the first trigger.
  A watch's first batch is one;
  a caller whose triggers don't fire at the start puts one in front
  (an async generator that yields once, then yields from the triggers).
- Triggers that arrive while a run is stopping
  or starting collapse into one restart.
- A run that ends on its own waits for the next trigger.
- The end of the triggers stops the run in hand and ends the stream,
  and a failure of the triggers stops it and propagates.
- The next run starts when the consumer asks for the next `Exited`,
  so what the consumer does with one finishes before the next run begins.

### Handing a run the terminal

A child in a process group of its own is not the terminal's foreground group,
so on POSIX it stops (`SIGTTIN`) the moment it reads the terminal,
which breaks a `breakpoint()` in a restarted server.
`restarting(..., interactive=True)` moves the terminal's foreground the way a
shell's job control does,
when standard input is a terminal and this process is in its foreground group:
each run gets the foreground once it starts,
and the supervisor takes it back before each stop and as soon as a run ends,
so a Ctrl+C between runs reaches the supervisor rather
than a group with no members.

While a run holds the terminal,
Ctrl+C reaches the run rather than the supervisor, so a run
that ends from an interrupt while it holds the terminal (killed by `SIGINT`,
or exiting 130, a shell's report of one: `Exited.interrupted`)
ends `restarting` too, which is what the person pressing Ctrl+C meant.
A run that catches the interrupt
and exits cleanly looks like any run that ended on its own,
so `restarting` waits for the next trigger, and a second Ctrl+C,
reaching the supervisor now that it holds the terminal again, ends it.

It is off by default,
since it makes a run's behavior depend on whether standard input is a terminal.
It does nothing on Windows,
where a child in its own console process group already reads the console.

## uvloop

On POSIX, `spawned` asks `asyncio.create_subprocess_exec` for `process_group=0`,
and uvloop's subprocess support rejects the argument
(`ValueError: unexpected kwargs: process_group`),
so this package runs on the stdlib event loop only.
