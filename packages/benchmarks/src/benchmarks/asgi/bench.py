"""
Framework cost in-process: each app's ASGI callable, driven directly, with no server.

The whole-stack harness (`benchmarks.harness`) measures framework *plus* server *plus*
the kernel's loopback, and at saturation the server's HTTP parser dominates. This one
removes everything below the ASGI boundary: a request is a prebuilt scope dict, a
`receive` that hands over the body, and a `send` that collects the messages, so the
only code that runs is the framework's routing, extraction, handler, and encoding.
"""

from __future__ import annotations

import argparse
import asyncio

from without_http.lifespan import run_lifespan

from benchmarks.asgi.contenders import CONTENDERS
from benchmarks.asgi.contenders import ENDPOINTS
from benchmarks.asgi.contenders import FLOOR
from benchmarks.asgi.contenders import Endpoint
from benchmarks.asgi.contenders import agreed_reply
from benchmarks.asgi.contenders import replies
from benchmarks.asgi.contenders import requester
from benchmarks.timing import Timing
from benchmarks.timing import measure_async
from benchmarks.timing import print_comparison


async def compare(endpoint: Endpoint, *, number: int, repeat: int, collect: bool) -> None:
    """Prove every contender agrees on `endpoint`, then time each and print the table."""
    status, _payload = agreed_reply(endpoint.name, await replies(endpoint))
    print(f"\n{endpoint.name}: {endpoint.method} {endpoint.path} -> {status}")
    timings: dict[str, Timing] = {}
    for name, build in CONTENDERS.items():
        app = build()
        async with run_lifespan(app):
            timings[name] = await measure_async(requester(app, endpoint), number=number, repeat=repeat, collect=collect)
    print_comparison(timings, per=1, unit="request", floor=FLOOR)


async def run(*, endpoints: tuple[Endpoint, ...], number: int, repeat: int, collect: bool) -> None:
    for endpoint in endpoints:
        await compare(endpoint, number=number, repeat=repeat, collect=collect)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--number", type=int, default=2_000, help="requests per timed batch")
    parser.add_argument("--repeat", type=int, default=9, help="timed batches per contender")
    parser.add_argument("--gc-off", action="store_true", help="measure with the collector disabled")
    parser.add_argument(
        "--endpoint",
        action="append",
        choices=[endpoint.name for endpoint in ENDPOINTS],
        help="run only this endpoint; repeat for several (default: all)",
    )
    arguments = parser.parse_args()
    selected = tuple(e for e in ENDPOINTS if arguments.endpoint is None or e.name in arguments.endpoint)
    print(f"garbage collection {'off' if arguments.gc_off else 'on'}, best of {arguments.repeat} batches")
    asyncio.run(run(endpoints=selected, number=arguments.number, repeat=arguments.repeat, collect=not arguments.gc_off))


if __name__ == "__main__":
    main()
