from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import AsyncIterator
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from without_cli import Streams
from without_cli import run
from without_watch import Change
from without_watch import Kind
from without_watch import polling
from without_watch.cli import INTERRUPTED
from without_watch.cli import NOT_EXECUTABLE
from without_watch.cli import NOT_FOUND
from without_watch.cli import Settings
from without_watch.cli import app
from without_watch.cli import main
from without_watch.cli import parse_duration
from without_watch.cli import supervise
from without_watch.cli import triggers

from packages.without_subprocess.tests.reports import reporting

# `restarting` asks for `process_group`, which uvloop rejects.
STDLIB_LOOP = pytest.mark.asyncio(loop_factories=["asyncio"])

END = object()


def settings(command: list[str], *, roots: tuple[Path, ...], selects: tuple[str, ...] = ()) -> Settings:
    """Settings as the flags would give them, with git's ignore files left out of the test."""
    return Settings(
        roots=roots,
        prunes=(),
        gitignore=False,
        poll=None,
        selects=selects,
        grace=timedelta(seconds=5),
        interactive=False,
        command=tuple(command),
    )


def queued(ticks: asyncio.Queue[object]) -> Callable[[timedelta], AsyncIterator[object]]:
    """A polling backend's ticks, each one the test puts, until it puts `END`."""

    async def ticking(every: timedelta) -> AsyncIterator[object]:
        while (tick := await ticks.get()) is not END:
            yield tick

    return ticking


async def batches_of(*batches: frozenset[Change]) -> AsyncIterator[frozenset[Change]]:
    for batch in batches:
        yield batch


def changed(*names: str) -> frozenset[Change]:
    return frozenset(Change(Path("/tree") / name, Kind.MODIFIED) for name in names)


@pytest.mark.parametrize(
    ("text", "duration"),
    [
        ("300ms", timedelta(milliseconds=300)),
        ("5s", timedelta(seconds=5)),
        ("1.5m", timedelta(seconds=90)),
    ],
)
def test_a_duration_names_its_unit(text: str, duration: timedelta) -> None:
    assert parse_duration(text) == duration


@pytest.mark.parametrize("text", ["5", "5h", "ms", "-1s", "1.s"])
def test_a_duration_without_a_known_unit_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="expected a duration"):
        parse_duration(text)


async def test_the_first_batch_triggers_whatever_it_holds_and_later_ones_only_when_selected() -> None:
    first, unselected, chosen = changed("README.md"), changed("notes.txt"), changed("notes.txt", "app.py")
    passed = [batch async for batch in triggers(batches_of(first, unselected, chosen), ("*.py",))]
    assert passed == [first, chosen]


async def test_with_nothing_selected_every_batch_triggers() -> None:
    batches = (changed("README.md"), changed("notes.txt"))
    assert [batch async for batch in triggers(batches_of(*batches), ())] == list(batches)


@STDLIB_LOOP
async def test_a_change_restarts_the_command_and_the_end_of_the_watch_stops_it(tmp_path: Path) -> None:
    ticks: asyncio.Queue[object] = asyncio.Queue()
    reported: list[str] = []
    async with reporting() as reports:
        supervising = asyncio.create_task(
            supervise(
                settings(reports.command("handles"), roots=(tmp_path,), selects=("*.py",)),
                polling(timedelta(seconds=1), ticking=queued(ticks)),
                reported.append,
            )
        )
        before = await reports.expect("ready")
        (tmp_path / "app.py").write_text("print('changed')")
        ticks.put_nowait("a tick")
        assert await reports.expect("handled") == before
        await reports.gone(before)
        after = await reports.expect("ready")
        ticks.put_nowait(END)
        assert await supervising == 0
        assert await reports.expect("handled") == after
    assert reported == []


@STDLIB_LOOP
async def test_a_run_that_ends_on_its_own_is_reported(tmp_path: Path) -> None:
    ticks: asyncio.Queue[object] = asyncio.Queue()
    reported = asyncio.Queue[str]()
    async with reporting() as reports:
        supervising = asyncio.create_task(
            supervise(
                settings(reports.command("exits", "3"), roots=(tmp_path,)),
                polling(timedelta(seconds=1), ticking=queued(ticks)),
                reported.put_nowait,
            )
        )
        async with asyncio.timeout(5):
            assert await reported.get() == "without-watch: exited with 3; waiting for a change\n"
        ticks.put_nowait(END)
        assert await supervising == 0


@STDLIB_LOOP
async def test_a_last_run_that_ended_from_an_interrupt_ends_the_command_with_130(tmp_path: Path) -> None:
    ticks: asyncio.Queue[object] = asyncio.Queue()
    reported = asyncio.Queue[str]()
    async with reporting() as reports:
        supervising = asyncio.create_task(
            supervise(
                settings(reports.command("exits", "130"), roots=(tmp_path,)),
                polling(timedelta(seconds=1), ticking=queued(ticks)),
                reported.put_nowait,
            )
        )
        async with asyncio.timeout(5):
            await reported.get()
        ticks.put_nowait(END)
        assert await supervising == INTERRUPTED


def flags(*, paths: tuple[Path, ...] = (), no_gitignore: bool = False) -> Settings:
    """Settings from flags that leave everything but `paths` and `--no-gitignore` alone."""
    return Settings.from_flags(paths, (), no_gitignore, None, (), timedelta(seconds=5), False, ("just", "test"))


def test_without_a_path_the_working_directory_is_watched() -> None:
    assert flags().roots == (Path(),)


def test_given_paths_are_watched_instead_of_the_working_directory() -> None:
    assert flags(paths=(Path("src"), Path("docs"))).roots == (Path("src"), Path("docs"))


