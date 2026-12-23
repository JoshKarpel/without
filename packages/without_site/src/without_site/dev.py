"""
The development server: build the site, serve it, rebuild it whenever a watched source
changes, and reload the browser. Installed with the `without-site[dev]` extra.

It calls the same `site` function a deploy writes with, so the two cannot drift: a
rebuild calls it again in the same process, where the author's caches make it cost only
what changed. File changes are events and the current build is a behavior the server
samples (`without_streams.sample`), so serving and the reload stream never wait on a
rebuild, and a build that raises leaves the last good one serving.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import time
import traceback
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NoReturn

from without_asgi import ASGIApp
from without_asgi import Event
from without_asgi import HttpHandler
from without_asgi import HttpScope
from without_asgi import Inventory
from without_asgi import Outbound
from without_asgi import Response
from without_asgi import Retry
from without_asgi import ServerSentEvent
from without_asgi import encode_response
from without_asgi import event_stream
from without_asgi import inventory
from without_asgi import make_asgi_app
from without_asgi import serve_asset
from without_asgi import sidecar_suffix
from without_asgi import with_heartbeat
from without_async import Milliseconds
from without_async import sleep_forever
from without_html import Markup
from without_html import body
from without_html import h1
from without_html import head
from without_html import html
from without_html import meta
from without_html import pre
from without_html import render
from without_html import title
from without_http import Server
from without_http import serving
from without_streams import Sample
from without_streams import Stream
from without_streams import sample
from without_streams import stream_from_iterable
from without_watch import watch

from without_site.compress import BUILD_COMPRESSORS
from without_site.files import diff
from without_site.paths import DIRECTORY_INDEX
from without_site.paths import INDEX_FILE
from without_site.paths import Layout
from without_site.paths import is_page
from without_site.write import write

logger = logging.getLogger(__name__)

# The event stream a page's reload script listens on. A path no site writes, under a
# segment named for this package, so it cannot shadow one of the site's own files.
RELOAD_PATH = "/_without-site/events"

# How soon a browser reconnects to the event stream after losing it, which is how long a
# page waits to reload after the server is restarted.
RECONNECT_AFTER = Milliseconds(500)

# Where `reload_script` writes the ids of the build a page was served from.
SERVED = "/* served */"

# The script added to every page the server sends, by `reload_script`. Each `built` event
# names the build being served and the last build that changed anything but a
# stylesheet; the page compares them with the build it was served from, reloads when the
# second changes, and otherwise reloads only its stylesheets when the first does. The
# page starts from its own build rather than from the first event it hears, since a
# build can be published between the page's response and the stream's first event. Both
# ids are numbered under the process's session, so a restart reloads every page. A
# failed build is shown over the page it broke, which stays as it was.
RELOAD_SCRIPT = f"""<script type="module">
const events = new EventSource("{RELOAD_PATH}");
let served = {SERVED};
events.addEventListener("built", (event) => {{
  const latest = JSON.parse(event.data);
  if (latest.content !== served.content) return location.reload();
  if (latest.build !== served.build) {{
    // A new id is a new good build, since a failed one keeps the last good id, so the
    // failure it fixed is no longer shown even when the page itself did not change.
    document.getElementById("without-site-failed")?.remove();
    for (const link of document.querySelectorAll('link[rel="stylesheet"]')) {{
      const url = new URL(link.href);
      if (url.origin !== location.origin) continue;
      url.searchParams.set("without-site-build", latest.build);
      link.href = url.href;
    }}
  }}
  served = latest;
}});
events.addEventListener("failed", (event) => {{
  let overlay = document.getElementById("without-site-failed");
  if (overlay === null) {{
    overlay = document.createElement("pre");
    overlay.id = "without-site-failed";
    overlay.style.cssText =
      "position:fixed;inset:0;margin:0;padding:1rem;overflow:auto;z-index:2147483647;" +
      "background:#fff;color:#a00;white-space:pre-wrap;font:14px/1.4 monospace";
    document.body.append(overlay);
  }}
  overlay.textContent = event.data;
}});
</script>""".encode()

# Every site this serves, as a function from nothing to its files.
type Site = Callable[[], Mapping[str, bytes]]

# The batches of changed paths under the watched roots: first the tree as it stands, then
# one batch per settled burst of edits. Injectable, so a test can say which files changed
# without touching any.
type Changes = Callable[[Sequence[Path]], Stream[frozenset[Path]]]

NO_ASSETS = Inventory(assets=frozendict({}))

# The suffixes of the copies `with_precompressed` makes, which are stylesheets when what
# they copy is one.
SIDECAR_SUFFIXES = tuple(sidecar_suffix(coding.encode()) for coding in BUILD_COMPRESSORS)


@dataclass(frozen=True, slots=True)
class Build:
    """
    What the server is serving: one build of the site, and whether the latest attempt
    to rebuild it failed.

    `id` names the build to browsers, and `content` names the last build that changed
    anything but a stylesheet: a page reloads when `content` changes and reloads only
    its stylesheets when `id` alone does. `files` are what the site function returned,
    kept to compare the next build against. `pages` maps each URL a page is served at to
    its bytes, reload script included, since they are served from memory; every other
    file is served from `assets`, an inventory over the directory the build was written
    to. A failed rebuild keeps the last good build and sets `error`. A first build that
    fails has no files, pages, or assets, so every request is answered with the error.
    """

    id: str
    content: str
    files: Mapping[str, bytes]
    pages: Mapping[str, bytes]
    assets: Inventory
    error: str | None = None


def reload_script(build: str, content: str) -> bytes:
    """
    `RELOAD_SCRIPT` for a page served from the build named `build`, whose content id is
    `content`, so the page compares every later build with the one it shows.
    """
    served = json.dumps({"build": build, "content": content})
    return RELOAD_SCRIPT.replace(SERVED.encode(), served.encode())


def with_reload_script(page: bytes, script: bytes) -> bytes:
    """
    `page` with `script` before its last `</body>`, or after everything when it has
    none, which a browser still runs.
    """
    end = page.lower().rfind(b"</body>")
    if end == -1:
        return page + script
    return page[:end] + script + page[end:]


def failed_page(error: str, script: bytes) -> bytes:
    """The page every request gets when the first build failed: the error, and the reload `script`."""
    document = html(
        attrs={"lang": "en"},
        children=[
            head(children=[meta(attrs={"charset": "utf-8"}), title(children="Build failed")]),
            body(children=[h1(children="The build failed"), pre(children=error), Markup(script.decode())]),
        ],
    )
    return f"<!doctype html>{render(document)}".encode()


def page_response(page: bytes, *, status: int) -> Response:
    """
    A page served from memory, never cached, since the next build may change it.

    A `HEAD` request gets the same response, whose body the transport drops, as it does
    for every file `serve_asset` answers.
    """
    return Response(
        status=status,
        headers=(
            (b"content-type", b"text/html; charset=utf-8"),
            (b"content-length", b"%d" % len(page)),
            (b"cache-control", b"no-store"),
        ),
        body=page,
    )


def is_stylesheet(path: str) -> bool:
    """
    Whether `path` is a stylesheet, or a precompressed copy of one, which a page can swap
    without reloading. A path with none of the suffixes is unchanged by removing them, so
    a plain `.css` path passes too.
    """
    return any(path.removesuffix(suffix).endswith(".css") for suffix in SIDECAR_SUFFIXES)


def content_id(build_id: str, files: Mapping[str, bytes], previous: Build | None) -> str:
    """
    The `content` of a build whose id is `build_id`: the previous build's, when every
    file that differs from it is a stylesheet, and its own otherwise.
    """
    if previous is None or not previous.files:
        # Nothing was built before, or only a failure that a page showed in full.
        return build_id
    changes = diff(previous.files, files)
    if all(is_stylesheet(path) for path in changes.added | changes.removed | changes.changed):
        return previous.content
    return build_id


async def watched(roots: Sequence[Path]) -> AsyncIterator[frozenset[Path]]:
    """
    The paths under `roots` as they stand, then those in each settled batch of changes,
    as `without_watch.watch` reports them.
    """
    async for batch in watch(*roots):  # pragma: no branch - the watch never ends on its own
        yield frozenset(change.path for change in batch)


async def build(site: Site, directory: Path, build_id: str, layout: Layout, previous: Build | None) -> Build:
    """
    Build the site into `directory` and inventory it, off the event loop.

    A build that raises is logged and becomes `previous` with the error set, so the
    last good build goes on serving; with no previous build there is nothing to serve
    but the error.
    """
    start = time.perf_counter()
    try:
        files = await asyncio.to_thread(site)
        await asyncio.to_thread(write, files, directory, layout=layout)
        # A directory's index.html answers for it under either layout, as static hosts do.
        assets = await asyncio.to_thread(inventory, directory, index=INDEX_FILE)
    except Exception:
        error = traceback.format_exc()
        logger.exception("the build failed; the last good build is still being served")
        if previous is None:
            return Build(id=build_id, content=build_id, files={}, pages={}, assets=NO_ASSETS, error=error)
        return replace(previous, error=error)
    content = content_id(build_id, files, previous)
    script = reload_script(build_id, content)
    pages = {layout.url_for(path): with_reload_script(page, script) for path, page in files.items() if is_page(path)}
    logger.info(f"built {len(files)} files in {time.perf_counter() - start:.2f}s")
    return Build(
        id=build_id,
        content=content,
        files=files,
        pages=frozendict(pages),
        assets=assets,
    )


async def builds(
    site: Site,
    roots: Sequence[Path],
    output: Path,
    *,
    layout: Layout,
    changes: Changes,
) -> AsyncIterator[Build]:
    """
    A build for each batch of changes under `roots`, the first of which is the tree as
    it stands.

    Building on the first batch rather than before watching is what makes an edit made
    during a build land in the next batch, the first build's included, whether or not
    the build had read that file yet.

    Each build is written to a directory of its own under `output`, so a request still
    reading the previous one is not cut short; once a build succeeds, only it and the
    one before it are kept.
    """
    session = secrets.token_hex(4)
    kept: list[Path] = []
    latest: Build | None = None
    number = 0
    async for _ in changes(roots):
        directory = output / str(number)
        latest = await build(site, directory, f"{session}-{number}", layout, latest)
        if latest.error is None:
            kept.append(directory)
            while len(kept) > 2:
                await asyncio.to_thread(shutil.rmtree, kept.pop(0))
        yield latest
        number += 1


async def reload_events(current: Sample[Build]) -> AsyncIterator[ServerSentEvent]:
    """
    What a page's reload script hears: the build being served when it connects, and
    every build after, as a `built` event naming it and its `content`, followed by a
    `failed` event carrying the error when the latest attempt failed.
    """
    yield Retry(RECONNECT_AFTER)
    sent: Build | None = None
    while True:
        # `updated` only sees publishes after it starts waiting, and this generator is
        # suspended at each `yield` while the event goes out, so a build published then
        # is caught by comparing with what was sent rather than waiting past it.
        latest = current.current()
        if latest is sent:
            latest = await current.updated()
        yield Event(data=json.dumps({"build": latest.id, "content": latest.content}), type="built")
        if latest.error is not None:
            yield Event(data=latest.error, type="failed")
        sent = latest


async def asset_events(scope: HttpScope, assets: Inventory) -> AsyncIterator[Outbound]:
    """A file from the build's directory, by its path, with everything `serve_asset` handles."""
    async for event in await serve_asset(scope, assets, scope.path.removeprefix("/")):
        yield event


