# Throwaway probe of how long real bursts last on each native backend, and the
# gaps inside them, to choose `watch`'s `quiet` and `max_wait` from measurements.
# Each finding is a `probe:` warning in the warnings summary of a passing run.
# Delete this module once its numbers are recorded in the guide.

import asyncio
import os
import subprocess
import time
import warnings
from collections.abc import AsyncIterator
from itertools import pairwise
from pathlib import Path

import pytest
from without_streams import Stream
from without_watch import watch
from without_watch.hints import Hint
from without_watch.watcher import native

REPEATS = 5
SETTLE = 0.6
QUIETS_MS = (10, 25, 50, 100, 200)
GIT_ENVIRONMENT = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=probe", "-c", "user.email=probe@example.invalid", *arguments],
        cwd=root,
        env=GIT_ENVIRONMENT,
        check=True,
        capture_output=True,
    )


def repository(root: Path, files: int) -> None:
    git(root, "init", "-q", "-b", "first")
    for index in range(files):
        path = root / f"package{index % 8}" / f"module{index % 3}" / f"file{index}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"first = {index}\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first")
    git(root, "checkout", "-q", "-b", "second")
    for index in range(files):
        (root / f"package{index % 8}" / f"module{index % 3}" / f"file{index}.py").write_text(f"second = {index}\n" * 20)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "second")


def saved(path: Path, text: str) -> None:
    """An editor's safe save: the new text to a temporary file, renamed over the old."""
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text)
    temporary.replace(path)


async def recorded(root: Path, change: list[str] | None, save: Path | None) -> list[float]:
    stamps: list[float] = []
    base = native()

    async def recording(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
        async for hint in base(roots, desired):
            stamps.append(time.monotonic())
            yield hint

    batches = watch(root, backend=recording, prune=lambda path, is_directory: path.name == ".git")

    async def drain() -> None:
        async for _ in batches:
            pass

    await anext(batches)
    consumer = asyncio.create_task(drain())
    await asyncio.sleep(SETTLE)
    started = time.monotonic()
    if change is not None:
        await asyncio.to_thread(git, root, *change)
    if save is not None:
        await asyncio.to_thread(saved, save, f"saved at {started}\n")
    await asyncio.sleep(SETTLE)
    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)
    await batches.aclose()
    return [stamp - started for stamp in stamps if stamp >= started]


def described(name: str, runs: list[list[float]]) -> str:
    lines = [f"probe: {name}"]
    for stamps in runs:
        gaps = [(later - earlier) * 1000 for earlier, later in pairwise(stamps)]
        top = " ".join(f"{gap:.1f}" for gap in sorted(gaps, reverse=True)[:4])
        batches = " ".join(f"q{quiet}={1 + sum(gap > quiet for gap in gaps)}" for quiet in QUIETS_MS)
        span = (stamps[-1] - stamps[0]) * 1000
        lines.append(f"  hints={len(stamps)} first={stamps[0] * 1000:.1f}ms span={span:.1f}ms gaps=[{top}] {batches}")
    return "\n".join(lines)


@pytest.mark.timeout(180)
@pytest.mark.filterwarnings("always:probe")
@pytest.mark.asyncio(loop_factories=["asyncio"])
@pytest.mark.parametrize("files", [16, 400])
async def test_a_checkout_burst(tmp_path: Path, files: int) -> None:
    repository(tmp_path, files)
    runs = [
        await recorded(tmp_path, ["checkout", "-q", branch], None)
        for _ in range(REPEATS)
        for branch in ("first", "second")
    ]

    warnings.warn(described(f"git checkout of {files} files", runs), stacklevel=1)


@pytest.mark.timeout(180)
@pytest.mark.filterwarnings("always:probe")
@pytest.mark.asyncio(loop_factories=["asyncio"])
async def test_a_save_burst(tmp_path: Path) -> None:
    (tmp_path / "package").mkdir()
    (tmp_path / "package" / "module.py").write_text("before\n")
    runs = [await recorded(tmp_path, None, tmp_path / "package" / "module.py") for _ in range(REPEATS)]

    warnings.warn(described("write-and-rename save", runs), stacklevel=1)
