"""
HTTP client cost: keep-alive GETs against a canned-response server in its own process.

The server (`benchmarks.client.canned`) answers with prebuilt bytes, so its CPU per request is
small and reported beside each client's: if it ever approaches the client's, the run
measured the server. Every client gets a pool at least as large as the concurrency, so
no request waits for a connection, and runs on the default asyncio loop.

Three scenarios: sequential small requests (one in flight: the client's per-request
latency), concurrent small requests (many in flight: per-request CPU under load), and
sequential large bodies (bytes moved per second).

The floor is a fixed set of asyncio stream connections writing a request line and
reading `content-length` bytes back: what a GET costs once no HTTP library is involved.
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psutil

from benchmarks.client.contenders import CONTENDERS
from benchmarks.client.contenders import Fetch
from benchmarks.client.contenders import agreed_bodies
from benchmarks.timing import format_duration


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    path: str
    requests: int
    concurrency: int


@dataclass(frozen=True, slots=True)
class Run:
    """One timed batch: wall time, and CPU seconds each process spent on it."""

    wall: float
    client_cpu: float
    server_cpu: float


async def batch(fetch: Fetch, scenario: Scenario) -> None:
    """Send `scenario.requests` GETs, `scenario.concurrency` in flight at a time."""
    per_worker, extra = divmod(scenario.requests, scenario.concurrency)

    async def worker(count: int) -> None:
        for _ in range(count):
            await fetch(scenario.path)

    async with asyncio.TaskGroup() as group:
        for index in range(scenario.concurrency):
            group.create_task(worker(per_worker + (index < extra)))


def cpu_seconds(process: psutil.Process) -> float:
    times = process.cpu_times()
    return times.user + times.system


async def timed(fetch: Fetch, scenario: Scenario, server: psutil.Process, *, repeat: int) -> list[Run]:
    await batch(fetch, Scenario(scenario.name, scenario.path, scenario.concurrency * 4, scenario.concurrency))
    runs = []
    for _ in range(repeat):
        server_before, client_before, start = cpu_seconds(server), time.process_time(), time.perf_counter()
        await batch(fetch, scenario)
        runs.append(
            Run(
                wall=time.perf_counter() - start,
                client_cpu=time.process_time() - client_before,
                server_cpu=cpu_seconds(server) - server_before,
            )
        )
    return runs


def report(scenario: Scenario, results: dict[str, list[Run]], *, size: int) -> None:
    print(f"\n{scenario.name}: {scenario.requests:,} GET {scenario.path}, {scenario.concurrency} in flight")
    print(f"  {'client':<18}{'req/s':>10}{'MB/s':>9}{'client CPU/req':>16}{'server CPU/req':>16}{'spread':>9}")
    for name, runs in sorted(results.items(), key=lambda item: min(run.wall for run in item[1])):
        walls = sorted(run.wall for run in runs)
        best = walls[0]
        client = min(run.client_cpu for run in runs) / scenario.requests
        # The server's CPU time comes from the kernel in clock ticks (10ms on Linux), so
        # the minimum of a few batches can read as zero: total it across them instead.
        server = sum(run.server_cpu for run in runs) / (scenario.requests * len(runs))
        throughput = f"{scenario.requests * size / best / 1e6:>9,.0f}" if size >= 65_536 else f"{'':>9}"
        print(
            f"  {name:<18}{scenario.requests / best:>10,.0f}{throughput}"
            f"{format_duration(client * 1e9):>16}{format_duration(server * 1e9):>16}"
            f"{(walls[len(walls) // 2] - best) / best:>8.1%}"
        )


@contextmanager
def canned_server() -> Iterator[tuple[str, psutil.Process]]:
    """Run `benchmarks.client.server` in a subprocess, yielding its base URL and process."""
    process = subprocess.Popen([sys.executable, "-m", "benchmarks.client.server"], stdout=subprocess.PIPE, text=True)
    try:
        if process.stdout is None:
            raise RuntimeError("the server's stdout was not captured")
        line = process.stdout.readline()
        if not line.startswith("listening on "):
            raise SystemExit(f"the canned server did not start: {line!r}")
        yield f"http://127.0.0.1:{line.removeprefix('listening on ').strip()}", psutil.Process(process.pid)
    finally:
        process.terminate()
        process.wait()


async def run(scenarios: tuple[Scenario, ...], *, repeat: int) -> None:
    with canned_server() as (base, server):
        bodies = await agreed_bodies(base)
        for scenario in scenarios:
            results = {}
            for name, open_client in CONTENDERS.items():
                async with open_client(base, scenario.concurrency) as fetch:
                    results[name] = await timed(fetch, scenario, server, repeat=repeat)
            report(scenario, results, size=len(bodies[scenario.path]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--requests", type=int, default=4_000, help="small requests per timed batch")
    parser.add_argument("--concurrency", type=int, default=32, help="requests in flight in the concurrent scenario")
    parser.add_argument("--large-requests", type=int, default=200, help="1 MiB requests per timed batch")
    parser.add_argument("--repeat", type=int, default=5, help="timed batches per client and scenario")
    arguments = parser.parse_args()
    scenarios = (
        Scenario("sequential", "/small", arguments.requests, 1),
        Scenario("concurrent", "/small", arguments.requests, arguments.concurrency),
        Scenario("large bodies", "/large", arguments.large_requests, 1),
    )
    asyncio.run(run(scenarios, repeat=arguments.repeat))


if __name__ == "__main__":
    main()