def route(current: Sample[Build], scope: HttpScope) -> HttpHandler:
    """
    Answer a request from the build being served: the reload stream, a page from
    memory, or any other file through `serve_asset`.
    """
    if scope.path == RELOAD_PATH:
        return lambda inputs: event_stream(with_heartbeat(reload_events(current)))
    latest = current.current()
    page = latest.pages.get(scope.path)
    if page is not None:
        return lambda inputs: stream_from_iterable(encode_response(page_response(page, status=200)))
    if latest.error is not None and not latest.pages:
        failed = page_response(failed_page(latest.error, reload_script(latest.id, latest.content)), status=500)
        return lambda inputs: stream_from_iterable(encode_response(failed))
    return lambda inputs: asset_events(scope, latest.assets)


def development_app(
    site: Site,
    *,
    watch: Sequence[Path],
    layout: Layout = DIRECTORY_INDEX,
    changes: Changes = watched,
) -> ASGIApp:
    """
    The ASGI app `develop` serves: its lifespan builds the site and keeps rebuilding it,
    and each request is answered from the build being served (see `route`).

    Any ASGI server can run it; `develop` runs it on `without_http.serving`.
    """

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[Sample[Build]]:
        with TemporaryDirectory(prefix="without-site-develop-") as output:
            stream = builds(site, watch, Path(output), layout=layout, changes=changes)
            async with sample(stream) as current:
                yield current

    return make_asgi_app(lifespan, http=route)


