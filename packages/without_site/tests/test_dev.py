from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
from collections.abc import AsyncIterator
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

import pytest
from without_asgi import Event
from without_asgi import ReceivedEvent
from without_asgi import parse_events
from without_http import ConnectionPool
from without_http import request
from without_http.testing import asgi_client
from without_site import BUILD_COMPRESSORS
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import Layout
from without_site import with_precompressed
from without_site.dev import NO_ASSETS
from without_site.dev import RELOAD_PATH
from without_site.dev import RELOAD_SCRIPT
from without_site.dev import SERVED
from without_site.dev import Build
from without_site.dev import builds
from without_site.dev import develop
from without_site.dev import developing
from without_site.dev import development_app
from without_site.dev import failed_page
from without_site.dev import is_stylesheet
from without_site.dev import reload_events
from without_site.dev import reload_script
from without_site.dev import watched
from without_site.dev import with_reload_script
from without_streams import sample

PAGE = b"<!doctype html><html><body><p>first</p></body></html>"
EDITED = b"<!doctype html><html><body><p>edited</p></body></html>"
STYLE = b"body { margin: 0 auto; max-width: 40rem; }\n" * 20
RESTYLED = b"body { margin: 0 auto; max-width: 50rem; }\n" * 20
ORIGIN = "http://testserver"
# A stand-in for a reload script, where a test is about where one goes rather than what it says.
SCRIPT = b"<script>reload()</script>"
SERVED_IDS = re.compile(rb"let served = (\{.*?\});")


def served_from(page: bytes) -> tuple[str, str]:
    """The build id and content id the reload script in `page` starts from."""
    found = SERVED_IDS.search(page)
    assert found is not None
    served = json.loads(found.group(1))
    return served["build"], served["content"]


def reloading(expected: bytes, page: bytes) -> bytes:
    """
    `expected` as the server sends it, with the reload script starting from the build
    `page` names, for a test about the page rather than which build served it.
    """
    return with_reload_script(expected, reload_script(*served_from(page)))


class Versions:
    """A site that returns each of `versions` in turn, then the last one forever; an exception is raised."""

    def __init__(self, *versions: Mapping[str, bytes] | Exception) -> None:
        self.versions = versions
        self.calls = 0

    def __call__(self) -> Mapping[str, bytes]:
        version = self.versions[min(self.calls, len(self.versions) - 1)]
        self.calls += 1
        if isinstance(version, Exception):
            raise version
        return version


class Edits:
    """
    The changes a test announces, in place of watching any files, after a first batch
    already queued, standing for the tree as it stands.
    """

    def __init__(self) -> None:
        self.queue: asyncio.Queue[frozenset[Path]] = asyncio.Queue()
        self.queue.put_nowait(frozenset())

    async def changes(self, roots: Sequence[Path]) -> AsyncIterator[frozenset[Path]]:
        while True:
            yield await self.queue.get()

    def edit(self, *names: str) -> None:
        self.queue.put_nowait(frozenset(Path(name) for name in names))


def test_the_reload_script_goes_before_the_last_closing_body_tag() -> None:
    page = b"<html><body><p>&lt;/body&gt;</p></BODY></html>"

    assert with_reload_script(page, SCRIPT) == b"<html><body><p>&lt;/body&gt;</p>" + SCRIPT + b"</BODY></html>"


def test_the_reload_script_goes_before_the_closing_body_tag_not_one_written_out_earlier() -> None:
    page = b'<body><script>document.write("</body>")</script></body>'

    assert with_reload_script(page, SCRIPT) == b'<body><script>document.write("</body>")</script>' + SCRIPT + b"</body>"


def test_the_failed_page_shows_the_error_escaped_with_the_reload_script() -> None:
    assert failed_page("Traceback: <bad> & worse", SCRIPT) == (
        b'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Build failed</title></head>'
        b"<body><h1>The build failed</h1><pre>Traceback: &lt;bad&gt; &amp; worse</pre>" + SCRIPT + b"</body></html>"
    )


