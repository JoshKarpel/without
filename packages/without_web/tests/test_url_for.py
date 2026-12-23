from __future__ import annotations

import re
import uuid
from enum import Enum
from urllib.parse import unquote

import pytest
from hypothesis import given
from hypothesis import strategies as st
from without_asgi import HttpScope
from without_asgi import Response
from without_asgi import WebsocketInbound
from without_asgi import WebsocketOutbound
from without_streams import Stream
from without_streams import stream_from_iterable
from without_web import INT
from without_web import STR
from without_web import UUID
from without_web import Match
from without_web import buffered
from without_web import catch_all
from without_web import choice
from without_web import mount
from without_web import path_param
from without_web import route
from without_web import url_for
from without_web import ws


@buffered
def _ok(state: object, match: Match[HttpScope], body: bytes) -> Response:  # pragma: no cover - never dispatched
    return Response(status=200, headers=(), body=b"")


def _feed(
    state: object, room: str, inbound: Stream[WebsocketInbound]
) -> Stream[WebsocketOutbound]:  # pragma: no cover - never dispatched
    frames: list[WebsocketOutbound] = []
    return stream_from_iterable(frames)


uid = path_param("id", INT)
show_user = route(t"/users/{uid}", get=_ok)
tail = catch_all("rest")
serve_file = route(t"/files/{tail}", get=_ok)


def test_url_for_renders_a_typed_path_parameter() -> None:
    assert url_for(show_user, {"id": 42}) == "/users/42"


def test_url_for_renders_a_literal_route_without_values() -> None:
    assert url_for(route("/health", get=_ok)) == "/health"


def test_url_for_includes_a_baked_mount_prefix() -> None:
    # `mount` bakes the prefix into the route value, so it is part of the route's
    # own path: reversing needs no router and cannot miss the prefix.
    assert url_for(mount("/api")(show_user), {"id": 7}) == "/api/users/7"


def test_url_for_includes_nested_mount_prefixes() -> None:
    assert url_for(mount("/api")(mount("/v1")(show_user)), {"id": 9}) == "/api/v1/users/9"


def test_url_for_renders_a_uuid_parameter() -> None:
    token = path_param("token", UUID)
    session = route(t"/sessions/{token}", get=_ok)
    value = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert url_for(session, {"token": value}) == f"/sessions/{value}"


def test_url_for_allows_slashes_in_a_catch_all() -> None:
    assert url_for(serve_file, {"rest": "a/b/c.txt"}) == "/files/a/b/c.txt"


@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        ("a b", "a%20b"),
        ("a?b", "a%3Fb"),
        ("a#b", "a%23b"),
        ("50%25", "50%2525"),
        ("caf\xe9", "caf%C3%A9"),
        # A path segment may carry these as they are (RFC 3986's `pchar`), so encoding
        # them would only make a readable URL unreadable.
        ("~a-b.c_d!$&'()*+,;=:@", "~a-b.c_d!$&'()*+,;=:@"),
    ],
)
def test_url_for_percent_encodes_a_value_as_one_path_segment(value: str, rendered: str) -> None:
    slug = path_param("slug", STR)
    page = route(t"/pages/{slug}", get=_ok)
    assert url_for(page, {"slug": value}) == f"/pages/{rendered}"


def test_url_for_percent_encodes_a_catch_all_but_keeps_its_slashes() -> None:
    assert url_for(serve_file, {"rest": "my docs/what?.txt"}) == "/files/my%20docs/what%3F.txt"


def test_url_for_percent_encodes_a_literal_segment() -> None:
    # A pattern is written decoded, since that is how the ASGI `path` it matches arrives.
    assert url_for(mount("/caf\xe9 menu")(show_user), {"id": 5}) == "/caf%C3%A9%20menu/users/5"


@pytest.mark.security("url_for never renders a link that a browser resolves to another host")
def test_url_for_rejects_a_path_that_names_another_host() -> None:
    rest = catch_all("rest")
    page = route(t"/{rest}", get=_ok)
    with pytest.raises(ValueError, match="link to another host"):
        url_for(page, {"rest": "/evil.example/login"})


def test_url_for_allows_a_catch_all_with_a_leading_slash_below_the_root() -> None:
    assert url_for(serve_file, {"rest": "/a"}) == "/files//a"