@asynccontextmanager
async def developing(
    site: Site,
    *,
    watch: Sequence[Path],
    host: str = "127.0.0.1",
    port: int = 8000,
    layout: Layout = DIRECTORY_INDEX,
    changes: Changes = watched,
) -> AsyncIterator[Server]:
    """
    Serve `site` for the `with` block, rebuilding it whenever a file under `watch`
    changes; yields the `Server`, whose `port` is the one bound (`port=0` picks one).

    `develop` is this held open. It is a context manager of its own so a test, or a
    script that does something else while serving, can drive it; see `develop` for
    what it does.
    """
    app = development_app(site, watch=watch, layout=layout, changes=changes)
    async with serving(app, host=host, port=port) as server:
        logger.info(f"serving the site at http://{server.host}:{server.port}/")
        yield server


async def develop(
    site: Site,
    *,
    watch: Sequence[Path],
    host: str = "127.0.0.1",
    port: int = 8000,
    layout: Layout = DIRECTORY_INDEX,
) -> NoReturn:
    """
    Serve `site` at `http://host:port/`, rebuilding it and reloading the browser
    whenever a file under `watch` changes, until cancelled.

    ```python
    asyncio.run(develop(site, watch=[Path("content"), Path("style.css")]))
    ```

    `site` is the function a deploy writes from, `write(site(), ...)`, and is called
    in a worker thread, so the server keeps answering during a rebuild. It is called
    again in the same process on each change, which is what lets an `lru_cache` on a
    parse or build function make a rebuild cost only what changed. So `watch` holds
    what the build reads, not the code that reads it: no cache key holds a function's
    code, so a rebuild after a code change would serve the old code's output. Restart
    the process on a code change instead, from outside it:

    ```console
    $ without-watch --select '*.py' -- python build.py
    ```

    A build is written to a temporary directory and served the way a static host
    serves it: every file but the pages through `without_asgi.inventory` and
    `serve_asset`, with their content coding, conditional, range, and trailing-slash
    handling, and the precompressed copies `with_precompressed` made. Pages are served
    from memory instead, each with a script added that reloads it when a new build is
    served, so they are not compressed or revalidated. A build that raises is logged
    and shown over the page in the browser, and the last good build keeps serving.

    `layout` is the one the site is deployed with, so pages are served at the URLs the
    host serves them at.
    """
    async with developing(site, watch=watch, host=host, port=port, layout=layout):
        await sleep_forever()