def test_the_reload_script_is_appended_to_a_page_with_no_closing_body_tag() -> None:
    assert with_reload_script(b"<p>fragment", SCRIPT) == b"<p>fragment" + SCRIPT


def test_a_pages_reload_script_starts_from_the_build_it_was_served_from() -> None:
    script = reload_script("3f9a1c0b-2", "3f9a1c0b-1")

    assert script == RELOAD_SCRIPT.replace(SERVED.encode(), b'{"build": "3f9a1c0b-2", "content": "3f9a1c0b-1"}')


async def get(
    client: ConnectionPool | object, path: str, *headers: tuple[bytes, bytes]
) -> tuple[int, dict[bytes, bytes], bytes]:
    """The status, headers, and body of a `GET` for `path`."""
    async with request(client, "GET", f"{ORIGIN}{path}", headers=headers) as (head, body):  # type: ignore[arg-type]
        return head.status, dict(head.headers), await body.read()


async def next_events(events: AsyncIterator[ReceivedEvent], count: int) -> list[tuple[str, str]]:
    """The next `count` events on the reload stream, as their types and data."""
    received = []
    async with asyncio.timeout(10):
        for _ in range(count):
            event = await anext(events)
            received.append((event.type, event.data))
    return received


async def test_a_page_is_served_from_memory_with_the_reload_script() -> None:
    edits = Edits()
    app = development_app(Versions({"/": PAGE}), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        status, headers, page = await get(client, "/")

    assert (status, page) == (200, reloading(PAGE, page))
    assert headers[b"content-type"] == b"text/html; charset=utf-8"
    assert headers[b"cache-control"] == b"no-store"


async def test_a_head_request_for_a_page_has_its_headers_and_no_body() -> None:
    edits = Edits()
    app = development_app(Versions({"/": PAGE}), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        _, _, page = await get(client, "/")
        async with request(client, "HEAD", f"{ORIGIN}/") as (head, body):
            assert head.status == 200
            assert dict(head.headers)[b"content-length"] == b"%d" % len(page)
            assert await body.read() == b""


async def test_any_other_file_is_served_as_a_host_serves_it_precompressed_copies_included() -> None:
    edits = Edits()
    files = with_precompressed({"/": PAGE, "/style.css": STYLE}, {"br": BUILD_COMPRESSORS["br"]})
    app = development_app(Versions(files), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        status, headers, body = await get(client, "/style.css", (b"accept-encoding", b"br"))
        missing, _, _ = await get(client, "/nowhere.css")

    assert (status, headers[b"content-encoding"], body) == (200, b"br", files["/style.css.br"])
    assert missing == 404


async def test_a_page_asked_for_without_its_trailing_slash_is_redirected_as_a_host_would() -> None:
    edits = Edits()
    app = development_app(Versions({"/": PAGE, "/posts/a/": PAGE}), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        status, headers, _ = await get(client, "/posts/a")

    assert (status, headers[b"location"]) == (302, b"a/")


@pytest.mark.parametrize(("layout", "url"), [(DIRECTORY_INDEX, "/posts/a/"), (HTML_SUFFIX, "/posts/a")])
async def test_a_page_is_served_at_the_url_its_layout_gives_it(layout: Layout, url: str) -> None:
    edits = Edits()
    app = development_app(
        Versions({"/": PAGE, "/posts/a/": EDITED}),
        watch=[],
        layout=layout,
        changes=edits.changes,
    )

    async with asgi_client(app) as client:
        status, _, page = await get(client, url)

    assert (status, page) == (200, reloading(EDITED, page))


async def test_a_change_rebuilds_the_site_and_tells_the_browser_the_build_changed() -> None:
    edits = Edits()
    site = Versions({"/": PAGE}, {"/": EDITED})
    app = development_app(site, watch=[], changes=edits.changes)

    async with asgi_client(app) as client, request(client, "GET", f"{ORIGIN}{RELOAD_PATH}") as (head, body):
        events = aiter(parse_events(body))
        [(kind, first)] = await next_events(events, 1)
        edits.edit("content/a.md")
        [(kind_after, second)] = await next_events(events, 1)
        _, _, page = await get(client, "/")

    assert head.status == 200
    assert (kind, kind_after) == ("built", "built")
    assert first != second
    assert page == with_reload_script(EDITED, reload_script(**json.loads(second)))


async def test_a_failed_rebuild_keeps_the_last_good_build_and_reports_the_error() -> None:
    edits = Edits()
    site = Versions({"/": PAGE}, RuntimeError("the post has no title"))
    app = development_app(site, watch=[], changes=edits.changes)

    async with asgi_client(app) as client, request(client, "GET", f"{ORIGIN}{RELOAD_PATH}") as (_, body):
        events = aiter(parse_events(body))
        [(_, first)] = await next_events(events, 1)
        edits.edit("content/a.md")
        [built, (failed, error)] = await next_events(events, 2)
        _, _, page = await get(client, "/")

    assert built == ("built", first)
    assert failed == "failed"
    assert "RuntimeError: the post has no title" in error
    assert page == with_reload_script(PAGE, reload_script(**json.loads(first)))


async def test_a_failed_first_build_answers_every_request_with_the_error_until_a_build_succeeds() -> None:
    edits = Edits()
    site = Versions(RuntimeError("the post has no title"), {"/": PAGE})
    app = development_app(site, watch=[], changes=edits.changes)

    async with asgi_client(app) as client, request(client, "GET", f"{ORIGIN}{RELOAD_PATH}") as (_, body):
        status, _, failed_page = await get(client, "/style.css")
        events = aiter(parse_events(body))
        [(_, failed), _] = await next_events(events, 2)
        edits.edit("content/a.md")
        [(_, built)] = await next_events(events, 1)
        fixed, _, page = await get(client, "/")

    assert status == 500
    assert b"RuntimeError: the post has no title" in failed_page
    assert reload_script(**json.loads(failed)) in failed_page
    assert (fixed, page) == (200, with_reload_script(PAGE, reload_script(**json.loads(built))))


async def collect_builds(stream: AsyncIterator[Build], edits: Edits, count: int) -> list[Build]:
    """The first build from `stream` and the next `count`, announcing one edit before each."""
    built = [await anext(stream)]
    for _ in range(count):
        edits.edit("content/a.md")
        built.append(await anext(stream))
    return built


def build_directories(output: Path) -> list[str]:
    """The names of the build directories left under `output`, in order."""
    return sorted(entry.name for entry in output.iterdir())


async def test_only_the_latest_two_good_builds_are_kept_on_disk(tmp_path: Path) -> None:
    edits = Edits()
    stream = builds(Versions({"/": PAGE}), [], tmp_path, layout=DIRECTORY_INDEX, changes=edits.changes)

    await collect_builds(stream, edits, 3)

    assert build_directories(tmp_path) == ["2", "3"]


async def test_a_failed_build_does_not_make_room_by_deleting_the_one_being_served(tmp_path: Path) -> None:
    edits = Edits()
    site = Versions({"/": PAGE}, {"/": EDITED}, RuntimeError("broken"))
    stream = builds(site, [], tmp_path, layout=DIRECTORY_INDEX, changes=edits.changes)

    built = await collect_builds(stream, edits, 3)

    assert [build.error is None for build in built] == [True, True, False, False]
    assert build_directories(tmp_path) == ["0", "1"]


async def test_an_edit_made_during_the_first_build_is_built(tmp_path: Path) -> None:
    content = tmp_path / "content"
    content.mkdir()
    post = content / "post.md"
    post.write_text("before the first build")

    def site() -> Mapping[str, bytes]:
        read = post.read_bytes()
        if read == b"before the first build":
            # The author saves while the first build runs, after it has read the file.
            post.write_text("saved during the first build")
        return {"/": read}

    stream = builds(site, [content], tmp_path / "output", layout=DIRECTORY_INDEX, changes=watched)
    async with asyncio.timeout(10):
        first = await anext(stream)
        second = await anext(stream)
    await stream.aclose()  # type: ignore[attr-defined]

    assert (first.files, second.files) == ({"/": b"before the first build"}, {"/": b"saved during the first build"})


async def test_the_watcher_reports_the_tree_as_it_stands_first(tmp_path: Path) -> None:
    (tmp_path / "post.md").write_text("before the watch")
    changes = watched([tmp_path])

    assert await anext(changes) == {tmp_path, tmp_path / "post.md"}
    await changes.aclose()  # type: ignore[attr-defined]


async def test_the_watcher_reports_the_files_that_changed(tmp_path: Path) -> None:
    changes = watched([tmp_path])
    await anext(changes)
    pending = asyncio.ensure_future(anext(changes))
    async with asyncio.timeout(10):
        while not pending.done():
            (tmp_path / "post.md").write_text("edited")
            await asyncio.wait({pending}, timeout=0.1)

    assert tmp_path / "post.md" in pending.result()
    await changes.aclose()  # type: ignore[attr-defined]


async def test_developing_serves_the_site_over_a_socket() -> None:
    edits = Edits()

    async with (
        developing(Versions({"/": PAGE}), watch=[], port=0, changes=edits.changes) as server,
        ConnectionPool() as pool,
        request(pool, "GET", f"http://{server.host}:{server.port}/") as (head, body),
    ):
        assert head.status == 200
        served = await body.read()
        assert served == reloading(PAGE, served)


class Announcements(logging.Handler):
    """Each message logged while attached, in a queue a test can wait on."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: asyncio.Queue[str] = asyncio.Queue()

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.put_nowait(record.getMessage())


async def test_develop_serves_the_site_until_it_is_cancelled(tmp_path: Path) -> None:
    announcements = Announcements()
    logger = logging.getLogger("without_site.dev")
    logger.addHandler(announcements)
    logger.setLevel(logging.INFO)
    running = asyncio.create_task(develop(Versions({"/": PAGE}), watch=[tmp_path], port=0))
    try:
        async with asyncio.timeout(10):
            while not (served := re.search(r"http://\S+", await announcements.messages.get())):
                pass
        async with ConnectionPool() as pool, request(pool, "GET", served.group()) as (head, body):
            assert head.status == 200
            served_page = await body.read()
            assert served_page == reloading(PAGE, served_page)
    finally:
        running.cancel()
        logger.removeHandler(announcements)
        logger.setLevel(logging.NOTSET)
    with pytest.raises(asyncio.CancelledError):
        await running


async def test_a_site_with_no_pages_serves_its_files() -> None:
    edits = Edits()
    app = development_app(Versions({"/style.css": STYLE}), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        status, _, body = await get(client, "/style.css")

    assert (status, body) == (200, STYLE)


async def test_a_site_its_layout_cannot_write_fails_to_build_as_it_would_on_deploy() -> None:
    edits = Edits()
    colliding = {"/": PAGE, "/posts/a/": PAGE, "/posts/a.html": PAGE}  # both are posts/a.html under HTML_SUFFIX
    app = development_app(Versions(colliding), watch=[], layout=HTML_SUFFIX, changes=edits.changes)

    async with asgi_client(app) as client:
        status, _, page = await get(client, "/")

    assert status == 500
    assert b"posts/a.html" in page


async def test_a_restarted_process_names_its_builds_apart_from_the_last_ones(tmp_path: Path) -> None:
    first = await anext(
        builds(
            Versions({"/": PAGE}),
            [],
            tmp_path / "a",
            layout=DIRECTORY_INDEX,
            changes=Edits().changes,
        )
    )
    again = await anext(
        builds(
            Versions({"/": PAGE}),
            [],
            tmp_path / "b",
            layout=DIRECTORY_INDEX,
            changes=Edits().changes,
        )
    )

    assert first.id != again.id


async def test_each_build_is_logged_with_its_file_count_and_a_failure_with_its_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    edits = Edits()
    stream = builds(
        Versions({"/": PAGE, "/style.css": STYLE}, RuntimeError("the post has no title")),
        [],
        tmp_path,
        layout=DIRECTORY_INDEX,
        changes=edits.changes,
    )

    with caplog.at_level(logging.INFO, logger="without_site.dev"):
        await collect_builds(stream, edits, 1)

    built, failed = (record for record in caplog.records if record.name == "without_site.dev")
    assert built.getMessage().startswith("built 2 files in ")
    assert failed.exc_info is not None
    assert repr(failed.exc_info[1]) == "RuntimeError('the post has no title')"


def unused_port() -> int:
    """A port nothing is listening on, for a server that cannot be asked which one it bound."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


async def test_develop_serves_at_the_port_and_layout_it_is_given(tmp_path: Path) -> None:
    announcements = Announcements()
    logger = logging.getLogger("without_site.dev")
    logger.addHandler(announcements)
    logger.setLevel(logging.INFO)
    port = unused_port()
    site = Versions({"/": PAGE, "/posts/a/": EDITED})
    running = asyncio.create_task(develop(site, watch=[tmp_path], port=port, layout=HTML_SUFFIX))
    try:
        async with asyncio.timeout(10):
            while not (served := re.search(r"http://\S+", await announcements.messages.get())):
                pass
        async with ConnectionPool() as pool, request(pool, "GET", f"{served.group()}posts/a") as (head, body):
            assert head.status == 200
            served_page = await body.read()
            assert served_page == reloading(EDITED, served_page)
    finally:
        running.cancel()
        logger.removeHandler(announcements)
        logger.setLevel(logging.NOTSET)
    with pytest.raises(asyncio.CancelledError):
        await running
    assert served.group() == f"http://127.0.0.1:{port}/"


@pytest.mark.parametrize(
    ("path", "stylesheet"),
    [
        ("/style.css", True),
        ("/style.3f9a1c0b7d2e.css", True),
        ("/style.css.br", True),
        ("/style.css.zst", True),
        ("/style.css.gz", True),
        ("/style.css.deflate", False),
        ("/script.js", False),
        ("/script.js.gz", False),
        ("/style.cssx", False),
        ("/", False),
    ],
)
def test_a_stylesheet_or_its_precompressed_copy_is_a_stylesheet(path: str, stylesheet: bool) -> None:
    assert is_stylesheet(path) is stylesheet


async def builds_of(tmp_path: Path, *versions: Mapping[str, bytes] | Exception) -> list[Build]:
    """The builds of a site that returns each of `versions` in turn, one per edit."""
    edits = Edits()
    stream = builds(Versions(*versions), [], tmp_path, layout=DIRECTORY_INDEX, changes=edits.changes)
    return await collect_builds(stream, edits, len(versions) - 1)


async def test_a_rebuild_that_changes_only_stylesheets_keeps_the_content_of_the_build_before(tmp_path: Path) -> None:
    first, second = await builds_of(
        tmp_path,
        with_precompressed({"/": PAGE, "/style.css": STYLE}),
        with_precompressed({"/": PAGE, "/style.css": RESTYLED, "/print.css": STYLE}),
    )

    assert second.id != first.id
    assert second.content == first.content == first.id


async def test_each_builds_pages_start_their_reload_script_from_that_build(tmp_path: Path) -> None:
    first, restyled, edited = await builds_of(
        tmp_path,
        {"/": PAGE, "/style.css": STYLE},
        {"/": PAGE, "/style.css": RESTYLED},
        {"/": EDITED, "/style.css": RESTYLED},
    )

    assert [build.pages["/"] for build in (first, restyled, edited)] == [
        with_reload_script(PAGE, reload_script(first.id, first.id)),
        with_reload_script(PAGE, reload_script(restyled.id, first.id)),
        with_reload_script(EDITED, reload_script(edited.id, edited.id)),
    ]


async def test_a_rebuild_that_changes_a_page_changes_the_content(tmp_path: Path) -> None:
    first, second = await builds_of(tmp_path, {"/": PAGE, "/style.css": STYLE}, {"/": EDITED, "/style.css": RESTYLED})

    assert second.content == second.id != first.content


@pytest.mark.parametrize(
    "after",
    [
        {"/": PAGE, "/style.css": STYLE, "/logo.svg": b"<svg/>"},
        {"/": PAGE, "/style.css": STYLE},
        {"/": PAGE, "/style.css": STYLE, "/a/": EDITED},
    ],
)
async def test_a_rebuild_that_adds_removes_or_changes_anything_but_a_stylesheet_changes_the_content(
    tmp_path: Path, after: dict[str, bytes]
) -> None:
    first, second = await builds_of(tmp_path, {"/": PAGE, "/style.css": STYLE, "/a/": PAGE}, after)

    assert second.content == second.id != first.content


async def test_a_rebuild_that_changes_nothing_keeps_the_content(tmp_path: Path) -> None:
    first, second = await builds_of(tmp_path, {"/": PAGE}, {"/": PAGE})

    assert second.content == first.content


async def test_the_first_good_build_after_a_failed_first_build_has_content_of_its_own(tmp_path: Path) -> None:
    failed, fixed = await builds_of(tmp_path, RuntimeError("broken"), {"/style.css": STYLE})

    assert (failed.content, fixed.content) == (failed.id, fixed.id)


async def test_a_good_build_after_a_failed_rebuild_is_compared_with_the_last_good_one(tmp_path: Path) -> None:
    first, failed, fixed = await builds_of(
        tmp_path, {"/": PAGE, "/style.css": STYLE}, RuntimeError("broken"), {"/": PAGE, "/style.css": RESTYLED}
    )

    assert (failed.content, fixed.content) == (first.content, first.content)
    assert fixed.id != first.id


async def test_the_reload_stream_names_the_build_and_its_content() -> None:
    edits = Edits()
    site = Versions({"/": PAGE, "/style.css": STYLE}, {"/": PAGE, "/style.css": RESTYLED})
    app = development_app(site, watch=[], changes=edits.changes)

    async with asgi_client(app) as client, request(client, "GET", f"{ORIGIN}{RELOAD_PATH}") as (_, body):
        events = aiter(parse_events(body))
        [(_, first)] = await next_events(events, 1)
        edits.edit("style.css")
        [(_, second)] = await next_events(events, 1)

    session = re.fullmatch(r'\{"build": "([0-9a-f]{8})-0", "content": "\1-0"\}', first)
    assert session is not None
    assert second == f'{{"build": "{session[1]}-1", "content": "{session[1]}-0"}}'


async def test_the_reload_stream_sends_a_build_published_while_the_last_event_was_going_out() -> None:
    published: asyncio.Queue[Build] = asyncio.Queue()

    async def source() -> AsyncIterator[Build]:
        while True:
            yield await published.get()

    first = Build(id="s-0", content="s-0", files={}, pages={}, assets=NO_ASSETS)
    second = Build(id="s-1", content="s-1", files={"/": PAGE}, pages={}, assets=NO_ASSETS)
    published.put_nowait(first)
    async with sample(source()) as current:
        events = reload_events(current)
        await anext(events)  # the reconnect delay
        await anext(events)  # `first`, after which the stream is suspended at its `yield`
        published.put_nowait(second)
        await current.updated()
        async with asyncio.timeout(5):
            sent = await anext(events)

    assert isinstance(sent, Event)
    assert sent.data == '{"build": "s-1", "content": "s-1"}'


async def test_a_stylesheet_is_served_whatever_query_the_reload_script_adds_to_it() -> None:
    edits = Edits()
    app = development_app(Versions({"/style.css": STYLE}), watch=[], changes=edits.changes)

    async with asgi_client(app) as client:
        status, _, body = await get(client, "/style.css?without-site-build=abcd1234-1")

    assert (status, body) == (200, STYLE)