@pytest.mark.security("url_for never renders a dot segment, which a browser resolves to another path")
@pytest.mark.parametrize("value", [".", "..", "../admin", "a/../../admin", "a/."])
def test_url_for_rejects_a_value_with_a_dot_segment(value: str) -> None:
    with pytest.raises(ValueError, match="dot segments"):
        url_for(serve_file, {"rest": value})


def test_url_for_allows_dots_inside_a_segment() -> None:
    assert url_for(serve_file, {"rest": "..a/b../..."}) == "/files/..a/b../..."


@given(st.text(min_size=1).filter(lambda value: "/" not in value and value not in {".", ".."}))
def test_a_server_decodes_what_url_for_renders_back_to_the_value(value: str) -> None:
    slug = path_param("slug", STR)
    page = route(t"/pages/{slug}", get=_ok)
    rendered = url_for(page, {"slug": value})
    assert rendered.isascii()
    assert unquote(rendered) == f"/pages/{value}"


def test_url_for_renders_an_enum_member_as_the_value_it_routes_on() -> None:
    # A plain `Enum` is the case `str` gets wrong: `str(Region.WEST)` is
    # "Region.WEST", while the segment `choice` matches on is "west".
    class Region(Enum):
        WEST = "west"
        EAST = "east"

    where = path_param("region", choice(Region))
    listing = route(t"/regions/{where}", get=_ok)
    assert url_for(listing, {"region": Region.WEST}) == "/regions/west"


def test_url_for_reverses_a_websocket_route() -> None:
    room = path_param("room", STR)
    feed = ws(t"/feed/{room}", room)(_feed)
    assert url_for(feed, {"room": "lobby"}) == "/feed/lobby"


def test_url_for_reverses_a_route_value_with_no_router() -> None:
    # The point of baking: an HTTP route reverses the same however it is reached
    # (an HTTP handler, a websocket handler, a template), because it is a pure
    # function of the self-contained route value.
    assert url_for(mount("/api")(show_user), {"id": 3}) == "/api/users/3"


def test_url_for_rejects_a_value_the_converter_would_not_parse() -> None:
    with pytest.raises(ValueError, match=r"^value 'not-a-number' for path parameter 'id' is not a valid int$"):
        url_for(show_user, {"id": "not-a-number"})


def test_url_for_rejects_a_value_that_does_not_round_trip() -> None:
    # str "42" renders "42" which INT parses to 42, which is not the str we gave.
    message = "value '42' for path parameter 'id' does not round-trip through the int converter"
    with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
        url_for(show_user, {"id": "42"})


def test_url_for_names_the_catch_all_parameter_that_does_not_round_trip() -> None:
    # The catch-all's PATH converter renders 123 to "123" and parses it back to the
    # str "123", which is not the int given, so the error names the "rest" parameter.
    message = "value 123 for path parameter 'rest' does not round-trip through the path converter"
    with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
        url_for(serve_file, {"rest": 123})


def test_url_for_rejects_a_single_segment_value_that_spans_segments() -> None:
    slug = path_param("slug", STR)
    page = route(t"/pages/{slug}", get=_ok)
    with pytest.raises(ValueError, match=r"^value 'a/b' for path parameter 'slug' spans multiple path segments$"):
        url_for(page, {"slug": "a/b"})


def test_url_for_rejects_a_missing_path_parameter() -> None:
    with pytest.raises(ValueError, match="missing values for path parameter"):
        url_for(show_user, {})


def test_url_for_lists_every_missing_path_parameter() -> None:
    alpha = path_param("alpha", INT)
    beta = path_param("beta", INT)
    pair = route(t"/pair/{alpha}/{beta}", get=_ok)
    message = "url_for is missing values for path parameter(s): alpha, beta"
    with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
        url_for(pair, {})


def test_url_for_rejects_an_unknown_path_parameter() -> None:
    with pytest.raises(ValueError, match="unknown path parameter"):
        url_for(show_user, {"id": 1, "typo": 2})


def test_url_for_lists_every_unknown_path_parameter() -> None:
    message = "url_for got values for unknown path parameter(s): typo1, typo2"
    with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
        url_for(show_user, {"id": 1, "typo1": 2, "typo2": 3})


def test_url_for_renders_a_trailing_literal_after_a_parameter() -> None:
    edit = route(t"/todos/{uid}/edit", get=_ok)
    assert url_for(edit, {"id": 8}) == "/todos/8/edit"
