"""
Structured logging cost: one JSON line per call, end to end, and a filtered call.

Every contender renders the same envelope (`timestamp`, `level`, `logger`, `message`)
plus the call's fields, flat, as one JSON object per line, into an in-memory list, so
no file or terminal write is timed. *Emitted* is a burst of `info` calls, timed until
every line has been rendered, which for without-logging includes draining its queue:
the cost of a log line is all of it, wherever in the program it is paid. *Filtered*
is the same burst at `debug`, below every logger's threshold, which is the cost a
disabled log call leaves in a hot path.

The floor builds each line by hand, `json.dumps` over a dict with a fresh timestamp,
which is what a JSON log line costs once no logging library is involved.
"""

from __future__ import annotations

import argparse
import asyncio
from functools import partial

from benchmarks.logs.contenders import CONTENDERS
from benchmarks.logs.contenders import FLOOR
from benchmarks.logs.contenders import agreed_lines
from benchmarks.timing import measure_async
from benchmarks.timing import print_comparison


async def run(*, count: int, number: int, repeat: int, collect: bool) -> None:
    await agreed_lines(min(count, 50))
    for enabled, label in ((True, "emitted"), (False, "filtered")):
        print(f"\n{label}: {count:,} {'info' if enabled else 'debug'} calls on an INFO logger")
        timings = {
            name: await measure_async(partial(contender, count, enabled), number=number, repeat=repeat, collect=collect)
            for name, contender in CONTENDERS.items()
            # A filtered call has no line to build, so the floor has nothing to measure.
            if enabled or name != FLOOR
        }
        print_comparison(timings, per=count, unit="call", floor=FLOOR if enabled else None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--count", type=int, default=5_000, help="log calls per timed run")
    parser.add_argument("--number", type=int, default=1, help="runs per timed batch")
    parser.add_argument("--repeat", type=int, default=9, help="timed batches per contender")
    parser.add_argument("--gc-off", action="store_true", help="measure with the collector disabled")
    arguments = parser.parse_args()
    print(f"garbage collection {'off' if arguments.gc_off else 'on'}, best of {arguments.repeat} batches")
    asyncio.run(
        run(count=arguments.count, number=arguments.number, repeat=arguments.repeat, collect=not arguments.gc_off)
    )


if __name__ == "__main__":
    main()
