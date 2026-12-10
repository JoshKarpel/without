from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from typing import cast
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi import Header
from fastapi import HTTPException
from integration.responses import json_response
from integration.todos.app import create_todo as without_create_todo
from integration.todos.app import fallback as without_fallback
from integration.todos.app import list_todos as without_list_todos
from integration.todos.app import show_todo as without_show_todo
from integration.todos.app import todos_app
from integration.todos.core import NewTodo
from integration.todos.core import Todo
from integration.todos.core import TodoList
from integration.todos.core import TodoNotFound
from litestar import Litestar
from litestar import Request as LitestarRequest
from litestar import get as litestar_get
from litestar import post as litestar_post
from litestar.datastructures import State
from litestar.exceptions import NotFoundException
from litestar.params import FromPath
from litestar.params import FromQuery
from litestar.params import HeaderParameter
from litestar.params import JSONBody
from starlette.applications import Starlette
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request as StarletteRequest
from starlette.responses import JSONResponse
from starlette.routing import Route
from without_asgi import ASGIApp
from without_asgi import RawScope
from without_asgi import Receive
from without_asgi import Response as WithoutResponse
from without_asgi import Send
from without_asgi import make_asgi_app
from without_web import Router
from without_web import catching

# The application frameworks under test, each a shell over the *same* todo core,
# so a benchmark measures framework (+ server) overhead, not domain logic:
# `without_todos` is the without-web app (via `integration`), `without_lean_todos`
# its cut to the peers' feature set, `fastapi_todos`, `starlette_todos`, and
# `litestar_todos` the idiomatic peer equivalents, and `raw_todos` the
# no-framework floor. All parse the same `NewTodo`, fold the same immutable
# `TodoList`, and render the same shape; none persists past the request (the
# create path echoes the would-be todo), matching `integration`'s echo stance so
# every app does identical work per request.


def seed() -> TodoList:
    """The fixed starting list both stacks serve, so every run is reproducible."""
    return TodoList(
        {
            1: Todo(id=1, title="write the paper", done=False),
            2: Todo(id=2, title="ship the release", done=True),
            3: Todo(id=3, title="water the plants", done=False),
        }
    )


def render(todo: Todo) -> dict[str, object]:
    return {"id": todo.id, "title": todo.title, "done": todo.done}


def without_todos() -> ASGIApp:
    return todos_app(seed())


async def _not_found(exc: Exception) -> WithoutResponse | None:
    if isinstance(exc, TodoNotFound):
        return json_response(404, {"error": str(exc), "id": exc.todo_id})
    return None


@asynccontextmanager
async def _hold(todos: TodoList) -> AsyncIterator[TodoList]:
    yield todos


def without_lean_todos() -> ASGIApp:
    """
    The without-web app cut to the three routes the peers serve, and their feature set.

    `without_todos` is the integration app as written: a larger route table, plus
    compression negotiation and an `x-powered-by` stamp on every response. The peers
    carry neither, so this variant keeps only the same route values and the one piece
    of middleware every peer has an equivalent of, mapping a missing todo to a `404`
    (Starlette and FastAPI always run an exception middleware, and Litestar maps
    exceptions in its own handler wrapper). It is the one to compare framework cost
    against, and the gap between the two is what the app's other middleware costs.
    """
    todos = seed()
    router = Router(
        routes=(without_list_todos, without_create_todo, without_show_todo),
        fallback=without_fallback,
        middleware=catching(_not_found),
    )
    return make_asgi_app(lambda: _hold(todos), http=router.dispatch)


def fastapi_todos() -> FastAPI:
    todos = seed()
    app = FastAPI()

    # `async def` handlers, to match without-web: FastAPI runs these on the event
    # loop, whereas a sync `def` handler is dispatched to an anyio worker thread, so
    # a sync version would measure threadpool hop + GIL contention, not the
    # framework. The bodies stay pure (no await); the point is the execution model.
    @app.get("/todos")
    async def list_todos(done: bool | None = None) -> dict[str, object]:
        return {"todos": [render(todo) for todo in todos.matching(done)]}

    @app.get("/todos/{todo_id}")
    async def show_todo(todo_id: int) -> dict[str, object]:
        try:
            return render(todos.get(todo_id))
        except TodoNotFound as exc:
            raise HTTPException(status_code=404, detail={"error": str(exc), "id": exc.todo_id}) from exc

    # `url_path_for` mirrors without-web's `url_for`: the URL is reverse-routed from
    # the `show_todo` route rather than formatted by hand, so both stacks pay for the
    # reversal rather than one of them getting a cheaper f-string.
    @app.post("/todos", status_code=201)
    async def create_todo(new: NewTodo, idempotency_key: Annotated[str, Header()]) -> dict[str, object]:
        _updated, created = todos.added(new)
        return {
            **render(created),
            "url": str(app.url_path_for("show_todo", todo_id=created.id)),
            "idempotency_key": idempotency_key,
        }

    return app


