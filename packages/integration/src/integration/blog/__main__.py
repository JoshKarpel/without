"""
Serve the example blog while editing it: `python -m integration.blog [--port 8000]`.

The development server builds the blog with the same `site` function the tests and the
benchmark call, rebuilds it when anything in this package changes (its content, or its
code, which restarts the process), and reloads the browser.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from functools import partial
from pathlib import Path

from without_site.dev import develop

from integration.blog.site import CONTENT
from integration.blog.site import site

if __name__ == "__main__":  # pragma: no cover - serves until interrupted; `develop` is tested on its own
    parser = argparse.ArgumentParser(description="Serve the example blog, rebuilding it as its sources change.")
    parser.add_argument("--port", type=int, default=8000, help="the port to serve on")
    port = parser.parse_args().port
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    base = f"http://127.0.0.1:{port}"
    asyncio.run(develop(partial(site, CONTENT, base), watch=[Path(__file__).parent], port=port))
