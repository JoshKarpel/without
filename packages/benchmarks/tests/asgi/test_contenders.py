from __future__ import annotations

import json

import pytest
from benchmarks.asgi.contenders import CONTENDERS
from benchmarks.asgi.contenders import ENDPOINTS
from benchmarks.asgi.contenders import Endpoint
from benchmarks.asgi.contenders import agreed_reply
from benchmarks.asgi.contenders import replies
from benchmarks.asgi.contenders import requester
from benchmarks.todos.apps import raw_todos
from benchmarks.todos.apps import without_lean_todos
from without_asgi import RawMessage
from without_http.lifespan import run_lifespan
from without_web import ExtractionError

# The benchmark's correctness property, checked at the cost of one request per app:
# every framework answers each endpoint with the same status and the same parsed body,
# so a timing never compares a framework doing less work than the others.


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=lambda endpoint: endpoint.name)
async def test_every_framework_gives_the_same_reply(endpoint: Endpoint) -> None:
    status, _payload = agreed_reply(endpoint.name, await replies(endpoint))

    assert 200 <= status < 300


# The 404 bodies are each framework's own shape, so only the status is shared.
@pytest.mark.parametrize("path", ["/todos/99", "/nowhere"])
@pytest.mark.parametrize("name", CONTENDERS)
async def test_every_framework_answers_a_missing_resource_with_404(name: str, path: str) -> None:
    app = CONTENDERS[name]()
    async with run_lifespan(app):
        reply = await requester(app, Endpoint("missing", "GET", path))()

    assert reply.status == 404


async def test_the_raw_floor_reads_a_body_split_across_messages() -> None:
    endpoint = next(endpoint for endpoint in ENDPOINTS if endpoint.name == "create")
    halfway = len(endpoint.body) // 2
    inbound = iter(
        (
            {"type": "http.request", "body": endpoint.body[:halfway], "more_body": True},
            {"type": "http.request", "body": endpoint.body[halfway:], "more_body": False},
        )
    )
    sent: list[RawMessage] = []

    async def receive() -> RawMessage:
        return next(inbound)

    async def send(message: RawMessage) -> None:
        sent.append(message)

    await raw_todos()(endpoint.scope(), receive, send)

    assert json.loads(sent[1]["body"])["title"] == "benchmark todo"  # type: ignore[arg-type]


async def test_the_lean_app_maps_only_a_missing_todo_and_lets_other_errors_out() -> None:
    app = without_lean_todos()
    malformed = Endpoint("malformed", "POST", "/todos", headers=((b"idempotency-key", b"k"),), body=b"{")

    async with run_lifespan(app):
        with pytest.raises(ExtractionError):
            await requester(app, malformed)()
