"""
The in-process framework benchmark's contenders: the request each endpoint sends, the
driver that sends it to an ASGI app, and the agreement check across apps.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from without_asgi import ASGIApp
from without_asgi import RawMessage
from without_asgi import RawScope
from without_http.lifespan import run_lifespan

from benchmarks.timing import agreed
from benchmarks.todos.apps import fastapi_todos
from benchmarks.todos.apps import litestar_todos
from benchmarks.todos.apps import raw_todos
from benchmarks.todos.apps import starlette_todos
from benchmarks.todos.apps import without_lean_todos
from benchmarks.todos.apps import without_todos

# FastAPI, Starlette, and Litestar apps are ASGI callables whose `__call__` signatures
# aren't structurally the `ASGIApp` alias, so each builder is cast at this boundary.
CONTENDERS: dict[str, Callable[[], ASGIApp]] = {
    "raw ASGI": raw_todos,
    "without-web (lean)": without_lean_todos,
    "without-web (todos)": without_todos,
    "starlette": cast("Callable[[], ASGIApp]", starlette_todos),
    "litestar": cast("Callable[[], ASGIApp]", litestar_todos),
    "fastapi": cast("Callable[[], ASGIApp]", fastapi_todos),
}
FLOOR = "raw ASGI"


@dataclass(frozen=True, slots=True)
class Endpoint:
    """One request the benchmark sends: its scope and its body."""

    name: str
    method: str
    path: str
    headers: tuple[tuple[bytes, bytes], ...] = ()
    body: bytes = b""

    def scope(self) -> RawScope:
        """The HTTP scope a server would build for this request."""
        headers = [(b"host", b"testserver"), *self.headers]
        if self.body:
            headers.append((b"content-length", str(len(self.body)).encode()))
        return {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.5"},
            "http_version": "1.1",
            "method": self.method,
            "scheme": "http",
            "path": self.path,
            "raw_path": self.path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }


ENDPOINTS = (
    Endpoint("list", "GET", "/todos"),
    Endpoint("show", "GET", "/todos/2"),
    Endpoint(
        "create",
        "POST",
        "/todos",
        headers=((b"content-type", b"application/json"), (b"idempotency-key", b"bench-abc-123")),
        body=b'{"title":"benchmark todo","done":false}',
    ),
)


@dataclass(frozen=True, slots=True)
class Reply:
    """What an app sent back: its status and the bytes of its body."""

    status: int
    body: bytes


def requester(app: ASGIApp, endpoint: Endpoint) -> Callable[[], Awaitable[Reply]]:
    """
    A coroutine function that sends `endpoint` to `app` once and returns its reply.

    The scope is built once and shallow-copied per call, as a server hands each request
    a fresh dict (Starlette writes into it). `receive` hands over the body once; none of
    these apps reads past it, and one that did (to listen for a disconnect) would fail
    the run on the exhausted iterator rather than be told the client left.
    """
    scope = endpoint.scope()
    request: RawMessage = {"type": "http.request", "body": endpoint.body, "more_body": False}

    async def call() -> Reply:
        inbound = iter((request,))
        status = 0
        chunks: list[bytes] = []

        async def receive() -> RawMessage:
            return next(inbound)

        async def send(message: RawMessage) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = cast("int", message["status"])
            else:
                chunks.append(cast("bytes", message.get("body", b"")))

        await app(dict(scope), receive, send)
        return Reply(status, b"".join(chunks))

    return call


def agreed_reply(what: str, replies: Mapping[str, Reply]) -> tuple[int, object]:
    """The status and parsed JSON body every app answered with, having proven they agree."""
    return agreed(what, {name: (reply.status, json.loads(reply.body)) for name, reply in replies.items()})


async def replies(endpoint: Endpoint) -> dict[str, Reply]:
    """Every contender's reply to one endpoint, each app run inside its lifespan."""
    out = {}
    for name, build in CONTENDERS.items():
        app = build()
        async with run_lifespan(app):
            out[name] = await requester(app, endpoint)()
    return out
