"""
Serve the canned responses on an ephemeral port, printing `listening on <port>` once ready.

The client benchmark's server process: `benchmarks.client.bench` launches this module and
reads the port from its first line.
"""

from __future__ import annotations

import argparse
import asyncio

from without_async import sleep_forever

from benchmarks.client.canned import start


async def serve(host: str, port: int) -> None:
    server = await start(host, port)
    print(f"listening on {server.sockets[0].getsockname()[1]}", flush=True)
    await sleep_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    arguments = parser.parse_args()
    asyncio.run(serve(arguments.host, arguments.port))


if __name__ == "__main__":
    main()
