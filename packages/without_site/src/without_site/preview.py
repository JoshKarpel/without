"""
Serving a site's written output as it will be deployed, to look at before deploying
it. Installed with the `without-site[dev]` extra.

`develop` serves pages from memory with a reload script added; this serves exactly the
files `write` produced, so what a browser gets here is what a host serving that
directory sends: the same bytes, at the URLs the layout names, with `inventory`'s
precompressed copies, validators, and range handling. It reads nothing but the
directory, so it previews a build made by any script, or a directory fetched back from
a deployment.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from typing import NoReturn

from without_asgi import ASGIApp
from without_asgi import HttpHandler
from without_asgi import HttpScope
from without_asgi import Inventory
from without_asgi import Outbound
from without_asgi import inventory
from without_asgi import make_asgi_app
from without_asgi import serve_asset
from without_async import sleep_forever
from without_http import Server
from without_http import serving

from without_site.paths import DIRECTORY_INDEX
from without_site.paths import INDEX_FILE
from without_site.paths import PAGE_SUFFIX
from without_site.paths import Layout

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Written:
    """A written site, inventoried: its files, and the file each page's URL is served from."""

    assets: Inventory
    pages: Mapping[str, str]


def page_files(keys: frozenset[str], layout: Layout) -> dict[str, str]:
    """
    The URL each page among the files `keys` is served at, mapped to its file's key.

    A page is recovered from its file by undoing either built-in layout's naming
    (`posts/a/index.html`, `posts/a.html`), and kept only when `layout` writes that page
    to that very file, so an ordinary `404.html` stays a file served at its own name.
    A file both namings fit is the page the first one gives, which keeps one URL per
    file.
    """
    pages: dict[str, str] = {}
    for key in keys:
        if not key.endswith(PAGE_SUFFIX):
            continue
        candidates = [f"/{key.removesuffix(PAGE_SUFFIX)}/"]
        if key == INDEX_FILE or key.endswith(f"/{INDEX_FILE}"):
            # Read as a directory's index first, so `index.html` is `/` rather than `/index/`.
            candidates.insert(0, f"/{key.removesuffix(INDEX_FILE)}")
        page = next((page for page in candidates if layout.file_for(page) == PurePosixPath(key)), None)
        if page is not None:
            pages[layout.url_for(page)] = key
    return pages


def written(directory: Path, layout: Layout) -> Written:
    """Inventory `directory` and find its pages, once, before the first request."""
    assets = inventory(directory, index=INDEX_FILE)
    return Written(assets=assets, pages=page_files(frozenset(assets.assets), layout))


async def file_events(scope: HttpScope, site: Written) -> AsyncIterator[Outbound]:
    """The file a request names: a page by its URL, and any other file by its path."""
    key = site.pages.get(scope.path, scope.path.removeprefix("/"))
    async for event in await serve_asset(scope, site.assets, key):
        yield event


def preview_app(directory: Path, *, layout: Layout = DIRECTORY_INDEX) -> ASGIApp:
    """
    The ASGI app `preview` serves: its lifespan inventories `directory`, and each request
    is answered from it.

    The directory is read once, at startup, as `inventory` reads it, so a rebuild
    written to it afterwards is not served until the app starts again.
    """

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[Written]:
        yield await asyncio.to_thread(written, directory, layout)

    def route(site: Written, scope: HttpScope) -> HttpHandler:
        return lambda inputs: file_events(scope, site)

    return make_asgi_app(lifespan, http=route)


@asynccontextmanager
async def previewing(
    directory: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    layout: Layout = DIRECTORY_INDEX,
) -> AsyncIterator[Server]:
    """
    Serve the site written to `directory` for the `with` block; yields the `Server`,
    whose `port` is the one bound (`port=0` picks one). `preview` is this held open.
    """
    async with serving(preview_app(directory, layout=layout), host=host, port=port) as server:
        logger.info(f"previewing {directory} at http://{server.host}:{server.port}/")
        yield server


async def preview(
    directory: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    layout: Layout = DIRECTORY_INDEX,
) -> NoReturn:
    """
    Serve the site `write` wrote to `directory` at `http://host:port/` until cancelled.

    ```python
    write(site(), Path("public"))
    asyncio.run(preview(Path("public")))
    ```

    `layout` is the one the site was written with, so each page is served at the URL a
    host serves it at. Every file is served as `without_asgi.inventory` serves it, which
    is how a deployment on `without-asgi` serves it; a host with a cache policy, header
    rules, or redirects of its own applies them on top, which this does not imitate.
    """
    async with previewing(directory, host=host, port=port, layout=layout):
        await sleep_forever()
