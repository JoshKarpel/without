from __future__ import annotations

import asyncio
import logging
import re
import socket
from pathlib import Path

import pytest
from without_http import ConnectionPool
from without_http import request
from without_http.testing import asgi_client
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import Layout
from without_site import with_precompressed
from without_site import write
from without_site.preview import page_files
from without_site.preview import preview
from without_site.preview import preview_app
from without_site.preview import previewing

ORIGIN = "http://testserver"
HOME = b"<!doctype html><p>home</p>"
POST = b"<!doctype html><p>a post</p>"
NOT_FOUND = b"<!doctype html><p>not found</p>"
STYLE = b"body { margin: 0 auto; max-width: 40rem; }\n" * 20
SITE = {"/": HOME, "/posts/a/": POST, "/404.html": NOT_FOUND, "/style.css": STYLE}


async def fetch(
    directory: Path, layout: Layout, path: str, *headers: tuple[bytes, bytes]
) -> tuple[int, dict[bytes, bytes], bytes]:
    """The status, headers, and body a preview of `directory` answers `path` with."""
    async with (
        asgi_client(preview_app(directory, layout=layout)) as client,
        request(client, "GET", f"{ORIGIN}{path}", headers=headers) as (head, body),
    ):
        return head.status, dict(head.headers), await body.read()


@pytest.mark.parametrize(
    ("layout", "path", "content"),
    [
        (DIRECTORY_INDEX, "/", HOME),
        (DIRECTORY_INDEX, "/posts/a/", POST),
        (DIRECTORY_INDEX, "/404.html", NOT_FOUND),
        (DIRECTORY_INDEX, "/style.css", STYLE),
        (HTML_SUFFIX, "/", HOME),
        (HTML_SUFFIX, "/posts/a", POST),
        (HTML_SUFFIX, "/404.html", NOT_FOUND),
        (HTML_SUFFIX, "/style.css", STYLE),
    ],
)
async def test_each_file_is_served_at_the_url_its_layout_names(
    tmp_path: Path, layout: Layout, path: str, content: bytes
) -> None:
    write(SITE, tmp_path / "public", layout=layout)

    status, _, body = await fetch(tmp_path / "public", layout, path)

    assert (status, body) == (200, content)


@pytest.mark.parametrize(("layout", "path"), [(HTML_SUFFIX, "/posts/a/"), (DIRECTORY_INDEX, "/404/")])
async def test_a_url_the_layout_does_not_serve_a_page_at_is_not_found(
    tmp_path: Path, layout: Layout, path: str
) -> None:
    write(SITE, tmp_path / "public", layout=layout)

    status, _, _ = await fetch(tmp_path / "public", layout, path)

    assert status == 404


async def test_a_precompressed_copy_is_served_to_a_browser_that_accepts_it(tmp_path: Path) -> None:
    files = with_precompressed(SITE)
    write(files, tmp_path / "public")

    status, headers, body = await fetch(tmp_path / "public", DIRECTORY_INDEX, "/style.css", (b"accept-encoding", b"br"))

    assert (status, headers[b"content-encoding"], body) == (200, b"br", files["/style.css.br"])


@pytest.mark.parametrize(
    ("layout", "pages"),
    [
        (DIRECTORY_INDEX, {"/": "index.html", "/posts/a/": "posts/a/index.html"}),
        (
            HTML_SUFFIX,
            {"/": "index.html", "/posts/a": "posts/a.html", "/404": "404.html", "/posts/a/index": "posts/a/index.html"},
        ),
    ],
)
def test_a_pages_url_is_found_from_the_file_its_layout_writes_it_to(layout: Layout, pages: dict[str, str]) -> None:
    keys = frozenset({"index.html", "posts/a/index.html", "posts/a", "posts/a/", "posts/a.html", "404.html", "a.css"})

    assert page_files(keys, layout) == pages


def test_a_file_named_like_a_page_that_the_layout_would_not_write_is_not_a_page() -> None:
    assert page_files(frozenset({"404.html", "posts/a.html", "about/index.html"}), DIRECTORY_INDEX) == {
        "/about/": "about/index.html"
    }


async def test_previewing_serves_the_directory_over_a_socket(tmp_path: Path) -> None:
    write(SITE, tmp_path / "public")

    async with (
        previewing(tmp_path / "public", port=0) as server,
        ConnectionPool() as pool,
        request(pool, "GET", f"http://{server.host}:{server.port}/posts/a/") as (head, body),
    ):
        assert head.status == 200
        assert await body.read() == POST


class Announcements(logging.Handler):
    """Each message logged while attached, in a queue a test can wait on."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: asyncio.Queue[str] = asyncio.Queue()

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.put_nowait(record.getMessage())


def unused_port() -> int:
    """A port nothing is listening on, for a server that cannot be asked which one it bound."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


async def test_preview_serves_at_the_port_and_layout_it_is_given_until_cancelled(tmp_path: Path) -> None:
    write(SITE, tmp_path / "public", layout=HTML_SUFFIX)
    announcements = Announcements()
    logger = logging.getLogger("without_site.preview")
    logger.addHandler(announcements)
    logger.setLevel(logging.INFO)
    port = unused_port()
    running = asyncio.create_task(preview(tmp_path / "public", port=port, layout=HTML_SUFFIX))
    try:
        async with asyncio.timeout(10):
            message = await announcements.messages.get()
        served = re.search(r"http://\S+", message)
        assert served is not None
        async with ConnectionPool() as pool, request(pool, "GET", f"{served.group()}posts/a") as (head, body):
            assert head.status == 200
            assert await body.read() == POST
    finally:
        running.cancel()
        logger.removeHandler(announcements)
        logger.setLevel(logging.NOTSET)
    with pytest.raises(asyncio.CancelledError):
        await running
    assert message == f"previewing {tmp_path / 'public'} at http://127.0.0.1:{port}/"


async def test_a_pages_url_without_its_slash_redirects_to_it(tmp_path: Path) -> None:
    write(SITE, tmp_path / "public")

    status, headers, _ = await fetch(tmp_path / "public", DIRECTORY_INDEX, "/posts/a")

    assert (status, headers[b"location"]) == (302, b"a/")
