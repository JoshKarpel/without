from __future__ import annotations

from collections.abc import Mapping

import pytest
from without_asgi import HttpScope
from without_asgi import Inbound
from without_asgi import Response
from without_asgi.routing import stack
from without_streams import Stream
from without_web import INT
from without_web import Body
from without_web import HeaderParam
from without_web import HttpEndpoint
from without_web import Match
from without_web import QueryParam
from without_web import ResponseSpec
from without_web import Route
from without_web import Router
from without_web import RouteSpec
from without_web import SecurityRequirement
from without_web import Sequence
from without_web import Single
from without_web import buffered
from without_web import describe
from without_web import get
from without_web import handle
from without_web import handle_stream
from without_web import mount
from without_web import openapi
from without_web import path_param
from without_web import route
from without_web import with_middleware

from .helpers import json_response


@buffered
def _fallback(state: object, match: Match[HttpScope], body: bytes) -> Response:
    return json_response(404, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler


@describe(
    RouteSpec(
        summary="Get one",
        responses={
            200: ResponseSpec(description="the thing", body=Body("application/json", Single({"type": "object"})))
        },
    )
)
@buffered
def _show(state: object, match: Match[HttpScope], body: bytes) -> Response:
    return json_response(200, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler


@describe(
    RouteSpec(
        query=(QueryParam(name="done", schema={"type": "boolean"}),),
        request_body=Body("application/json", Single({"type": "string"})),
        responses={201: ResponseSpec(description="made", body=Body("application/json", Single({"type": "integer"})))},
    )
)
@buffered
def _create(state: object, match: Match[HttpScope], body: bytes) -> Response:
    return json_response(201, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler


def _spec() -> dict[str, object]:
    router: Router[object] = Router(
        routes=(route(t"/things/{path_param('id', INT)}", get=_show), route("/things", post=_create)),
        fallback=_fallback,
    )
    return openapi(router, title="things", version="2.0.0")


def _operation(spec: Mapping[str, object], path: str, method: str) -> object:
    paths = spec["paths"]
    assert isinstance(paths, dict)
    item = paths[path]
    assert isinstance(item, dict)
    return item[method]


def test_openapi_carries_the_document_envelope() -> None:
    spec = _spec()
    assert spec["openapi"] == "3.2.0"
    assert spec["info"] == {"title": "things", "version": "2.0.0"}


def test_openapi_merges_the_router_path_param_half_with_the_describe_half() -> None:
    assert _operation(_spec(), "/things/{id}", "get") == {
        "summary": "Get one",
        "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
        "responses": {
            "200": {"description": "the thing", "content": {"application/json": {"schema": {"type": "object"}}}}
        },
    }


def test_openapi_takes_query_and_body_from_the_endpoints_describe() -> None:
    assert _operation(_spec(), "/things", "post") == {
        "parameters": [{"name": "done", "in": "query", "required": False, "schema": {"type": "boolean"}}],
        "requestBody": {"content": {"application/json": {"schema": {"type": "string"}}}},
        "responses": {"201": {"description": "made", "content": {"application/json": {"schema": {"type": "integer"}}}}},
    }


def test_openapi_resolves_a_type_through_the_injected_schema_for() -> None:
    @describe(RouteSpec(request_body=Body("application/json", Single(_Payload))))
    @buffered
    def create(state: object, match: Match[HttpScope], body: bytes) -> Response:
        return json_response(201, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler

    router: Router[object] = Router(routes=(route("/x", post=create),), fallback=_fallback)
    spec = openapi(router, schema_for=lambda annotation: {"type": "object", "title": annotation.__name__})
    assert _operation(spec, "/x", "post") == {
        "requestBody": {"content": {"application/json": {"schema": {"type": "object", "title": "_Payload"}}}},
        "responses": {},
    }


def test_openapi_refuses_a_type_reference_when_no_schema_for_is_given() -> None:
    described = describe(RouteSpec(request_body=Body("application/json", Single(_Payload))))(_fallback)
    router: Router[object] = Router(routes=(route("/typed", post=described),), fallback=_fallback)
    with pytest.raises(TypeError, match=r"^no schema_for provided to resolve <class '.*_Payload'>; pass schema_for="):
        openapi(router)


def test_openapi_renders_a_sequence_body_as_item_schema() -> None:
    @describe(
        RouteSpec(
            request_body=Body("application/x-ndjson", Sequence({"type": "object"})),
            responses={
                200: ResponseSpec(description="streamed", body=Body("text/event-stream", Sequence({"type": "string"})))
            },
        )
    )
    @buffered
    def upload(state: object, match: Match[HttpScope], body: bytes) -> Response:
        return json_response(200, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler

    router: Router[object] = Router(routes=(route("/feed", post=upload),), fallback=_fallback)
    assert _operation(openapi(router), "/feed", "post") == {
        "requestBody": {"content": {"application/x-ndjson": {"itemSchema": {"type": "object"}}}},
        "responses": {
            "200": {"description": "streamed", "content": {"text/event-stream": {"itemSchema": {"type": "string"}}}}
        },
    }


def test_openapi_keeps_the_description_of_a_mounted_route() -> None:
    created = route("/things", post=_create)
    router: Router[object] = Router(routes=(mount("/api")(mount("/v1", stack())(created)),), fallback=_fallback)
    assert _operation(openapi(router), "/api/v1/things", "post") == _operation(_spec(), "/things", "post")


def test_openapi_keeps_the_description_of_an_endpoint_behind_middleware() -> None:
    behind = with_middleware(with_middleware(_create, stack()), stack())
    router: Router[object] = Router(routes=(route("/things", post=behind),), fallback=_fallback)
    assert _operation(openapi(router), "/things", "post") == _operation(_spec(), "/things", "post")


def test_openapi_emits_path_params_for_a_non_describable_endpoint() -> None:
    router: Router[object] = Router(routes=(route(t"/raw/{path_param('id', INT)}", get=_fallback),), fallback=_fallback)
    assert _operation(openapi(router), "/raw/{id}", "get") == {
        "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
        "responses": {},
    }


def test_openapi_renders_a_header_parameter_from_the_describe_half() -> None:
    described = describe(RouteSpec(headers=(HeaderParam(name="X-Trace", schema={"type": "string"}),)))(_fallback)
    router: Router[object] = Router(routes=(route("/trace", get=described),), fallback=_fallback)
    assert _operation(openapi(router), "/trace", "get") == {
        "parameters": [{"name": "X-Trace", "in": "header", "required": False, "schema": {"type": "string"}}],
        "responses": {},
    }


def test_openapi_renders_a_response_without_a_body() -> None:
    described = describe(RouteSpec(responses={204: ResponseSpec(description="no content")}))(_fallback)
    router: Router[object] = Router(routes=(route("/empty", get=described),), fallback=_fallback)
    assert _operation(openapi(router), "/empty", "get") == {"responses": {"204": {"description": "no content"}}}


def test_openapi_defaults_the_document_title_and_version() -> None:
    router: Router[object] = Router(routes=(route("/x", get=_fallback),), fallback=_fallback)
    assert openapi(router)["info"] == {"title": "without-web", "version": "0.0.0"}


def test_openapi_threads_schema_for_through_query_header_and_response() -> None:
    described = describe(
        RouteSpec(
            query=(QueryParam(name="filter", schema=_QueryType, required=True),),
            headers=(HeaderParam(name="X-Kind", schema=_HeaderType),),
            responses={200: ResponseSpec(description="stream", body=Body("application/x-ndjson", Sequence(_ItemType)))},
        )
    )(_fallback)
    router: Router[object] = Router(routes=(route("/resolved", get=described),), fallback=_fallback)
    spec = openapi(router, schema_for=lambda annotation: {"kind": annotation.__name__})
    assert _operation(spec, "/resolved", "get") == {
        "parameters": [
            {"name": "filter", "in": "query", "required": True, "schema": {"kind": "_QueryType"}},
            {"name": "X-Kind", "in": "header", "required": False, "schema": {"kind": "_HeaderType"}},
        ],
        "responses": {
            "200": {"description": "stream", "content": {"application/x-ndjson": {"itemSchema": {"kind": "_ItemType"}}}}
        },
    }


BEARER = {"type": "http", "scheme": "bearer"}
OAUTH = {"type": "oauth2", "flows": {}}


async def _reply(state: object) -> Response:
    return json_response(200, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler


async def _reply_live(state: object, inputs: Stream[Inbound]) -> Response:
    return json_response(200, {})  # pragma: no cover - openapi reads describe(), never dispatches the handler


def _described(
    *, operation_id: str = "", security: tuple[SecurityRequirement, ...] | None = None
) -> HttpEndpoint[object]:
    return describe(RouteSpec(operation_id=operation_id, security=security))(_fallback)


@pytest.mark.parametrize(
    "described",
    [
        pytest.param(
            route(
                "/me",
                get=handle(
                    fn=_reply,
                    description="Longer.",
                    operation_id="getMe",
                    tags=("users", "self"),
                    security=({"oauth": ("read",), "bearer": ()}, {}),
                ),
            ),
            id="handle",
        ),
        pytest.param(
            route(
                "/me",
                get=handle_stream(
                    fn=_reply_live,
                    description="Longer.",
                    operation_id="getMe",
                    tags=("users", "self"),
                    security=({"oauth": ("read",), "bearer": ()}, {}),
                ),
            ),
            id="handle_stream",
        ),
        pytest.param(
            get(
                "/me",
                description="Longer.",
                operation_id="getMe",
                tags=("users", "self"),
                security=({"oauth": ("read",), "bearer": ()}, {}),
            )(_reply),
            id="get",
        ),
        pytest.param(
            get.stream(
                "/me",
                description="Longer.",
                operation_id="getMe",
                tags=("users", "self"),
                security=({"oauth": ("read",), "bearer": ()}, {}),
            )(_reply_live),
            id="get.stream",
        ),
    ],
)
def test_every_way_to_declare_a_route_describes_the_whole_operation(described: Route[object]) -> None:
    router: Router[object] = Router(routes=(described,), fallback=_fallback)
    spec = openapi(router, security_schemes={"oauth": OAUTH, "bearer": BEARER})
    assert _operation(spec, "/me", "get") == {
        "description": "Longer.",
        "operationId": "getMe",
        "tags": ["users", "self"],
        "security": [{"oauth": ["read"], "bearer": []}, {}],
        "responses": {},
    }


def test_an_operation_that_needs_no_authorization_differs_from_one_that_inherits_it() -> None:
    router: Router[object] = Router(
        routes=(route("/login", post=_described(security=())), route("/me", get=_described())), fallback=_fallback
    )
    spec = openapi(router, security_schemes={"bearer": BEARER}, security=({"bearer": ()},))
    assert spec["components"] == {"securitySchemes": {"bearer": BEARER}}
    assert spec["security"] == [{"bearer": []}]
    assert _operation(spec, "/login", "post") == {"security": [], "responses": {}}
    assert _operation(spec, "/me", "get") == {"responses": {}}


def test_a_document_without_security_mentions_none() -> None:
    assert _spec().keys() == {"openapi", "info", "paths"}


def test_an_operation_id_on_two_operations_is_refused() -> None:
    router: Router[object] = Router(
        routes=(
            route("/a", get=_described(operation_id="show")),
            route(t"/b/{path_param('id', INT)}", put=_described(operation_id="show")),
        ),
        fallback=_fallback,
    )
    with pytest.raises(ValueError, match=r"^operation_id 'show' is on both GET /a and PUT /b/\{id\}$"):
        openapi(router)


def test_an_operation_requiring_an_undeclared_scheme_is_refused() -> None:
    router: Router[object] = Router(
        routes=(route("/me", get=_described(security=({"bearer": ()}, {"oauth": (), "key": ()}))),), fallback=_fallback
    )
    with pytest.raises(ValueError, match=r"^GET /me requires security schemes missing from .*: key, oauth$"):
        openapi(router, security_schemes={"bearer": BEARER})


def test_a_document_requiring_an_undeclared_scheme_is_refused() -> None:
    router: Router[object] = Router(routes=(), fallback=_fallback)
    with pytest.raises(ValueError, match=r"^the document requires security schemes missing from .*: bearer$"):
        openapi(router, security=({"bearer": ()},))


class _Payload:
    pass


class _QueryType:
    pass


class _HeaderType:
    pass


class _ItemType:
    pass