def starlette_todos() -> Starlette:
    """The idiomatic Starlette shell: hand-parsed requests, `JSONResponse` out."""
    todos = seed()

    async def list_todos(request: StarletteRequest) -> JSONResponse:
        raw = request.query_params.get("done")
        done = None if raw is None else raw == "true"
        return JSONResponse({"todos": [render(todo) for todo in todos.matching(done)]})

    async def show_todo(request: StarletteRequest) -> JSONResponse:
        try:
            return JSONResponse(render(todos.get(request.path_params["todo_id"])))
        except TodoNotFound as exc:
            raise StarletteHTTPException(status_code=404, detail=str(exc)) from exc

    async def create_todo(request: StarletteRequest) -> JSONResponse:
        new = NewTodo.model_validate_json(await request.body())
        _updated, created = todos.added(new)
        return JSONResponse(
            {
                **render(created),
                "url": str(request.app.url_path_for("show_todo", todo_id=created.id)),
                "idempotency_key": request.headers["idempotency-key"],
            },
            status_code=201,
        )

    return Starlette(
        routes=[
            Route("/todos", list_todos, methods=["GET"]),
            Route("/todos", create_todo, methods=["POST"]),
            Route("/todos/{todo_id:int}", show_todo, methods=["GET"], name="show_todo"),
        ]
    )


def litestar_todos() -> Litestar:
    """The idiomatic Litestar shell: typed handler signatures, as in the FastAPI one."""
    todos = seed()

    @litestar_get("/todos")
    async def list_todos(done: FromQuery[bool | None] = None) -> dict[str, object]:
        return {"todos": [render(todo) for todo in todos.matching(done)]}

    @litestar_get("/todos/{todo_id:int}", name="show_todo")
    async def show_todo(todo_id: FromPath[int]) -> dict[str, object]:
        try:
            return render(todos.get(todo_id))
        except TodoNotFound as exc:
            raise NotFoundException(detail=str(exc)) from exc

    @litestar_post("/todos", status_code=201)
    async def create_todo(
        data: JSONBody[NewTodo],
        request: LitestarRequest[object, object, State],
        idempotency_key: Annotated[str, HeaderParameter(name="idempotency-key")],
    ) -> dict[str, object]:
        _updated, created = todos.added(data)
        return {
            **render(created),
            "url": request.app.route_reverse("show_todo", todo_id=created.id),
            "idempotency_key": idempotency_key,
        }

    return Litestar(route_handlers=[list_todos, show_todo, create_todo])


def raw_todos() -> ASGIApp:
    """
    The floor: a hand-written ASGI callable over the same core, with no framework.

    It routes by string comparison, reads the body and the one header it needs, and
    encodes with `json.dumps`, so it costs what serving these three routes costs once
    nothing generic is in the way. It does not speak lifespan, which it signals by
    raising on that scope, as the ASGI spec has an app do.
    """
    todos = seed()
    json_headers = [(b"content-type", b"application/json")]

    async def respond(send: Send, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [*json_headers, (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def read_body(receive: Receive) -> bytes:
        chunks: list[bytes] = []
        while True:
            message = await receive()
            chunks.append(cast("bytes", message.get("body", b"")))
            if not message.get("more_body", False):
                return b"".join(chunks)

    async def app(scope: RawScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            raise RuntimeError(f"raw_todos serves http only, not {scope['type']}")
        # A floor trusts the server's scope rather than parsing it: the casts are free.
        method, path = cast("str", scope["method"]), cast("str", scope["path"])
        if path == "/todos" and method == "GET":
            done_values = parse_qs(cast("bytes", scope["query_string"]).decode()).get("done")
            done = None if done_values is None else done_values[0] == "true"
            await respond(send, 200, {"todos": [render(todo) for todo in todos.matching(done)]})
        elif path == "/todos" and method == "POST":
            new = NewTodo.model_validate_json(await read_body(receive))
            key = next(
                value.decode()
                for name, value in cast("list[tuple[bytes, bytes]]", scope["headers"])
                if name == b"idempotency-key"
            )
            _updated, created = todos.added(new)
            await respond(send, 201, {**render(created), "url": f"/todos/{created.id}", "idempotency_key": key})
        elif path.startswith("/todos/") and method == "GET":
            try:
                await respond(send, 200, render(todos.get(int(path.removeprefix("/todos/")))))
            except TodoNotFound as exc:
                await respond(send, 404, {"error": str(exc), "id": exc.todo_id})
        else:
            await respond(send, 404, {"error": f"no route for {method} {path}"})

    return app
