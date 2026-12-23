"""
Serve the example blog while editing it: `just blog [--port 8000]`.

The development server builds the blog with the same `site` function the tests and the
benchmark call, rebuilds it when its content changes, and reloads the browser. `just
blog` runs this under `without-watch --select '*.py'`, which restarts it when any package's
code changes, since a rebuild in the same process would serve the old code's output.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from contextlib import suppress
from functools import partial

from without_site.dev import develop

from integration.blog.site import CONTENT
from integration.blog.site import site

if __name__ == "__main__":  # pragma: no cover - serves until interrupted; `develop` is tested on its own
    parser = argparse.ArgumentParser(description="Serve the example blog, rebuilding it as its content changes.")
    parser.add_argument("--port", type=int, default=8000, help="the port to serve on")
    port = parser.parse_args().port
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    base = f"http://127.0.0.1:{port}"
    # `without-watch` stops the server with SIGINT on every code change, so an interrupt is
    # how it ends rather than an error worth a traceback.
    with suppress(KeyboardInterrupt):
        asyncio.run(develop(partial(site, CONTENT, base), watch=[CONTENT], port=port))