@pytest.mark.parametrize(("no_gitignore", "gitignore"), [(False, True), (True, False)])
def test_what_git_ignores_is_left_out_unless_asked_for(no_gitignore: bool, gitignore: bool) -> None:
    assert flags(no_gitignore=no_gitignore).gitignore is gitignore


def test_help_lists_the_flags() -> None:
    capture = Streams.captured()
    assert run(app, argv=["--help"], env={}, streams=capture.streams) == 0
    for flag in ("--path", "--prune", "--no-gitignore", "--poll", "--select", "--grace", "--interactive"):
        assert flag in capture.stdout


@pytest.mark.parametrize(
    ("argv", "complaint"),
    [
        (["--grace", "5", "--", "just", "test"], "--grace: expected a duration such as 300ms, 5s, or 2m, got '5'"),
        (["--path", "."], "expected a command to run"),
        (["--poll", "100ms", "--", "just", "test"], "--poll: expected an interval above 100ms"),
        (["--poll", "5", "--", "just", "test"], "--poll: expected a duration such as 300ms, 5s, or 2m, got '5'"),
    ],
)
def test_a_bad_command_line_is_refused_with_a_usage_error(argv: list[str], complaint: str) -> None:
    capture = Streams.captured()
    assert run(app, argv=argv, env={}, streams=capture.streams) == 2
    assert complaint in capture.stderr


@pytest.mark.parametrize("backend", [[], ["--poll", "200ms"]], ids=["native", "polling"])
def test_a_path_that_does_not_exist_fails_before_anything_runs(tmp_path: Path, backend: list[str]) -> None:
    argv = ["--path", str(tmp_path / "missing"), *backend, "--", "a-command-that-does-not-exist"]
    with pytest.raises(FileNotFoundError, match="missing"):
        run(app, argv=argv, env={}, streams=Streams.captured().streams)


def test_a_command_that_does_not_exist_is_reported_and_exits_127(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--path", str(tmp_path), "--no-gitignore", "--", "a-command-that-does-not-exist"]) == NOT_FOUND
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("without-watch: cannot run a-command-that-does-not-exist: ")


def test_a_command_that_cannot_be_executed_is_reported_and_exits_126(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    program = tmp_path / "notes.txt"
    program.write_text("not a program")
    assert main(["--path", str(tmp_path), "--no-gitignore", "--", str(program)]) == NOT_EXECUTABLE
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith(f"without-watch: cannot run {program}: ")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no directory permissions to take away with chmod")
def test_a_watch_that_fails_is_not_reported_as_the_command_failing(tmp_path: Path) -> None:  # pragma: posix only
    unreadable = tmp_path / "unreadable"
    unreadable.mkdir(mode=0o000)
    try:
        with pytest.raises(PermissionError, match="unreadable"):
            main(["--path", str(tmp_path), "--no-gitignore", "--", "a-command-that-does-not-exist"])
    finally:
        unreadable.chmod(0o700)  # so pytest can remove it


# Sends this process `SIGINT` from the run, the way a terminal's Ctrl+C reaches every process in its group.
INTERRUPTS_ITS_PARENT = """
import os, signal, time
os.kill(os.getppid(), signal.SIGINT)
time.sleep(60)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="os.kill with SIGINT terminates a process on Windows")
def test_ctrl_c_stops_the_run_and_ends_the_command_with_130(tmp_path: Path) -> None:  # pragma: posix only
    argv = ["--path", str(tmp_path), "--no-gitignore", "--", sys.executable, "-c", INTERRUPTS_ITS_PARENT]
    assert main(argv) == INTERRUPTED


# Sends this process each signal named, in order, and waits to be stopped.
SIGNALS_ITS_PARENT = """
import os, signal, sys, time
for name in sys.argv[1:]:
    os.kill(os.getppid(), signal.Signals[name])
time.sleep(60)
"""

if sys.platform != "win32":  # pragma: posix only  # pragma: no branch

    @STDLIB_LOOP
    @pytest.mark.parametrize(("number", "returncode"), [(signal.SIGTERM, 143), (signal.SIGHUP, 129)])
    async def test_a_signal_to_end_stops_the_run_before_the_command_exits(
        tmp_path: Path, number: signal.Signals, returncode: int
    ) -> None:
        script = "import sys; from without_watch.cli import main; sys.exit(main())"
        async with reporting() as reports:
            command = await asyncio.create_subprocess_exec(
                sys.executable, "-c", script, "--path", str(tmp_path), "--", *reports.command("handles")
            )
            pid = await reports.expect("ready")
            command.send_signal(number)
            assert await reports.expect("handled") == pid
            assert await command.wait() == returncode
            await reports.gone(pid)

    @pytest.mark.parametrize(
        ("hangup", "sent", "returncode"),
        [
            pytest.param(signal.SIG_DFL, ["SIGHUP"], 129, id="handled"),
            pytest.param(signal.SIG_IGN, ["SIGHUP", "SIGTERM"], 143, id="ignored, as under nohup"),
        ],
    )
    def test_a_hangup_ends_the_command_unless_it_was_ignored_at_the_start(
        tmp_path: Path, hangup: signal.Handlers, sent: list[str], returncode: int
    ) -> None:
        argv = ["--path", str(tmp_path), "--", sys.executable, "-c", SIGNALS_ITS_PARENT, *sent]
        before = signal.signal(signal.SIGHUP, hangup)
        try:
            assert main(argv) == returncode
            assert signal.getsignal(signal.SIGHUP) == hangup
        finally:
            signal.signal(signal.SIGHUP, before)


def test_the_console_script_answers_help_with_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    assert capsys.readouterr().out.startswith("usage: without-watch")
